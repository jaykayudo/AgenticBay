"""Admin authentication (D-30): password, then TOTP, then short-lived JWTs.

1. `login(email, password)` returns an `mfa_pending` token (5 minutes).
2. First time: `totp_setup` returns a secret to scan; `totp_verify` confirms it and
   returns 10 single-use recovery codes. Afterwards `totp_verify` (or `recover`)
   exchanges the mfa token for an access token (15 min, `aud=admin`) and a refresh
   token (8 h). The access token's `sid` is the refresh token row: revoking that
   row (logout, deactivation, TOTP reset) cuts the admin off at once.
3. `step_up` re-checks TOTP and issues a 5-minute step-up token for approvals.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pyotp
from jose import JWTError, jwt
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import audit
from app.admin.accounts import revoke_sessions
from app.auth.otp_store import normalize_email
from app.auth.passwords import check_password_policy, hash_password, verify_password
from app.core.config import settings
from app.core.crypto import decrypt, encrypt
from app.models.admin import AdminRecoveryCode, AdminRefreshToken, AdminUser

AUD_ACCESS = "admin"
AUD_MFA = "admin-mfa"
AUD_STEP_UP = "admin-step-up"
RECOVERY_CODE_COUNT = 10
_TOTP_ATTEMPTS_PER_MFA_TOKEN = 5
_TOTP_STEP_SECONDS = 30


class AdminAuthError(Exception):
    """Base class for admin sign-in failures."""


class InvalidAdminCredentialsError(AdminAuthError):
    """Wrong email or password, or the account is deactivated."""


class AdminLockedError(AdminAuthError):
    """Too many failed passwords; try again after `retry_after` seconds."""

    def __init__(self, retry_after: int) -> None:
        super().__init__("Too many failed sign-in attempts. Try again later.")
        self.retry_after = retry_after


class InvalidAdminTokenError(AdminAuthError):
    """A token is missing, expired, for another purpose, or its session ended."""


class InvalidTotpError(AdminAuthError):
    """The TOTP or recovery code is wrong, reused, or attempts are exhausted."""


class TotpStateError(AdminAuthError):
    """TOTP is already enrolled (setup) or not enrolled yet (verify, step-up)."""


@dataclass
class AdminSession:
    """Tokens issued after TOTP; `recovery_codes` is filled only at enrolment."""

    access_token: str
    refresh_token: str
    expires_in: int
    admin: AdminUser
    recovery_codes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AdminClaims:
    """The verified claims of an admin token."""

    admin_id: uuid.UUID
    session_id: uuid.UUID | None
    role: str | None
    jti: str


# ── Tokens ────────────────────────────────────────────────────────────────────


def _encode(claims: dict[str, Any], audience: str, ttl: int) -> str:
    now = int(time.time())
    payload = {**claims, "aud": audience, "iat": now, "exp": now + ttl, "jti": secrets.token_hex(8)}
    return cast(str, jwt.encode(payload, settings.ADMIN_JWT_SECRET, algorithm="HS256"))


def decode_token(token: str, audience: str) -> AdminClaims:
    """Verify signature, expiry and audience; raise InvalidAdminTokenError otherwise."""
    try:
        payload = jwt.decode(
            token, settings.ADMIN_JWT_SECRET, algorithms=["HS256"], audience=audience
        )
        return AdminClaims(
            admin_id=uuid.UUID(payload["sub"]),
            session_id=uuid.UUID(payload["sid"]) if payload.get("sid") else None,
            role=payload.get("role"),
            jti=payload["jti"],
        )
    except (JWTError, KeyError, ValueError) as exc:
        raise InvalidAdminTokenError("Admin token is invalid or expired.") from exc


def _aware(moment: datetime) -> datetime:
    """Treat a naive timestamp as UTC (SQLite drops the zone; Postgres keeps it)."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _hash_secret(value: str) -> str:
    return hmac.new(settings.ADMIN_JWT_SECRET.encode(), value.encode(), hashlib.sha256).hexdigest()


def _totp(admin: AdminUser) -> pyotp.TOTP:
    if admin.totp_secret_encrypted is None:
        raise TotpStateError("TOTP is not set up for this admin.")
    secret = decrypt(admin.totp_secret_encrypted, context=f"admin_totp:{admin.id}").decode()
    return pyotp.TOTP(secret)


def _new_recovery_code() -> str:
    raw = secrets.token_hex(5)  # 40 bits
    return f"{raw[:5]}-{raw[5:]}"


