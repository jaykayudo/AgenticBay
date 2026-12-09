"""Fixed prices (`MARKET_DATA_PROVIDER=fixed`): automated tests, CI, and DEMO without a key."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

from app.market_data.base import UsdQuote


class FixedPriceProvider:
    """The same prices every time, stamped now."""

    name = "fixed"

    def __init__(self, prices: dict[str, str]) -> None:
        self.prices = {asset.upper(): Decimal(str(usd)) for asset, usd in prices.items()}

    async def quotes(self, assets: Sequence[str]) -> dict[str, UsdQuote]:
        """The configured price of each asset it has."""
        now = datetime.now(UTC)
        return {
            asset: UsdQuote(
                asset=asset, usd=self.prices[asset], as_of=now, fetched_at=now, source=self.name
            )
            for asset in assets
            if asset in self.prices
        }

    async def aclose(self) -> None:
        """Nothing to close."""
        return None
