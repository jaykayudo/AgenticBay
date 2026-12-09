"""The console's market data panel: `GET /admin/market-data` (Phase 20, task 9)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import admin_market
from app.core.config import settings
from app.main import app
from app.market_data import cache
from app.market_data.base import UsdQuote
from app.models.admin import AdminRole
from tests.admin_helpers import admin_client, signed_in_admin
from tests.fakes import FakeRedis


class KeyedProvider:
    name = "cmc"
    keyless = False
    calls = 0

    async def key_info(self) -> dict[str, Any]:
        KeyedProvider.calls += 1
        return {
            "plan": {"credit_limit_monthly": 15000},
            "usage": {"current_day": {"credits_used": 12}, "current_month": {"credits_used": 340}},
        }

    async def aclose(self) -> None:
        return None


@pytest.fixture(autouse=True)
def setup(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRedis]:
    fake = FakeRedis()

    async def get_redis() -> FakeRedis:
        return fake

    monkeypatch.setattr(cache, "get_redis", get_redis)
    monkeypatch.setattr(admin_market, "get_redis", get_redis)
    monkeypatch.setattr(admin_market, "get_provider", lambda: KeyedProvider())
    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "cmc")
    monkeypatch.setattr(settings, "CMC_API_KEY", "k")
    KeyedProvider.calls = 0
    app.dependency_overrides.clear()
    yield fake
    app.dependency_overrides.clear()


async def test_every_admin_sees_the_feed_and_superadmins_the_credits(
    db_session: AsyncSession,
) -> None:
    now = datetime.now(UTC)
    await cache.write_quotes({"SOL": UsdQuote("SOL", Decimal("63"), now, now, "cmc")})
    await cache.update_status(provider="cmc", last_success_at=now, last_credit_count=1)
    _, ops = await signed_in_admin(db_session, "ops@ops.io", AdminRole.OPS)
    _, root = await signed_in_admin(db_session, "root@ops.io", AdminRole.SUPERADMIN)
    await db_session.commit()

    async with admin_client(db_session) as http:
        as_ops = (await http.get("/api/admin/market-data", headers=ops)).json()
        as_root = (await http.get("/api/admin/market-data", headers=root)).json()
        again = (await http.get("/api/admin/market-data", headers=root)).json()

    assert as_ops["provider"] == "cmc" and as_ops["problem"] is None
    assert as_ops["lastSuccessAt"] == now.isoformat() and as_ops["keyInfo"] is None
    quotes = {q["asset"]: q for q in as_ops["quotes"]}
    assert quotes["SOL"]["usd"] == "63" and quotes["SOL"]["fresh"] is True
    assert quotes["XLM"]["usd"] is None and quotes["XLM"]["fresh"] is False
    assert as_root["keyInfo"]["today"] == {"credits_used": 12}
    assert again["keyInfo"] == as_root["keyInfo"] and KeyedProvider.calls == 1, "cached"
