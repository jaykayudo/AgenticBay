"""CoinMarketCap provider: keyed Pro API, or the keyless public API (LOCAL only, P-2).

One call per refresh: `GET /v3/cryptocurrency/quotes/latest?id=…&convert=USD` (1 credit
for our three assets). Parsing follows what the API returned live on 2026-12-09:

- v3 `data` is an array and each coin's `quote` is an array of `{symbol, price, …}`;
  older versions key both by id and currency, so both shapes are read;
- `status.error_code` is a string, "0" on success;
- the keyless API can answer HTTP 200 with `error_code` "500" ("system is busy") or
  "1022" ("limit for anonymous access"), so the code is checked, not only the status.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.market_data.base import (
    ASSETS,
    FailureKind,
    MarketDataError,
    UsdQuote,
)

logger = logging.getLogger(__name__)

QUOTES_PATH = "/v3/cryptocurrency/quotes/latest"
KEYLESS_PREFIX = "/public-api"

# D-130, plus what the keyless API answers
_CONFIG_CODES = frozenset({"1001", "1002", "1003", "1004", "1005", "1006", "1007"})
_QUOTA_PERIODS = {"1009": "daily", "1010": "monthly", "1022": "anonymous"}
_TRANSIENT_CODES = frozenset({"1008", "1011", "500"})


def _parse_time(value: Any) -> datetime:
    if not value:
        return datetime.now(UTC)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _usd_quote(coin: dict[str, Any]) -> dict[str, Any] | None:
    """The USD entry of a coin's `quote` (v3: an array; v1/v2: keyed by currency)."""
    quote = coin.get("quote")
    if isinstance(quote, list):
        return next((q for q in quote if str(q.get("symbol")).upper() == "USD"), None)
    if isinstance(quote, dict):
        usd = quote.get("USD")
        return usd if isinstance(usd, dict) else None
    return None


def classify(http_status: int, code: str | None, message: str) -> MarketDataError:
    """The error for a non-successful answer (D-130)."""
    if code in _QUOTA_PERIODS:
        return MarketDataError(
            message, kind=FailureKind.QUOTA, code=code, period=_QUOTA_PERIODS[code]
        )
    if code in _CONFIG_CODES or http_status in (401, 402, 403):
        return MarketDataError(message, kind=FailureKind.CONFIG, code=code)
    if code in _TRANSIENT_CODES or http_status == 429 or http_status >= 500:
        return MarketDataError(message, kind=FailureKind.TRANSIENT, code=code)
    return MarketDataError(message, kind=FailureKind.OTHER, code=code)


def parse_quotes(
    body: dict[str, Any], assets: Sequence[str], *, source: str
) -> dict[str, UsdQuote]:
    """Quotes for `assets` from a successful response body."""
    by_id = {coin_id: asset for asset, coin_id in ASSETS.items() if asset in assets}
    data = body.get("data")
    coins = data if isinstance(data, list) else list((data or {}).values())
    fetched = datetime.now(UTC)
    out: dict[str, UsdQuote] = {}
    for coin in coins:
        if isinstance(coin, list):  # v2 keys by id with a list per id
            coin = coin[0] if coin else {}
        asset = by_id.get(int(coin.get("id", 0) or 0))
        usd = _usd_quote(coin)
        if asset is None or usd is None or usd.get("price") is None:
            continue
        try:
            price = Decimal(str(usd["price"]))
        except InvalidOperation:
            continue
        out[asset] = UsdQuote(
            asset=asset,
            usd=price,
            as_of=_parse_time(usd.get("last_updated") or coin.get("last_updated")),
            fetched_at=fetched,
            source=source,
        )
    return out


class CoinMarketCapProvider:
    """The Pro API with our key, or the keyless public API (no key, IP-limited)."""

    def __init__(
        self,
        *,
        api_key: str = "",
        base_url: str = "https://pro-api.coinmarketcap.com",
        keyless: bool = False,
        client: httpx.AsyncClient | None = None,
        timeout: float = 10.0,
    ) -> None:
        if not keyless and not api_key:
            raise ValueError("the keyed CoinMarketCap provider needs an API key")
        self.keyless = keyless
        self.name = "cmc_keyless" if keyless else "cmc"
        self.base_url = base_url.rstrip("/") + (KEYLESS_PREFIX if keyless else "")
        headers = {"Accept": "application/json", "Accept-Encoding": "deflate, gzip"}
        if not keyless:
            headers["X-CMC_PRO_API_KEY"] = api_key
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._headers = headers
        self.last_credit_count: int | None = None

    async def get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        """One API call: the response body on success, MarketDataError otherwise."""
        try:
            response = await self._client.get(
                f"{self.base_url}{path}", params=params, headers=self._headers
            )
        except httpx.HTTPError as exc:
            raise MarketDataError(
                f"CoinMarketCap unreachable: {exc}", kind=FailureKind.TRANSIENT
            ) from exc
        try:
            body = response.json()
        except ValueError:
            body = {}
        status = body.get("status") if isinstance(body, dict) else None
        status = status if isinstance(status, dict) else {}
        code = str(status.get("error_code")) if status.get("error_code") is not None else None
        message = str(status.get("error_message") or f"HTTP {response.status_code}")
        credits = status.get("credit_count")
        self.last_credit_count = (
            int(credits) if isinstance(credits, int | str) and str(credits).isdigit() else None
        )
        if response.status_code != 200 or code not in (None, "0"):
            raise classify(response.status_code, code, message)
        return body if isinstance(body, dict) else {}

    async def quotes(self, assets: Sequence[str]) -> dict[str, UsdQuote]:
        """Latest USD quotes of `assets` (ids, never symbols, D-130)."""
        ids = [str(ASSETS[a]) for a in assets if a in ASSETS]
        if not ids:
            return {}
        body = await self.get(QUOTES_PATH, {"id": ",".join(ids), "convert": "USD"})
        quotes = parse_quotes(body, assets, source=self.name)
        if not quotes:
            raise MarketDataError("CoinMarketCap returned no quotes", kind=FailureKind.OTHER)
        return quotes

    async def key_info(self) -> dict[str, Any]:
        """`/v1/key/info` (free): the plan's credit usage. Keyed only."""
        if self.keyless:
            raise MarketDataError("no key info without a key", kind=FailureKind.CONFIG)
        body = await self.get("/v1/key/info", {})
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    async def aclose(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()
