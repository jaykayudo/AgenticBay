"""The price oracle's providers, parsing, errors, freshness and settings (Phase 20, task 1).

The fixtures are CoinMarketCap answers recorded or observed on 2026-12-09.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

import app.market_data as market
from app.core import startup
from app.core.config import settings
from app.market_data import cache
from app.market_data.base import FailureKind, MarketDataError, UsdQuote
from app.market_data.cmc import CoinMarketCapProvider, classify, parse_quotes
from app.market_data.fixed import FixedPriceProvider
from app.payments.core.enums import Chain, NetworkMode, TokenSymbol
from app.payments.core.tokens import TokenRef
from tests.fakes import FakeRedis

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()

    async def get_redis() -> FakeRedis:
        return fake

    monkeypatch.setattr(cache, "get_redis", get_redis)
    return fake


def provider_with(
    responses: list[httpx.Response], *, keyless: bool
) -> tuple[CoinMarketCapProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return responses.pop(0)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return CoinMarketCapProvider(api_key="k-123", keyless=keyless, client=client), seen


def test_v3_quotes_parse_to_exact_decimals() -> None:
    quotes = parse_quotes(fixture("quotes_latest_v3.json"), ["USDC", "XLM", "SOL"], source="cmc")

    assert set(quotes) == {"USDC", "XLM", "SOL"}
    assert quotes["SOL"].usd == Decimal("62.80089791766275")
    assert quotes["USDC"].as_of == datetime(2026, 12, 9, 16, 1, 4, tzinfo=UTC)
    assert quotes["XLM"].source == "cmc"


def test_older_shapes_keyed_by_id_and_currency_parse_too() -> None:
    body = {
        "data": {"5426": {"id": 5426, "quote": {"USD": {"price": 61.5, "last_updated": None}}}},
        "status": {"error_code": 0},
    }
    assert parse_quotes(body, ["SOL"], source="cmc")["SOL"].usd == Decimal("61.5")


@pytest.mark.parametrize(
    ("status", "code", "kind", "period"),
    [
        (200, "500", FailureKind.TRANSIENT, None),  # keyless "system is busy" inside a 200
        (200, "1022", FailureKind.QUOTA, "anonymous"),  # keyless anonymous limit
        (429, "1008", FailureKind.TRANSIENT, None),
        (429, "1009", FailureKind.QUOTA, "daily"),
        (429, "1010", FailureKind.QUOTA, "monthly"),
        (401, "1002", FailureKind.CONFIG, None),
        (403, "1006", FailureKind.CONFIG, None),
        (502, None, FailureKind.TRANSIENT, None),
        (400, None, FailureKind.OTHER, None),
    ],
)
def test_errors_are_classified_for_the_refresh_task(
    status: int, code: str | None, kind: FailureKind, period: str | None
) -> None:
    error = classify(status, code, "x")
    assert (error.kind, error.period) == (kind, period)


async def test_keyless_calls_the_public_api_without_a_key() -> None:
    provider, seen = provider_with(
        [httpx.Response(200, json=fixture("quotes_latest_v3.json"))], keyless=True
    )

    quotes = await provider.quotes(["USDC", "XLM", "SOL"])

    assert provider.name == "cmc_keyless" and len(quotes) == 3
    request = seen[0]
    assert request.url.path == "/public-api/v3/cryptocurrency/quotes/latest"
    assert request.url.params["id"] == "3408,512,5426" and request.url.params["convert"] == "USD"
    assert "X-CMC_PRO_API_KEY" not in request.headers
    assert provider.last_credit_count == 1


async def test_keyed_calls_send_the_key_and_raise_on_error_codes() -> None:
    provider, seen = provider_with(
        [
            httpx.Response(200, json=fixture("error_busy_500.json")),
            httpx.Response(200, json=fixture("error_1022_anonymous_limit.json")),
        ],
        keyless=False,
    )

    with pytest.raises(MarketDataError) as busy:
        await provider.quotes(["SOL"])
    with pytest.raises(MarketDataError) as limited:
        await provider.quotes(["SOL"])

    assert seen[0].url.path == "/v3/cryptocurrency/quotes/latest"
    assert seen[0].headers["X-CMC_PRO_API_KEY"] == "k-123"
    assert busy.value.kind == FailureKind.TRANSIENT
    assert (limited.value.kind, limited.value.code) == (FailureKind.QUOTA, "1022")


async def test_an_unreachable_api_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    provider = CoinMarketCapProvider(
        keyless=True, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(MarketDataError) as caught:
        await provider.quotes(["USDC"])
    assert caught.value.kind == FailureKind.TRANSIENT


async def test_fixed_prices_come_back_stamped_now() -> None:
    quotes = await FixedPriceProvider({"usdc": "1", "SOL": "60"}).quotes(["USDC", "SOL", "XLM"])
    assert {a: q.usd for a, q in quotes.items()} == {"USDC": Decimal(1), "SOL": Decimal(60)}


async def test_reads_give_fresh_quotes_only(
    redis: FakeRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "fixed")
    now = datetime.now(UTC)
    old = now - timedelta(seconds=settings.MARKET_STALE_SECONDS + 1)
    await cache.write_quotes(
        {
            "SOL": UsdQuote("SOL", Decimal("60"), now, now, "fixed"),
            "XLM": UsdQuote("XLM", Decimal("0.12"), old, old, "fixed"),
        }
    )
    sol = TokenRef(Chain.SOLANA, TokenSymbol.SOL, 9, native=True)

    assert (await market.quote("SOL")) is not None
    assert await market.quote("XLM") is None, "stale: never guess (P-4)"
    assert await market.quote("USDC") is None, "missing"
    assert await market.usd_value(2_500_000_000, sol) == Decimal("150")

    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "off")
    assert await market.quote("SOL") is None, "off: no prices anywhere"


def test_the_provider_follows_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "cmc")
    monkeypatch.setattr(settings, "CMC_API_KEY", "")
    assert market.get_provider() is None and "CMC_API_KEY" in (market.provider_problem() or "")
    monkeypatch.setattr(settings, "CMC_API_KEY", "k")
    assert market.get_provider().name == "cmc"  # type: ignore[union-attr]
    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "cmc_keyless")
    assert market.get_provider().name == "cmc_keyless"  # type: ignore[union-attr]
    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "off")
    assert market.get_provider() is None


@pytest.mark.parametrize(
    ("mode", "provider", "key", "ok"),
    [
        (NetworkMode.LOCAL, "cmc_keyless", "", True),
        (NetworkMode.TESTNET, "cmc_keyless", "", False),
        (NetworkMode.DEMO, "cmc_keyless", "", False),
        (NetworkMode.TESTNET, "cmc", "", False),
        (NetworkMode.TESTNET, "cmc", "k", True),
        (NetworkMode.LOCAL, "cmc", "", True),  # a warning only
        (NetworkMode.MAINNET, "fixed", "", False),
        (NetworkMode.DEMO, "fixed", "", True),
    ],
)
def test_startup_checks_the_provider_against_the_mode(
    monkeypatch: pytest.MonkeyPatch, mode: NetworkMode, provider: str, key: str, ok: bool
) -> None:
    monkeypatch.setattr(settings, "NETWORK_MODE", mode)
    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", provider)
    monkeypatch.setattr(settings, "CMC_API_KEY", key)
    if ok:
        startup.check_market_data()
    else:
        with pytest.raises(startup.StartupCheckError):
            startup.check_market_data()
