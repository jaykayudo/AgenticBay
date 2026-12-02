"""API keys for the external API (B-AK1, Phase 17).

A key looks like `ab_<mode>_<random>`: the deployment's network mode is in the
prefix (`local`, `demo`, `test`, `live`, C-7), and a key from another mode is
rejected. Each key carries scopes (`ApiKeyScope`), optional spend limits per job and
per day, the chains it may pay on and the IPs it may be used from.

`authenticate(raw_key, scope=...)` is the external API's way in: it returns the
user and the key, or raises `ApiKeyInvalidError` (401), `ApiKeyForbiddenError` (403)
or `ApiKeyRateLimitError` (429).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.modes import NetworkMode
from app.core.redis import get_redis
from app.core.security import hash_password
from app.models.api_keys import ApiKey, ApiKeyAuditAction, ApiKeyEnvironment, ApiKeyScope
from app.models.users import User, UserStatus
from app.notifications.sender import NotificationSender
from app.payments.core.enums import Chain
from app.repositories.api_key_repo import ApiKeyRepository
from app.repositories.user_repo import UserRepository

logger = logging.getLogger(__name__)

ALL_SCOPES: list[str] = [s.value for s in ApiKeyScope]
_CACHE_PREFIX = "apikey_cache"
_RATE_PREFIX = "apikey_rate"
MODE_TAGS = {
    NetworkMode.LOCAL: "local",
    NetworkMode.DEMO: "demo",
    NetworkMode.TESTNET: "test",
    NetworkMode.MAINNET: "live",
}
# Requests per minute, per key, for each scope (on top of 100/s and 1000/min overall)
SCOPE_RATE_LIMITS: dict[str, int] = {
    ApiKeyScope.AGENTS_READ: 600,
    ApiKeyScope.SESSIONS_WRITE: 300,
    ApiKeyScope.PAYMENTS_WRITE: 60,
    ApiKeyScope.WALLETS_READ: 300,
}


class ApiKeyError(Exception):
    """Base error for API key operations."""


class ApiKeyNotFoundError(ApiKeyError):
    """Key does not exist or does not belong to the user."""


class ApiKeyLimitError(ApiKeyError):
    """User has exceeded a rate or count limit."""

    def __init__(self, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class ApiKeyInvalidError(ApiKeyError):
    """No such key, or revoked, expired, from another mode, or its user isn't active (401)."""


class ApiKeyForbiddenError(ApiKeyError):
    """A valid key that may not do this: a missing scope or an IP outside its allowlist (403)."""


class ApiKeyRateLimitError(ApiKeyError):
    """A validated key exceeded its request rate limit."""

    def __init__(self, message: str, retry_after: int = 60):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True)
class KeyAuth:
    """An authenticated external API call: who, and with which key."""

    user: User
    api_key: ApiKey


@dataclass
class KeyLimits:
    """What a key may spend and where from (None: leave unchanged on update)."""

    spend_limit_per_job: Decimal | None = None
    spend_limit_per_day: Decimal | None = None
    allowed_chains: list[str] | None = None
    ip_allowlist: list[str] | None = None


@dataclass(frozen=True)
class CreatedApiKey:
    """Returned once at generation time; raw_key is never persisted."""

    api_key: ApiKey
    raw_key: str


def mode_prefix(mode: NetworkMode | None = None) -> str:
    """`ab_<mode>_`: the start of every key issued in this deployment's mode."""
    return f"ab_{MODE_TAGS[mode or settings.NETWORK_MODE]}_"


def mode_environment(mode: NetworkMode | None = None) -> ApiKeyEnvironment:
    """The legacy environment column, from the mode (real money is PRODUCTION)."""
    mode = mode or settings.NETWORK_MODE
    return (
        ApiKeyEnvironment.PRODUCTION if mode == NetworkMode.MAINNET else ApiKeyEnvironment.SANDBOX
    )


def _generate_raw_key() -> tuple[str, str]:
    """Return (raw_key, key_prefix). key_prefix is the first 16 chars."""
    random_part = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    raw_key = f"{mode_prefix()}{random_part}"
    return raw_key, raw_key[:16]


def _fingerprint(raw_key: str) -> str:
    """What the validation cache stores to check the whole key, not just its prefix."""
    return hashlib.sha256(raw_key.encode()).hexdigest()


