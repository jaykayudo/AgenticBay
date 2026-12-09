"""`get_usd_prices` (Phase 20, D-132 option b): narrow, cache-only, always listed."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.agents.user_agent.tools import market_prices
from app.agents.user_agent.tools.market_prices import UsdPricesTool
from app.market_data import ATTRIBUTION, UsdQuote
from tests.test_user_agent.conftest import build_agent

NOW = datetime(2026, 12, 9, 20, 0, tzinfo=UTC)


@pytest.fixture
def cached(monkeypatch: pytest.MonkeyPatch) -> dict[str, UsdQuote]:
    """The fresh quotes `quote()` returns (anything missing is unavailable)."""
    quotes: dict[str, UsdQuote] = {}

    async def fake_quote(asset: str) -> UsdQuote | None:
        return quotes.get(asset)

    monkeypatch.setattr(market_prices, "quote", fake_quote)
    return quotes


def tool() -> UsdPricesTool:
    agent, _, _ = build_agent([])
    found = agent.tools["get_usd_prices"]
    assert isinstance(found, UsdPricesTool), "always in the tool list"
    return found


async def test_fresh_prices_come_with_the_attribution(cached: dict[str, UsdQuote]) -> None:
    cached["XLM"] = UsdQuote("XLM", Decimal("0.2512"), NOW, NOW, "cmc")

    result = await tool().execute({"assets": ["xlm", "SOL"]})

    assert result["prices"] == [{"asset": "XLM", "usd": "0.2512", "as_of": NOW.isoformat()}]
    assert result["unavailable"] == ["SOL"], "a stale or missing price is never guessed"
    assert result["attribution"] == ATTRIBUTION
    assert "never used for any payment" in result["note"]


async def test_with_no_fresh_price_it_says_so(cached: dict[str, UsdQuote]) -> None:
    result = await tool().execute({})

    assert result["prices"] == [] and result["unavailable"] == ["USDC", "XLM", "SOL"]
    assert "attribution" not in result
    assert "don't estimate" in result["message"]


async def test_other_coins_are_declined_with_the_crypto_market_suggestion(
    cached: dict[str, UsdQuote],
) -> None:
    result = await tool().execute({"assets": ["BTC"]})

    assert "BTC" in result["error"] and "crypto-market" in result["error"]


def test_the_description_limits_the_tool_to_fee_explanations() -> None:
    spec = tool().spec()

    assert spec.input_schema["properties"]["assets"]["items"]["enum"] == ["USDC", "XLM", "SOL"]
    assert "ONLY to explain a network fee" in spec.description
    assert "crypto-market" in spec.description