class AdminAuthService:
    """Sign-in, TOTP, recovery, refresh, step-up and password change for admins."""

    def __init__(self, db: AsyncSession, redis: Any) -> None:
        self.db = db
        self.redis = redis

    # ── Step 1: password ─────────────────────────────────────────────────────────

    async def login(self, email: str, password: str) -> tuple[str, bool]:
        """Check the password; return an mfa_pending token and whether TOTP is enrolled."""
        admin = await self.db.scalar(
            select(AdminUser).where(AdminUser.email == normalize_email(email))
        )
        now = datetime.now(UTC)
        if (
            admin is not None
            and admin.locked_until is not None
            and _aware(admin.locked_until) > now
        ):
            raise AdminLockedError(int((_aware(admin.locked_until) - now).total_seconds()))
        if not verify_password(admin.password_hash if admin else None, password) or admin is None:
            if admin is not None:
                admin.failed_attempts += 1
                if admin.failed_attempts >= settings.ADMIN_LOGIN_MAX_FAILURES:
                    admin.locked_until = now + timedelta(seconds=settings.ADMIN_LOCKOUT_SECONDS)
                    admin.failed_attempts = 0
                await self.db.flush()
            raise InvalidAdminCredentialsError("Email or password is incorrect.")
        if not admin.is_active:
            raise InvalidAdminCredentialsError("Email or password is incorrect.")
        admin.failed_attempts = 0
        admin.locked_until = None
        await self.db.flush()
        token = _encode({"sub": str(admin.id)}, AUD_MFA, settings.ADMIN_MFA_TOKEN_SECONDS)
        return token, admin.totp_enabled_at is not None

    # ── Step 2: TOTP ─────────────────────────────────────────────────────────────

    async def totp_setup(self, mfa_token: str) -> tuple[str, str]:
        """First sign-in: create (or replace an unconfirmed) secret; return it and its URI."""
        admin = await self._mfa_admin(mfa_token)
        if admin.totp_enabled_at is not None:
            raise TotpStateError("TOTP is already set up. Ask a superadmin to reset it.")
        secret = pyotp.random_base32()
        admin.totp_secret_encrypted = encrypt(secret.encode(), context=f"admin_totp:{admin.id}")
        await self.db.flush()
        uri = pyotp.TOTP(secret).provisioning_uri(
            name=admin.email, issuer_name=f"{settings.APP_NAME} Admin"
        )
        return secret, uri

    async def totp_verify(
        self, mfa_token: str, code: str, *, ip: str | None, user_agent: str | None
    ) -> AdminSession:
        """Check the TOTP code; confirms enrolment the first time (with recovery codes)."""
        claims = decode_token(mfa_token, AUD_MFA)
        admin = await self._active_admin(claims.admin_id)
        await self._count_attempt(claims.jti)
        await self._check_totp(admin, code)
        recovery_codes: list[str] = []
        if admin.totp_enabled_at is None:
            admin.totp_enabled_at = datetime.now(UTC)
            recovery_codes = await self._issue_recovery_codes(admin)
            audit.record(
                self.db,
                actor_id=admin.id,
                action="admin.totp_enrolled",
                target_type="admin",
                target_id=admin.id,
                ip=ip,
            )
        session = await self._issue_session(admin, ip=ip, user_agent=user_agent)
        session.recovery_codes = recovery_codes
        return session

    async def recover(
        self, mfa_token: str, code: str, *, ip: str | None, user_agent: str | None
    ) -> AdminSession:
        """Use a single-use recovery code instead of TOTP."""
        claims = decode_token(mfa_token, AUD_MFA)
        admin = await self._active_admin(claims.admin_id)
        await self._count_attempt(claims.jti)
        row = await self.db.scalar(
            select(AdminRecoveryCode).where(
                AdminRecoveryCode.admin_id == admin.id,
                AdminRecoveryCode.code_hash == _hash_secret(code.strip().lower()),
                AdminRecoveryCode.used_at.is_(None),
            )
        )
        if row is None:
            raise InvalidTotpError("The recovery code is wrong or already used.")
        row.used_at = datetime.now(UTC)
        audit.record(
            self.db,
            actor_id=admin.id,
            action="admin.recovery_code_used",
            target_type="admin",
            target_id=admin.id,
            ip=ip,
        )
        return await self._issue_session(admin, ip=ip, user_agent=user_agent)

    # ── Sessions ─────────────────────────────────────────────────────────────────

    async def refresh(
        self, refresh_token: str, *, ip: str | None, user_agent: str | None
    ) -> AdminSession:
        """Rotate the refresh token. Presenting a revoked one ends every session of that admin."""
        row = await self.db.scalar(
            select(AdminRefreshToken)
            .where(AdminRefreshToken.token_hash == _hash_secret(refresh_token))
            .with_for_update()
        )
        now = datetime.now(UTC)
        if row is None:
            raise InvalidAdminTokenError("Refresh token is invalid.")
        if row.revoked_at is not None:
            await revoke_sessions(self.db, row.admin_id)  # reuse: assume theft
            await self.db.commit()
            raise InvalidAdminTokenError("Refresh token was already used; all sessions ended.")
        if _aware(row.expires_at) <= now:
            raise InvalidAdminTokenError("Refresh token has expired.")
        row.revoked_at = now
        admin = await self._active_admin(row.admin_id)
        return await self._issue_session(admin, ip=ip, user_agent=user_agent)

    async def logout(self, session_id: uuid.UUID) -> None:
        """End one session."""
        await self.db.execute(
            update(AdminRefreshToken)
            .where(AdminRefreshToken.id == session_id, AdminRefreshToken.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )

    async def step_up(self, admin: AdminUser, session_id: uuid.UUID, code: str) -> str:
        """Re-check TOTP; return a short-lived token tied to this session (Phase 9 approvals)."""
        await self._count_attempt(f"step-up:{session_id}")
        await self._check_totp(admin, code)
        return _encode(
            {"sub": str(admin.id), "sid": str(session_id)},
            AUD_STEP_UP,
            settings.ADMIN_STEP_UP_SECONDS,
        )

    async def change_password(
        self, admin: AdminUser, *, current: str, new: str, session_id: uuid.UUID, ip: str | None
    ) -> None:
        """Change the admin's own password; every other session ends."""
        if not verify_password(admin.password_hash, current):
            raise InvalidAdminCredentialsError("The current password is incorrect.")
        await check_password_policy(new, email=admin.email)
        admin.password_hash = hash_password(new)
        await self.db.execute(
            update(AdminRefreshToken)
            .where(
                AdminRefreshToken.admin_id == admin.id,
                AdminRefreshToken.id != session_id,
                AdminRefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(UTC))
        )
        audit.record(
            self.db,
            actor_id=admin.id,
            action="admin.password_changed",
            target_type="admin",
            target_id=admin.id,
            ip=ip,
        )

    async def session_admin(self, claims: AdminClaims) -> AdminUser:
        """The admin behind an access token, if the admin and the session are still valid."""
        admin = await self._active_admin(claims.admin_id)
        session = (
            await self.db.get(AdminRefreshToken, claims.session_id) if claims.session_id else None
        )
        if (
            session is None
            or session.admin_id != admin.id
            or session.revoked_at is not None
            or _aware(session.expires_at) <= datetime.now(UTC)
        ):
            raise InvalidAdminTokenError("This admin session has ended.")
        return admin

    # ── Helpers ──────────────────────────────────────────────────────────────────

    async def _mfa_admin(self, mfa_token: str) -> AdminUser:
        return await self._active_admin(decode_token(mfa_token, AUD_MFA).admin_id)

    async def _active_admin(self, admin_id: uuid.UUID) -> AdminUser:
        admin = await self.db.get(AdminUser, admin_id)
        if admin is None or not admin.is_active:
            raise InvalidAdminTokenError("This admin account is not active.")
        return admin

    async def _count_attempt(self, scope: str) -> None:
        key = f"admin_totp_attempts:{scope}"
        attempts = int(await self.redis.incr(key))
        if attempts == 1:
            await self.redis.expire(key, settings.ADMIN_MFA_TOKEN_SECONDS)
        if attempts > _TOTP_ATTEMPTS_PER_MFA_TOKEN:
            raise InvalidTotpError("Too many attempts. Sign in again.")

    async def _check_totp(self, admin: AdminUser, code: str) -> None:
        """Accept the current, previous or next 30-second code, each step only once."""
        totp = _totp(admin)
        now = time.time()
        code = code.strip()
        for drift in (0, -1, 1):
            moment = now + drift * _TOTP_STEP_SECONDS
            if hmac.compare_digest(totp.at(moment), code):
                step = totp.timecode(datetime.fromtimestamp(moment, UTC))
                fresh = await self.redis.set(
                    f"admin_totp_used:{admin.id}:{step}", "1", nx=True, ex=3 * _TOTP_STEP_SECONDS
                )
                if not fresh:
                    raise InvalidTotpError("This code was already used. Wait for the next one.")
                return
        raise InvalidTotpError("The code is incorrect.")

    async def _issue_recovery_codes(self, admin: AdminUser) -> list[str]:
        codes = [_new_recovery_code() for _ in range(RECOVERY_CODE_COUNT)]
        for code in codes:
            self.db.add(AdminRecoveryCode(admin_id=admin.id, code_hash=_hash_secret(code)))
        return codes

    async def _issue_session(
        self, admin: AdminUser, *, ip: str | None, user_agent: str | None
    ) -> AdminSession:
        refresh_token = f"art_{secrets.token_urlsafe(32)}"
        row = AdminRefreshToken(
            admin_id=admin.id,
            token_hash=_hash_secret(refresh_token),
            expires_at=datetime.now(UTC) + timedelta(seconds=settings.ADMIN_REFRESH_TOKEN_SECONDS),
            ip_address=ip,
            user_agent=user_agent,
        )
        self.db.add(row)
        admin.last_login_at = datetime.now(UTC)
        await self.db.flush()
        access_token = _encode(
            {"sub": str(admin.id), "sid": str(row.id), "role": admin.role.value},
            AUD_ACCESS,
            settings.ADMIN_ACCESS_TOKEN_SECONDS,
        )
        return AdminSession(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=settings.ADMIN_ACCESS_TOKEN_SECONDS,
            admin=admin,
        )
