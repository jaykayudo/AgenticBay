"""The quote refresh: success, backoff, pauses and one alert per pause (Phase 20, task 2)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import platform_settings as settings_module
from app.core.config import settings
from app.market_data import cache, peg, refresh
from app.market_data.base import FailureKind, MarketDataError, UsdQuote
from app.market_data.refresh import pause_until, refresh_quotes
from app.tasks.schedule import build_beat_schedule
from tests.fakes import FakeRedis

NOW = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)


class ScriptedProvider:
    """Answers with quotes or raises, in order."""

    name = "cmc"

    def __init__(self, *answers: MarketDataError | None) -> None:
        self.answers = list(answers)
        self.calls = 0
        self.last_credit_count = 1

    async def quotes(self, assets: Sequence[str]) -> dict[str, UsdQuote]:
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, MarketDataError):
            raise answer
        return {a: UsdQuote(a, Decimal("1"), NOW, NOW, self.name) for a in assets}

    async def aclose(self) -> None:
        return None


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()

    async def get_redis() -> FakeRedis:
        return fake

    monkeypatch.setattr(cache, "get_redis", get_redis)
    monkeypatch.setattr(refresh, "get_redis", get_redis)
    monkeypatch.setattr(peg, "get_redis", get_redis)
    monkeypatch.setattr(settings_module, "get_redis", get_redis)
    return fake


async def outbox_events(db: AsyncSession) -> list[str]:
    from sqlalchemy import select  # noqa: PLC0415

    from app.models.outbox import OutboxEvent  # noqa: PLC0415

    return [e.payload.get("event") for e in await db.scalars(select(OutboxEvent))]


async def test_a_refresh_stores_the_quotes_and_the_status(
    redis: FakeRedis, db_session: AsyncSession
) -> None:
    result = await refresh_quotes(db_session, provider=ScriptedProvider(None), now=NOW)

    assert result == {"quotes": ["SOL", "USDC", "XLM"], "credits": 1}
    assert (await cache.read_quote("SOL")) is not None
    status = await cache.read_json(cache.STATUS_KEY)
    assert status["provider"] == "cmc" and status["last_error"] is None
    assert status["last_success_at"] == NOW.isoformat()


async def test_transient_failures_back_off_then_recover(
    redis: FakeRedis, db_session: AsyncSession
) -> None:
    busy = MarketDataError("busy", kind=FailureKind.TRANSIENT, code="500")
    provider = ScriptedProvider(busy, busy, None)

    first = await refresh_quotes(db_session, provider=provider, now=NOW)
    skipped = await refresh_quotes(db_session, provider=provider, now=NOW + timedelta(seconds=30))
    second = await refresh_quotes(db_session, provider=provider, now=NOW + timedelta(minutes=1))
    recovered = await refresh_quotes(db_session, provider=provider, now=NOW + timedelta(minutes=4))

    assert first["retry_after"] == (NOW + timedelta(minutes=1)).isoformat()
    assert "cooling down" in skipped["skipped"] and provider.calls == 3
    assert second["retry_after"] == (NOW + timedelta(minutes=3)).isoformat(), "2 minutes next"
    assert recovered["quotes"] and redis.values.get(cache.BACKOFF_KEY) is None
    status = await cache.read_json(cache.STATUS_KEY)
    assert status["last_error_code"] is None and status["last_error_at"] is None, "all cleared"


async def test_a_quota_pauses_until_the_reset_and_alerts_once(
    redis: FakeRedis, db_session: AsyncSession
) -> None:
    daily = MarketDataError("cap", kind=FailureKind.QUOTA, code="1009", period="daily")
    provider = ScriptedProvider(daily, daily)

    first = await refresh_quotes(db_session, provider=provider, now=NOW)
    later = await refresh_quotes(db_session, provider=provider, now=NOW + timedelta(hours=2))
    await db_session.flush()

    assert first["paused_until"] == datetime(2026, 12, 10, tzinfo=UTC).isoformat()
    assert "paused" in later["skipped"] and provider.calls == 1
    assert await outbox_events(db_session) == ["admin_market_data_quota"]


async def test_a_config_error_pauses_an_hour_and_alerts(
    redis: FakeRedis, db_session: AsyncSession
) -> None:
    bad_key = MarketDataError("invalid key", kind=FailureKind.CONFIG, code="1002")

    result = await refresh_quotes(db_session, provider=ScriptedProvider(bad_key), now=NOW)
    await db_session.flush()

    assert result["paused_until"] == (NOW + timedelta(hours=1)).isoformat()
    assert await outbox_events(db_session) == ["admin_market_data_config"]


def test_pauses_end_at_the_right_reset() -> None:
    monthly = MarketDataError("x", kind=FailureKind.QUOTA, period="monthly")
    anonymous = MarketDataError("x", kind=FailureKind.QUOTA, period="anonymous")
    assert pause_until(monthly, NOW) == datetime(2027, 1, 1, tzinfo=UTC)
    assert pause_until(anonymous, NOW) == NOW + timedelta(hours=1)


async def test_nothing_is_called_when_market_data_is_off_or_unconfigured(
    redis: FakeRedis, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "off")
    assert "off" in (await refresh_quotes(db_session, now=NOW))["skipped"]
    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "cmc")
    monkeypatch.setattr(settings, "CMC_API_KEY", "")
    assert "CMC_API_KEY" in (await refresh_quotes(db_session, now=NOW))["skipped"]


def test_the_refresh_runs_on_the_beat_schedule() -> None:
    entry = build_beat_schedule(settings)["market_data.refresh"]
    assert entry["schedule"] == timedelta(seconds=settings.MARKET_REFRESH_SECONDS)


async def test_usdc_off_its_peg_alerts_once_after_the_streak_and_again_on_recovery(
    redis: FakeRedis, db_session: AsyncSession
) -> None:
    def usdc(price: str) -> UsdQuote:
        return UsdQuote("USDC", Decimal(price), NOW, NOW, "fixed")

    sent = [await peg.check_peg(db_session, usdc(p)) for p in ("1.0", "0.97", "0.97")]
    third = await peg.check_peg(db_session, usdc("0.96"))
    fourth = await peg.check_peg(db_session, usdc("0.96"))
    back = await peg.check_peg(db_session, usdc("1.0"))
    calm = await peg.check_peg(db_session, usdc("1.0"))
    await db_session.flush()

    assert sent == [None, None, None] and third == "admin_usdc_depeg"
    assert fourth is None, "once per episode"
    assert back == "admin_usdc_peg_restored" and calm is None
    assert await outbox_events(db_session) == ["admin_usdc_depeg", "admin_usdc_peg_restored"]
