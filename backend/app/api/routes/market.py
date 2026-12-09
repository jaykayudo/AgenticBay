"""Market prices for signed-in users (Phase 20): `GET /api/market/prices`.

Served from the oracle's Redis cache only, never a live provider call, and only fresh
quotes (P-4). Display only: prices never move money (D-125).
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import Field

from app.api.dependencies.caller import get_caller_user
from app.core.config import settings
from app.market_data import ASSETS, ATTRIBUTION, ATTRIBUTION_URL, quote
from app.models.users import User
from app.schemas.sessions import CamelModel

router = APIRouter(prefix="/market", tags=["market"])


class MarketPriceRead(CamelModel):
    asset: str
    usd: str
    as_of: datetime
    source: str


class MarketPricesRead(CamelModel):
    prices: list[MarketPriceRead]
    available: bool
    provider: str
    attribution: str = Field(default=ATTRIBUTION)
    attribution_url: str = Field(default=ATTRIBUTION_URL)


@router.get("/prices", response_model=MarketPricesRead)
async def market_prices(user: User = Depends(get_caller_user)) -> MarketPricesRead:
    """The latest fresh USD quotes of USDC, XLM and SOL (missing ones are left out)."""
    del user
    prices = []
    for asset in ASSETS:
        q = await quote(asset)
        if q is not None:
            prices.append(
                MarketPriceRead(asset=asset, usd=str(q.usd), as_of=q.as_of, source=q.source)
            )
    return MarketPricesRead(
        prices=prices, available=bool(prices), provider=settings.MARKET_DATA_PROVIDER
    )
