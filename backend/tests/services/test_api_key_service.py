from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.modes import NetworkMode
from app.core.security import verify_password
from app.models.api_keys import ApiKeyAuditAction, ApiKeyScope
from app.repositories.api_key_repo import ApiKeyRepository
from app.services import api_key_service as service_module
from app.services.api_key_service import (
    ApiKeyForbiddenError,
    ApiKeyInvalidError,
    ApiKeyLimitError,
    ApiKeyRateLimitError,
    ApiKeyService,
    KeyLimits,
    ip_allowed,
)
from tests.conftest import make_user


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.counts: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        del ex
        self.values[key] = value

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)

    async def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key: str, seconds: int) -> None:
        del key, seconds


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    redis = FakeRedis()

    async def get_fake_redis() -> FakeRedis:
        return redis

    monkeypatch.setattr(service_module, "get_redis", get_fake_redis)
    return redis


async def test_generate_key_returns_raw_key_once_and_stores_hash(
    db_session: AsyncSession,
) -> None:
    user = await make_user(db_session)

    created = await ApiKeyService(db_session).generate_key(
        user.id,
        name="Production Backend",
        scopes=[ApiKeyScope.AGENTS_READ, ApiKeyScope.SESSIONS_WRITE],
        expires_in_days=30,
    )

    assert created.raw_key.startswith("ab_local_"), "the deployment's mode is in the prefix"
    assert len(created.raw_key) >= 50
    assert created.api_key.key_prefix == created.raw_key[:16]
    assert created.api_key.key_hash != created.raw_key
    assert verify_password(created.raw_key, created.api_key.key_hash)
    assert created.api_key.scopes == ["agents:read", "sessions:write"]
    assert created.api_key.network_mode == "LOCAL"
    assert created.api_key.expires_at is not None

    logs = await ApiKeyRepository(db_session).get_audit_logs(created.api_key.id)
    assert len(logs) == 1
    assert logs[0].action == ApiKeyAuditAction.CREATED


async def test_validate_and_get_user_uses_cache(
    db_session: AsyncSession,
    fake_redis: FakeRedis,
) -> None:
    user = await make_user(db_session)
    created = await ApiKeyService(db_session).generate_key(
        user.id,
        name="Sandbox",
    )

    user_id, key_id = await ApiKeyService(db_session).validate_and_get_user(created.raw_key)

    assert user_id == str(user.id)
    assert key_id == created.api_key.id
    cached = fake_redis.values[f"apikey_cache:{created.api_key.key_prefix}"]
    assert cached.startswith(f"{user.id}:{created.api_key.id}:")

    # The cache holds the whole key's fingerprint: its prefix alone doesn't pass
    forged = created.api_key.key_prefix + "x" * 40
    assert await ApiKeyService(db_session).validate_and_get_user(forged) == (None, None)


async def test_revoke_invalidates_key_and_cache(
    db_session: AsyncSession,
    fake_redis: FakeRedis,
) -> None:
    user = await make_user(db_session)
    created = await ApiKeyService(db_session).generate_key(
        user.id,
        name="Sandbox",
    )
    fake_redis.values[f"apikey_cache:{created.api_key.key_prefix}"] = (
        f"{user.id}:{created.api_key.id}"
    )

    revoked = await ApiKeyService(db_session).revoke_key(
        created.api_key.id,
        user.id,
        reason="not needed",
    )

    assert revoked.is_active is False
    assert revoked.revoked_reason == "not needed"
    assert f"apikey_cache:{created.api_key.key_prefix}" not in fake_redis.values
    assert await ApiKeyRepository(db_session).validate_key(created.raw_key) is None


