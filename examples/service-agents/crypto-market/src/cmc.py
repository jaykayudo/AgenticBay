"""A small CoinMarketCap client: the four Basic-plan endpoints this agent reads.

- `v3 /cryptocurrency/listings/latest`: the top coins by market cap
- `v1 /global-metrics/quotes/latest`: total market cap, volume, dominance
- `v3 /fear-and-greed/latest`: the sentiment index
- `v1 /cryptocurrency/map` and `v3 /cryptocurrency/quotes/latest`: find a coin, then its quote

With a key the requests go to `/<version>/...` with the `X-CMC_PRO_API_KEY` header;
keyless (development) they go to `/public-api/<version>/...` without it. CMC answers
errors with HTTP 200 too: `status.error_code` other than "0" is an error (`CmcError`).
Numbers are returned as CMC sends them; the analyst writes the text, never this module.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from .config import settings

MAP_TTL_SECONDS = 24 * 3600
MAP_LIMIT = 5000  # the highest-ranked active coins


class CmcError(Exception):
    """CoinMarketCap didn't answer (an outage, a quota, a bad key): no numbers to use."""

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


def _usd(raw: dict[str, Any]) -> dict[str, Any]:
    """The USD quote of a coin: v3 sends a list, v1/v2 a dict keyed by currency."""
    quote = raw.get("quote")
    if isinstance(quote, list):
        return next((q for q in quote if q.get("symbol") == "USD"), {})
    if isinstance(quote, dict):
        return dict(quote.get("USD") or {})
    return {}


def simplify_coin(raw: dict[str, Any]) -> dict[str, Any]:
    """The fields the analysis uses, from one v3 coin object."""
    usd = _usd(raw)
    return {
        "id": raw.get("id"),
        "name": raw.get("name"),
        "symbol": raw.get("symbol"),
        "slug": raw.get("slug"),
        "rank": raw.get("cmc_rank"),
        "price_usd": usd.get("price"),
        "percent_change_1h": usd.get("percent_change_1h"),
        "percent_change_24h": usd.get("percent_change_24h"),
        "percent_change_7d": usd.get("percent_change_7d"),
        "percent_change_30d": usd.get("percent_change_30d"),
        "volume_24h_usd": usd.get("volume_24h"),
        "volume_change_24h": usd.get("volume_change_24h"),
        "market_cap_usd": usd.get("market_cap"),
        "market_cap_dominance": usd.get("market_cap_dominance"),
        "circulating_supply": raw.get("circulating_supply"),
        "max_supply": raw.get("max_supply"),
        "last_updated": usd.get("last_updated") or raw.get("last_updated"),
    }


def simplify_global(raw: dict[str, Any]) -> dict[str, Any]:
    usd = dict((raw.get("quote") or {}).get("USD") or {})
    return {
        "total_market_cap_usd": usd.get("total_market_cap"),
        "total_market_cap_change_24h": usd.get("total_market_cap_yesterday_percentage_change"),
        "total_volume_24h_usd": usd.get("total_volume_24h"),
        "total_volume_change_24h": usd.get("total_volume_24h_yesterday_percentage_change"),
        "btc_dominance": raw.get("btc_dominance"),
        "btc_dominance_change_24h": raw.get("btc_dominance_24h_percentage_change"),
        "eth_dominance": raw.get("eth_dominance"),
        "stablecoin_market_cap_usd": usd.get("stablecoin_market_cap"),
        "defi_market_cap_usd": usd.get("defi_market_cap"),
        "active_cryptocurrencies": raw.get("active_cryptocurrencies"),
        "last_updated": raw.get("last_updated"),
    }