def _mask_ip(ip: str | None) -> str | None:
    """Partially mask an IP address for display: 192.168.1.100 → 192.168.1.xxx"""
    if not ip:
        return None
    parts = ip.rsplit(".", 1)
    return f"{parts[0]}.xxx" if len(parts) == 2 else ip  # IPv4 only masking


class ApiKeyService:
    """API keys for the external API: creation, rotation, revocation, validation and audit."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = ApiKeyRepository(db)

    # ── Key generation ────────────────────────────────────────────────────────

    async def generate_key(
        self,
        user_id: uuid.UUID,
        name: str,
        scopes: list[str] | None = None,
        expires_in_days: int | None = None,
        ip: str | None = None,
        user_agent: str | None = None,
        limits: KeyLimits | None = None,
    ) -> CreatedApiKey:
        """Create a key within the per-user limits. The raw key is returned once; only its hash is
        stored.
        """
        active_count = await self.repo.get_active_count(user_id)
        if active_count >= settings.API_KEY_MAX_ACTIVE:
            raise ApiKeyLimitError(
                f"You can have at most {settings.API_KEY_MAX_ACTIVE} active API keys. "
                "Revoke an existing key to create a new one."
            )

        daily_count = await self.repo.get_created_today_count(user_id)
        if daily_count >= settings.API_KEY_MAX_PER_DAY:
            raise ApiKeyLimitError(
                f"You can create at most {settings.API_KEY_MAX_PER_DAY} API keys per day.",
                retry_after=_seconds_until_midnight(),
            )

        resolved_scopes = validate_scopes(scopes or ALL_SCOPES)
        resolved_limits = _validate_limits(limits or KeyLimits())
        raw_key, key_prefix = _generate_raw_key()
        key_hash = hash_password(raw_key)

        expires_at: datetime | None = None
        if expires_in_days is not None:
            expires_at = datetime.now(UTC) + timedelta(days=expires_in_days)

        api_key = await self.repo.create(
            user_id=user_id,
            name=name,
            key_hash=key_hash,
            key_prefix=key_prefix,
            environment=mode_environment(),
            network_mode=settings.NETWORK_MODE.value,
            scopes=resolved_scopes,
            expires_at=expires_at,
            **resolved_limits,
        )

        await self.repo.add_audit_log(
            user_id,
            api_key.id,
            ApiKeyAuditAction.CREATED,
            ip_address=ip,
            user_agent=user_agent,
        )
        self._notify("created", user_id, api_key, ip)
        await self.db.commit()
        await self.db.refresh(api_key)

        return CreatedApiKey(api_key=api_key, raw_key=raw_key)

    # ── Key validation (with Redis cache) ─────────────────────────────────────

    async def validate_and_get_user(self, raw_key: str) -> tuple[str | None, uuid.UUID | None]:
        """
        Returns (user_id_str, key_id) on success, (None, None) on failure.
        Caches positive results in Redis for settings.API_KEY_CACHE_TTL_SECONDS, with
        the whole key's fingerprint, so a cached prefix alone never passes.
        """
        if not raw_key.startswith(mode_prefix()):
            return None, None  # another mode's key, or not ours at all
        key_prefix = raw_key[:16]
        cache_key = f"{_CACHE_PREFIX}:{key_prefix}"
        fingerprint = _fingerprint(raw_key)

        try:
            redis = await get_redis()
            cached = await redis.get(cache_key)
            if cached:
                parts = cached.split(":")
                if len(parts) == 3 and secrets.compare_digest(parts[2], fingerprint):
                    return parts[0], uuid.UUID(parts[1])
        except Exception:
            logger.warning("Redis unavailable for API key cache lookup — falling back to DB")

        api_key = await self.repo.validate_key(raw_key)
        if api_key is None:
            return None, None

        try:
            redis = await get_redis()
            await redis.set(
                cache_key,
                f"{api_key.user_id}:{api_key.id}:{fingerprint}",
                ex=settings.API_KEY_CACHE_TTL_SECONDS,
            )
        except Exception:
            pass

        return str(api_key.user_id), api_key.id

    async def authenticate(
        self,
        raw_key: str,
        *,
        ip: str | None = None,
        user_agent: str | None = None,
        scope: ApiKeyScope | str | None = None,
    ) -> KeyAuth:
        """The user and key behind `raw_key`, allowed to use `scope` from `ip`.

        Raises ApiKeyInvalidError, ApiKeyForbiddenError or ApiKeyRateLimitError.
        Usage is tracked in the background."""
        user_id_str, key_id = await self.validate_and_get_user(raw_key)
        if user_id_str is None or key_id is None:
            raise ApiKeyInvalidError("Invalid API key.")
        api_key = await self.repo.get_user_key(key_id, uuid.UUID(user_id_str))
        if api_key is None or not _usable(api_key):
            await _invalidate_cache(raw_key[:16])
            raise ApiKeyInvalidError("Invalid API key.")
        if not ip_allowed(api_key.ip_allowlist, ip):
            raise ApiKeyForbiddenError("This key can't be used from this IP address.")
        if not has_scope(api_key.scopes, scope):
            raise ApiKeyForbiddenError(f"This key doesn't have the {scope} scope.")

        await self._enforce_request_rate_limits(key_id, scope)

        user = await UserRepository(self.db).get_by_id(uuid.UUID(user_id_str))
        if user is None or user.status != UserStatus.ACTIVE:
            raise ApiKeyInvalidError("Invalid API key.")
        asyncio.create_task(self._track_usage_bg(key_id, ip=ip, user_agent=user_agent))
        return KeyAuth(user=user, api_key=api_key)

    async def get_user_from_key(
        self,
        raw_key: str,
        *,
        ip: str | None = None,
        user_agent: str | None = None,
        scope: ApiKeyScope | str | None = None,
    ) -> User | None:
        """The user behind a valid key, or None (rate limits still raise)."""
        try:
            auth = await self.authenticate(raw_key, ip=ip, user_agent=user_agent, scope=scope)
        except (ApiKeyInvalidError, ApiKeyForbiddenError):
            return None
        return auth.user

    async def _track_usage_bg(
        self,
        key_id: uuid.UUID,
        *,
        ip: str | None = None,
        user_agent: str | None = None,
    ) -> None:

        try:
            async with AsyncSessionLocal() as bg_db:
                repo = ApiKeyRepository(bg_db)
                api_key = await repo.get_by_id(key_id)
                if api_key is None:
                    return
                await repo.track_usage(key_id, ip=ip, user_agent=user_agent)
                await repo.add_audit_log(
                    api_key.user_id,
                    key_id,
                    ApiKeyAuditAction.USED,
                    ip_address=ip,
                    user_agent=user_agent,
                )
                await bg_db.commit()
        except Exception:
            logger.debug("Background usage tracking failed for key %s", key_id)

    # ── Revocation ────────────────────────────────────────────────────────────

    async def revoke_key(
        self,
        key_id: uuid.UUID,
        user_id: uuid.UUID,
        reason: str | None = None,
        ip: str | None = None,
        user_agent: str | None = None,
    ) -> ApiKey:
        """Revoke the user's key, drop it from the validation cache, audit it and email the owner."""
        api_key = await self._owned_key(key_id, user_id)

        await self.repo.revoke(key_id, reason=reason)
        await self.repo.add_audit_log(
            user_id,
            key_id,
            ApiKeyAuditAction.REVOKED,
            ip_address=ip,
            user_agent=user_agent,
            metadata={"reason": reason},
        )
        self._notify("revoked", user_id, api_key, ip)
        await self.db.commit()

        await _invalidate_cache(api_key.key_prefix)
        return api_key

    # ── Rotation ──────────────────────────────────────────────────────────────

    async def rotate_key(
        self,
        key_id: uuid.UUID,
        user_id: uuid.UUID,
        ip: str | None = None,
        user_agent: str | None = None,
    ) -> CreatedApiKey:
        """Replace the user's key with a new one carrying the same settings, and revoke the old one."""
        old_key = await self._owned_key(key_id, user_id)

        # Revoke old key without committing yet
        await self.repo.revoke(key_id, reason="rotated")
        await self.repo.add_audit_log(
            user_id,
            key_id,
            ApiKeyAuditAction.ROTATED,
            ip_address=ip,
            user_agent=user_agent,
            metadata={"rotated_from": str(key_id)},
        )

        raw_key, key_prefix = _generate_raw_key()
        new_api_key = await self.repo.create(
            user_id=user_id,
            name=old_key.name,
            key_hash=hash_password(raw_key),
            key_prefix=key_prefix,
            environment=mode_environment(),
            network_mode=settings.NETWORK_MODE.value,
            scopes=old_key.scopes,
            expires_at=old_key.expires_at,
            spend_limit_per_job=old_key.spend_limit_per_job,
            spend_limit_per_day=old_key.spend_limit_per_day,
            allowed_chains=list(old_key.allowed_chains),
            ip_allowlist=list(old_key.ip_allowlist),
        )
        await self.repo.add_audit_log(
            user_id,
            new_api_key.id,
            ApiKeyAuditAction.CREATED,
            ip_address=ip,
            user_agent=user_agent,
            metadata={"rotated_from": str(key_id)},
        )
        self._notify("rotated", user_id, new_api_key, ip)
        await self.db.commit()
        await self.db.refresh(new_api_key)

        await _invalidate_cache(old_key.key_prefix)
        return CreatedApiKey(api_key=new_api_key, raw_key=raw_key)

    # ── Read ──────────────────────────────────────────────────────────────────

    async def list_keys(self, user_id: uuid.UUID) -> list[ApiKey]:
        """All of the user's keys, including revoked ones."""
        return await self.repo.get_user_keys(user_id, active_only=False)

    async def get_key(self, key_id: uuid.UUID, user_id: uuid.UUID) -> ApiKey:
        """One of the user's keys, or raise ApiKeyNotFoundError."""
        return await self._owned_key(key_id, user_id)

    async def update_key(
        self,
        key_id: uuid.UUID,
        user_id: uuid.UUID,
        name: str | None = None,
        scopes: list[str] | None = None,
        limits: KeyLimits | None = None,
        clear: frozenset[str] = frozenset(),
    ) -> ApiKey:
        """Change the name, scopes or limits of the user's key. `clear` names the
        limits to remove (`spend_limit_per_job`, `spend_limit_per_day`)."""
        api_key = await self._owned_key(key_id, user_id)

        updates: dict[str, Any] = {}
        if name is not None:
            updates["name"] = name
        if scopes is not None:
            updates["scopes"] = validate_scopes(scopes)
        if limits is not None:
            updates.update(
                {
                    k: v
                    for k, v in _validate_limits(limits).items()
                    if getattr(limits, k) is not None
                }
            )
        for field_name in clear & {"spend_limit_per_job", "spend_limit_per_day"}:
            updates[field_name] = None

        key = await self.repo.update(key_id, **updates)
        await self.db.commit()
        await _invalidate_cache(api_key.key_prefix)
        return key  # type: ignore[return-value]

    async def get_usage(self, key_id: uuid.UUID, user_id: uuid.UUID) -> dict[str, Any]:
        """Usage summary for the user's key, from its recent audit log."""
        api_key = await self._owned_key(key_id, user_id)
        audit_logs = await self.repo.get_audit_logs(key_id, limit=100)
        used_events = [log for log in audit_logs if log.action == ApiKeyAuditAction.USED]
        daily_usage: dict[str, int] = {}
        today = datetime.now(UTC).date()
        for day_offset in range(29, -1, -1):
            day = today - timedelta(days=day_offset)
            daily_usage[day.isoformat()] = 0
        for log in used_events:
            day_key = log.created_at.date().isoformat()
            if day_key in daily_usage:
                daily_usage[day_key] += 1

        return {
            "key_id": str(api_key.id),
            "name": api_key.name,
            "usage_count": api_key.usage_count,
            "last_used_at": api_key.last_used_at.isoformat() if api_key.last_used_at else None,
            "last_used_ip": _mask_ip(api_key.last_used_ip),
            "last_used_user_agent": api_key.last_used_user_agent,
            "recent_events": [
                {
                    "action": log.action,
                    "ip_address": _mask_ip(log.ip_address),
                    "created_at": log.created_at.isoformat(),
                }
                for log in used_events[:30]
            ],
            "daily_usage": [{"date": date, "count": count} for date, count in daily_usage.items()],
        }

    # ── Helpers ───────────────────────────────────────────────────────────────

    async def _owned_key(self, key_id: uuid.UUID, user_id: uuid.UUID) -> ApiKey:
        api_key = await self.repo.get_user_key(key_id, user_id)
        if api_key is None:
            raise ApiKeyNotFoundError("API key not found.")
        return api_key

    async def _enforce_request_rate_limits(
        self, key_id: uuid.UUID, scope: ApiKeyScope | str | None = None
    ) -> None:
        """
        Redis-backed fixed windows for the B-AK1 per-key limits: 100/s and 1000/min
        overall, and SCOPE_RATE_LIMITS per minute for the scope the call needs.
        Fixed windows keep the dependency fast and failure-tolerant.
        """
        try:
            redis = await get_redis()
            key_1s = f"{_RATE_PREFIX}:{key_id}:1s"
            key_60s = f"{_RATE_PREFIX}:{key_id}:60s"

            count_1s = await redis.incr(key_1s)
            if count_1s == 1:
                await redis.expire(key_1s, 1)
            if count_1s > 100:
                raise ApiKeyRateLimitError("API key request rate exceeded.", retry_after=1)

            count_60s = await redis.incr(key_60s)
            if count_60s == 1:
                await redis.expire(key_60s, 60)
            if count_60s > 1000:
                raise ApiKeyRateLimitError("API key minute rate exceeded.", retry_after=60)

            if scope is not None and str(scope) in SCOPE_RATE_LIMITS:
                key_scope = f"{_RATE_PREFIX}:{key_id}:{scope}:60s"
                count_scope = await redis.incr(key_scope)
                if count_scope == 1:
                    await redis.expire(key_scope, 60)
                if count_scope > SCOPE_RATE_LIMITS[str(scope)]:
                    raise ApiKeyRateLimitError(
                        f"API key rate for {scope} exceeded.", retry_after=60
                    )
        except ApiKeyRateLimitError:
            raise
        except Exception:
            logger.debug("Redis unavailable for API-key rate limiting; allowing request")

    def _notify(self, action: str, user_id: uuid.UUID, api_key: ApiKey, ip: str | None) -> None:
        """Stage the security notice; it is sent only if the change commits."""
        NotificationSender(self.db).api_key_event(
            action,
            user_id,
            key_name=api_key.name,
            key_prefix=api_key.key_prefix,
            environment=api_key.network_mode or api_key.environment.value,
            ip=ip,
        )


