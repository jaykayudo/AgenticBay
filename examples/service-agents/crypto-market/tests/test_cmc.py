"""The CoinMarketCap client against recorded responses (no network)."""

from __future__ import annotations

import httpx
import pytest

from src.cmc import CmcClient, CmcError, find_coins
from tests.conftest import fixture

ROUTES = {
    "/v3/cryptocurrency/listings/latest": "listings",
    "/v1/global-metrics/quotes/latest": "global",
    "/v3/fear-and-greed/latest": "fear",
    "/v1/cryptocurrency/map": "map",
    "/v3/cryptocurrency/quotes/latest": "quotes",
}


def make_client(*, keyless: bool = False, answer: str | None = None, status: int = 200):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path.removeprefix("/public-api")
        return httpx.Response(status, json=fixture(answer or ROUTES[path]))

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = CmcClient(api_key="" if keyless else "k-123", keyless=keyless,
                       base_url="https://pro-api.coinmarketcap.com", client=http)
    return client, seen


@pytest.mark.asyncio
async def test_keyed_calls_send_the_key_header():
    client, seen = make_client()
    coins = await client.listings(3)

    assert seen[0].url.path == "/v3/cryptocurrency/listings/latest"
    assert seen[0].headers["X-CMC_PRO_API_KEY"] == "k-123"
    assert seen[0].url.params["limit"] == "3"
    assert [c["symbol"] for c in coins] == ["BTC", "ETH", "SOL"]
    assert coins[2]["price_usd"] == pytest.approx(61.15)
    assert coins[2]["rank"] == 7


@pytest.mark.asyncio
async def test_keyless_calls_use_the_public_api_without_a_key():
    client, seen = make_client(keyless=True)
    sentiment = await client.fear_and_greed()

    assert seen[0].url.path == "/public-api/v3/fear-and-greed/latest"
    assert "X-CMC_PRO_API_KEY" not in seen[0].headers
    assert sentiment["value"] == 5 and sentiment["classification"] == "Extreme fear"


@pytest.mark.asyncio
async def test_global_metrics_and_a_coin_quote_are_simplified():
    client, _ = make_client()
    metrics = await client.global_metrics()
    sol = await client.quote(5426)

    assert metrics["total_market_cap_usd"] > 1e12
    assert metrics["btc_dominance"] is not None
    assert sol["name"] == "Solana" and sol["percent_change_7d"] is not None
    assert sol["volume_24h_usd"] > 0


@pytest.mark.asyncio
async def test_an_error_code_in_a_200_answer_is_an_error():
    client, _ = make_client(answer="error_1022")
    with pytest.raises(CmcError) as caught:
        await client.listings(5)
    assert caught.value.code == "1022"


@pytest.mark.asyncio
async def test_a_server_error_is_an_error():
    client, _ = make_client(answer="error_1022", status=500)
    with pytest.raises(CmcError):
        await client.global_metrics()


@pytest.mark.asyncio
async def test_without_a_key_nothing_is_called():
    client = CmcClient(api_key="", keyless=False)
    assert not client.configured
    with pytest.raises(CmcError, match="CMC_API_KEY"):
        await client.global_metrics()


@pytest.mark.asyncio
async def test_the_coin_map_keeps_active_coins_and_is_reused():
    client, seen = make_client()
    first = await client.coin_map()
    await client.coin_map()

    assert len(seen) == 1, "cached for a day"
    assert {c["slug"] for c in first} >= {"solana", "wrapped-solana"}
    assert "solcoin" not in {c["slug"] for c in first}, "inactive coins are left out"


@pytest.mark.asyncio
async def test_finding_coins_by_name_slug_or_symbol():
    client, _ = make_client()
    coins = await client.coin_map()

    assert [c["name"] for c in find_coins(coins, "Solana")] == ["Solana"]
    assert [c["name"] for c in find_coins(coins, "wrapped solana")] == ["Wrapped Solana"]
    assert [c["name"] for c in find_coins(coins, "sol")][:2] == ["Solana", "Wrapped Solana"]
    assert find_coins(coins, "nothing-like-this") == []
