"""The platform's USD price oracle (Phase 20, D-124…D-130): CoinMarketCap quotes for USDC,
XLM and SOL, refreshed by a beat task into Redis and read from there.

Prices never move money (D-125). Consumers: alerts, reports, the suggested network fee,
wallet hints and read endpoints. The money path may not import this package
(import-linter contract "Prices never move money").

Read API:
- `await quote("SOL")`: the latest quote, or None when missing or stale (P-4: never guess)
- `await usd_value(amount_base, token_ref)`: base units of a token in USD, or None
- `get_provider()`: the configured provider, or None (off, or not configured)
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from app.core.config import settings
from app.market_data.base import (
    ASSETS,
    ATTRIBUTION,
    ATTRIBUTION_URL,
    FailureKind,
    MarketDataError,
    PriceProvider,
    UsdQuote,
)
from app.market_data.cache import read_quote
from app.payments.core.tokens import TokenRef


def provider_problem() -> str | None:
    """Why no provider runs with the current settings, or None if one does."""
    name = settings.MARKET_DATA_PROVIDER
    if name == "off":
        return "Market data is off (MARKET_DATA_PROVIDER=off)."
    if name == "cmc" and not settings.CMC_API_KEY:
        return "CMC_API_KEY isn't set."
    return None


def get_provider() -> PriceProvider | None:
    """The configured provider; None when it's off or not configured."""
    if provider_problem() is not None:
        return None
    name = settings.MARKET_DATA_PROVIDER
    if name == "fixed":
        from app.market_data.fixed import FixedPriceProvider  # noqa: PLC0415

        return FixedPriceProvider(settings.MARKET_FIXED_PRICES)
    from app.market_data.cmc import CoinMarketCapProvider  # noqa: PLC0415

    return CoinMarketCapProvider(
        api_key=settings.CMC_API_KEY,
        base_url=settings.CMC_BASE_URL,
        keyless=name == "cmc_keyless",
    )


def is_fresh(q: UsdQuote, *, now: datetime | None = None) -> bool:
    """Not older than MARKET_STALE_SECONDS (by the provider's own timestamp)."""
    age = ((now or datetime.now(UTC)) - q.as_of).total_seconds()
    return age <= settings.MARKET_STALE_SECONDS


async def quote(asset: str) -> UsdQuote | None:
    """The latest fresh quote of `asset`; None if missing, stale or market data is off."""
    if settings.MARKET_DATA_PROVIDER == "off":
        return None
    stored = await read_quote(asset)
    return stored if stored is not None and is_fresh(stored) else None


async def usd_value(amount_base: int, token: TokenRef) -> Decimal | None:
    """`amount_base` of `token` in USD (not rounded), or None without a fresh price."""
    q = await quote(token.symbol.value)
    if q is None:
        return None
    return Decimal(amount_base) / (Decimal(10) ** token.decimals) * q.usd


__all__ = [
    "ASSETS",
    "ATTRIBUTION",
    "ATTRIBUTION_URL",
    "FailureKind",
    "MarketDataError",
    "PriceProvider",
    "UsdQuote",
    "get_provider",
    "is_fresh",
    "provider_problem",
    "quote",
    "usd_value",
]