class CmcClient:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        keyless: bool | None = None,
        base_url: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = settings.CMC_API_KEY if api_key is None else api_key
        self.keyless = settings.CMC_KEYLESS if keyless is None else keyless
        self.base_url = (base_url or settings.CMC_BASE_URL).rstrip("/")
        self._client = client
        self._map: list[dict[str, Any]] = []
        self._map_at = 0.0

    @property
    def configured(self) -> bool:
        return self.keyless or bool(self.api_key)

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """`data` of one call; raises CmcError on any failure."""
        if not self.configured:
            raise CmcError("CMC_API_KEY is not set (or set CMC_KEYLESS=true for development)")
        url = self.base_url + ("/public-api" if self.keyless else "") + path
        headers = {"Accept": "application/json"}
        if not self.keyless:
            headers["X-CMC_PRO_API_KEY"] = self.api_key
        client = self._client or httpx.AsyncClient(timeout=settings.CMC_TIMEOUT_SECONDS)
        try:
            response = await client.get(url, params=params, headers=headers)
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise CmcError(f"CoinMarketCap request failed: {type(exc).__name__}") from exc
        finally:
            if self._client is None:
                await client.aclose()
        status = body.get("status") if isinstance(body, dict) else None
        code = str((status or {}).get("error_code", "0"))
        if code not in ("0", "", "None") or response.status_code >= 400:
            message = (status or {}).get("error_message") or f"HTTP {response.status_code}"
            raise CmcError(f"CoinMarketCap error {code}: {message}", code)
        if not isinstance(body, dict) or "data" not in body:
            raise CmcError("CoinMarketCap sent no data")
        return body["data"]

    async def listings(self, top: int) -> list[dict[str, Any]]:
        data = await self.get(
            "/v3/cryptocurrency/listings/latest", {"limit": top, "convert": "USD"}
        )
        return [simplify_coin(c) for c in data or []]

    async def global_metrics(self) -> dict[str, Any]:
        return simplify_global(await self.get("/v1/global-metrics/quotes/latest", {"convert": "USD"}))

    async def fear_and_greed(self) -> dict[str, Any]:
        data = await self.get("/v3/fear-and-greed/latest")
        return {
            "value": data.get("value"),
            "classification": data.get("value_classification"),
            "updated": data.get("update_time"),
        }

    async def coin_map(self) -> list[dict[str, Any]]:
        """Active coins by rank (one call a day; reused between sessions)."""
        if self._map and time.monotonic() - self._map_at < MAP_TTL_SECONDS:
            return self._map
        data = await self.get(
            "/v1/cryptocurrency/map",
            {"listing_status": "active", "sort": "cmc_rank", "limit": MAP_LIMIT},
        )
        self._map = [
            {"id": c.get("id"), "name": c.get("name"), "symbol": c.get("symbol"),
             "slug": c.get("slug"), "rank": c.get("rank")}
            for c in data or []
            if c.get("is_active", 1)
        ]
        self._map_at = time.monotonic()
        return self._map

    async def quote(self, coin_id: int) -> dict[str, Any]:
        data = await self.get(
            "/v3/cryptocurrency/quotes/latest", {"id": coin_id, "convert": "USD"}
        )
        coins = data if isinstance(data, list) else list((data or {}).values())
        if not coins:
            raise CmcError(f"CoinMarketCap has no quote for coin {coin_id}")
        return simplify_coin(coins[0])


def find_coins(coins: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Candidates for "Solana", "solana" (slug) or "SOL" (symbol), best rank first.

    An exact name or slug wins outright; a symbol can match several coins (SOL is
    Solana and Wrapped Solana), and then the user picks.
    """
    q = query.strip()
    lowered = q.lower()
    by_rank = sorted(coins, key=lambda c: c.get("rank") or 10**9)
    exact = [
        c for c in by_rank
        if str(c.get("slug", "")).lower() == lowered.replace(" ", "-")
        or str(c.get("name", "")).lower() == lowered
    ]
    if exact:
        return exact[:1]
    return [c for c in by_rank if str(c.get("symbol", "")).upper() == q.upper()][:5]


cmc = CmcClient()