def validate_scopes(scopes: list[Any]) -> list[str]:
    """The scope values, de-duplicated in order; ValueError on an unknown one."""
    normalized = [scope.value if isinstance(scope, ApiKeyScope) else str(scope) for scope in scopes]
    unknown = set(normalized) - set(ALL_SCOPES)
    if unknown:
        raise ValueError(f"Unknown scope(s): {', '.join(sorted(unknown))}")
    return list(dict.fromkeys(normalized))


def has_scope(scopes: list[Any], required: ApiKeyScope | str | None) -> bool:
    """Whether a key's scopes include `required` (None: any key)."""
    if required is None:
        return True
    required_value = required.value if isinstance(required, ApiKeyScope) else required
    return required_value in scopes


def ip_allowed(allowlist: list[Any], ip: str | None) -> bool:
    """Whether `ip` is in the key's allowlist of IPs and CIDR ranges (empty: anywhere)."""
    if not allowlist:
        return True
    if not ip:
        return False
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for entry in allowlist:
        try:
            if address in ipaddress.ip_network(str(entry), strict=False):
                return True
        except ValueError:
            continue
    return False


def _usable(api_key: ApiKey) -> bool:
    if not api_key.is_active or api_key.revoked_at is not None:
        return False
    if api_key.expires_at and api_key.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC):
        return False
    return api_key.network_mode in (None, settings.NETWORK_MODE.value)


