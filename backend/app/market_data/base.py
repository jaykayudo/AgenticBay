"""Price oracle types (Phase 20, D-124): what a provider returns and how it fails.

Prices feed alerts, reports, suggestions and display only. They never move money
(D-125): the money path may not import this package (an import-linter contract).
"""

from __future__ import annotations

import enum
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

# The assets the platform prices, by their permanent CoinMarketCap ids. Arc needs no
# entry: its gas is USDC.
ASSETS: dict[str, int] = {"USDC": 3408, "XLM": 512, "SOL": 5426}

ATTRIBUTION = "Data provided by CoinMarketCap.com"
ATTRIBUTION_URL = "https://coinmarketcap.com/"


@dataclass(frozen=True)
class UsdQuote:
    """One asset's price in USD, as of the provider's own timestamp."""

    asset: str
    usd: Decimal
    as_of: datetime
    fetched_at: datetime
    source: str

    def to_json(self) -> str:
        """Serialized for Redis (the price as a decimal string)."""
        return json.dumps(
            {
                "asset": self.asset,
                "usd": str(self.usd),
                "as_of": self.as_of.isoformat(),
                "fetched_at": self.fetched_at.isoformat(),
                "source": self.source,
            }
        )

    @classmethod
    def from_json(cls, raw: str) -> UsdQuote:
        """Read back what `to_json` wrote."""
        data = json.loads(raw)
        return cls(
            asset=data["asset"],
            usd=Decimal(data["usd"]),
            as_of=datetime.fromisoformat(data["as_of"]),
            fetched_at=datetime.fromisoformat(data["fetched_at"]),
            source=data["source"],
        )


class FailureKind(enum.StrEnum):
    """How the refresh task reacts to a failure (D-130)."""

    TRANSIENT = "transient"  # retry later with backoff (rate limit, busy, 5xx, network)
    QUOTA = "quota"  # credits used up: pause until the reset
    CONFIG = "config"  # bad or missing key, endpoint not in the plan: alert, don't retry
    OTHER = "other"


class MarketDataError(Exception):
    """A provider call that returned no usable quotes."""

    def __init__(
        self,
        message: str,
        *,
        kind: FailureKind,
        code: str | None = None,
        period: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.code = code
        # For QUOTA: "daily", "monthly" or "anonymous" (keyless)
        self.period = period


class PriceProvider(Protocol):
    """Where quotes come from (CoinMarketCap, keyless CoinMarketCap, fixed)."""

    name: str

    async def quotes(self, assets: Sequence[str]) -> dict[str, UsdQuote]:
        """The latest USD quote of each asset it knows; raises MarketDataError."""
        ...

    async def aclose(self) -> None:
        """Release any HTTP client."""
        ...