async def test_generate_key_enforces_active_key_limit(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    service = ApiKeyService(db_session)

    for index in range(settings.API_KEY_MAX_ACTIVE):
        await service.generate_key(
            user.id,
            name=f"Key {index}",
        )

    with pytest.raises(ApiKeyLimitError):
        await service.generate_key(
            user.id,
            name="One too many",
        )


async def test_expire_stale_keys_marks_expired_key_inactive(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    created = await ApiKeyService(db_session).generate_key(
        user.id,
        name="Temporary",
    )
    created.api_key.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()

    count = await ApiKeyRepository(db_session).expire_stale_keys()

    assert count == 1
    assert created.api_key.is_active is False
    assert created.api_key.revoked_reason == "expired"


@pytest.fixture
def local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "NETWORK_MODE", NetworkMode.LOCAL)


async def test_a_key_from_another_mode_is_rejected(
    db_session: AsyncSession, fake_redis: FakeRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "NETWORK_MODE", NetworkMode.TESTNET)
    user = await make_user(db_session)
    created = await ApiKeyService(db_session).generate_key(user.id, name="Testnet")
    assert created.raw_key.startswith("ab_test_")

    monkeypatch.setattr(settings, "NETWORK_MODE", NetworkMode.MAINNET)
    with pytest.raises(ApiKeyInvalidError):
        await ApiKeyService(db_session).authenticate(created.raw_key)


async def test_authenticate_checks_scope_and_ip(
    db_session: AsyncSession, fake_redis: FakeRedis, local_mode: None
) -> None:
    user = await make_user(db_session)
    created = await ApiKeyService(db_session).generate_key(
        user.id,
        name="Read only",
        scopes=[ApiKeyScope.AGENTS_READ],
        limits=KeyLimits(ip_allowlist=["10.0.0.0/24"]),
    )
    service = ApiKeyService(db_session)

    auth = await service.authenticate(created.raw_key, ip="10.0.0.7", scope=ApiKeyScope.AGENTS_READ)
    assert auth.user.id == user.id and auth.api_key.id == created.api_key.id
    with pytest.raises(ApiKeyForbiddenError, match="payments:write"):
        await service.authenticate(created.raw_key, ip="10.0.0.7", scope="payments:write")
    with pytest.raises(ApiKeyForbiddenError, match="IP"):
        await service.authenticate(created.raw_key, ip="10.0.1.7", scope="agents:read")
    with pytest.raises(ApiKeyInvalidError):
        await service.authenticate("ab_local_" + "y" * 43)


async def test_scope_rate_limit(
    db_session: AsyncSession,
    fake_redis: FakeRedis,
    local_mode: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(service_module.SCOPE_RATE_LIMITS, "payments:write", 2)
    user = await make_user(db_session)
    created = await ApiKeyService(db_session).generate_key(user.id, name="Payer")
    service = ApiKeyService(db_session)
    for _ in range(2):
        await service.authenticate(created.raw_key, scope=ApiKeyScope.PAYMENTS_WRITE)
    with pytest.raises(ApiKeyRateLimitError):
        await service.authenticate(created.raw_key, scope=ApiKeyScope.PAYMENTS_WRITE)
    # Other scopes have their own budget
    await service.authenticate(created.raw_key, scope=ApiKeyScope.AGENTS_READ)


async def test_limits_are_validated_and_kept_on_rotation(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    service = ApiKeyService(db_session)
    with pytest.raises(ValueError, match="scope"):
        await service.generate_key(user.id, name="Bad", scopes=["search"])
    with pytest.raises(ValueError, match="chain"):
        await service.generate_key(user.id, name="Bad", limits=KeyLimits(allowed_chains=["BTC"]))
    with pytest.raises(ValueError, match="IP"):
        await service.generate_key(user.id, name="Bad", limits=KeyLimits(ip_allowlist=["nope"]))

    created = await service.generate_key(
        user.id,
        name="Limited",
        limits=KeyLimits(
            spend_limit_per_job=Decimal("5"),
            spend_limit_per_day=Decimal("20"),
            allowed_chains=["stellar"],
            ip_allowlist=["203.0.113.4"],
        ),
    )
    key = created.api_key
    assert key.spend_limit_per_job == Decimal("5") and key.allowed_chains == ["STELLAR"]
    assert key.ip_allowlist == ["203.0.113.4/32"]

    updated = await service.update_key(
        key.id,
        user.id,
        limits=KeyLimits(spend_limit_per_day=Decimal("50")),
        clear=frozenset({"spend_limit_per_job"}),
    )
    assert updated.spend_limit_per_job is None and updated.spend_limit_per_day == Decimal("50")
    assert updated.allowed_chains == ["STELLAR"], "limits not sent are unchanged"

    rotated = await service.rotate_key(key.id, user.id)
    assert rotated.api_key.spend_limit_per_day == Decimal("50")
    assert rotated.api_key.ip_allowlist == ["203.0.113.4/32"]


def test_ip_allowlist() -> None:
    assert ip_allowed([], None)
    assert ip_allowed(["192.168.1.0/24"], "192.168.1.200")
    assert not ip_allowed(["192.168.1.0/24"], "192.168.2.1")
    assert not ip_allowed(["192.168.1.0/24"], None)
    assert ip_allowed(["2001:db8::/32", "127.0.0.1/32"], "2001:db8::1")