def _validate_limits(limits: KeyLimits) -> dict[str, Any]:
    """The limits as column values; ValueError on a bad amount, chain or IP range."""
    out: dict[str, Any] = {}
    for name in ("spend_limit_per_job", "spend_limit_per_day"):
        value = getattr(limits, name)
        if value is None:
            out[name] = None
            continue
        try:
            amount = Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError(f"{name} must be an amount.") from exc
        if amount <= 0:
            raise ValueError(f"{name} must be more than 0.")
        out[name] = amount.quantize(Decimal("0.000001"))
    chains = [str(c).upper() for c in limits.allowed_chains or []]
    unknown = set(chains) - {c.value for c in Chain}
    if unknown:
        raise ValueError(f"Unknown chain(s): {', '.join(sorted(unknown))}")
    out["allowed_chains"] = list(dict.fromkeys(chains))
    ips: list[str] = []
    for entry in limits.ip_allowlist or []:
        try:
            ips.append(str(ipaddress.ip_network(str(entry).strip(), strict=False)))
        except ValueError as exc:
            raise ValueError(f"{entry!r} isn't an IP address or range.") from exc
    out["ip_allowlist"] = list(dict.fromkeys(ips))
    return out


def _seconds_until_midnight() -> int:
    now = datetime.now(UTC)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int((tomorrow - now).total_seconds())


async def _invalidate_cache(key_prefix: str) -> None:
    try:
        redis = await get_redis()
        await redis.delete(f"{_CACHE_PREFIX}:{key_prefix}")
    except Exception:
        pass
