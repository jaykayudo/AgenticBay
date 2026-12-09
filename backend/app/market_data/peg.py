"""The USDC depeg alert (Phase 20, D-127 item 3): after each successful refresh.

USDC outside `market.usdc_peg_band` for `market.usdc_depeg_refreshes` refreshes in a
row emails FINANCE and SUPERADMIN once (`admin_usdc_depeg`); coming back into the band
after an alert emails `admin_usdc_peg_restored`. An alert only: payments, invoices and
limits never change with the price (D-125).
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.notifier import MONEY_ROLES, AdminNotifier
from app.core.platform_settings import (
    MARKET_USDC_DEPEG_REFRESHES,
    MARKET_USDC_PEG_BAND,
    platform_settings,
)
from app.core.redis import get_redis
from app.market_data.base import ATTRIBUTION, UsdQuote

STREAK_KEY = "market:depeg:streak"
ALERTED_KEY = "market:depeg:alerted"
_ABOUT = uuid.uuid5(uuid.NAMESPACE_URL, "usdc-peg")


async def check_peg(db: AsyncSession, usdc: UsdQuote) -> str | None:
    """Update the streak with this quote; returns the event sent, if any."""
    band = await platform_settings.get(db, MARKET_USDC_PEG_BAND)
    needed = await platform_settings.get(db, MARKET_USDC_DEPEG_REFRESHES)
    low, high = Decimal(band["low"]), Decimal(band["high"])
    try:
        redis = await get_redis()
        if low <= usdc.usd <= high:
            await redis.delete(STREAK_KEY)
            if await redis.delete(ALERTED_KEY):
                _notify(db, "admin_usdc_peg_restored", usdc, band, 0)
                return "admin_usdc_peg_restored"
            return None
        streak = int(await redis.incr(STREAK_KEY))
        if streak < needed or not await redis.set(ALERTED_KEY, "1", nx=True):
            return None
    except RedisError:
        return None
    _notify(db, "admin_usdc_depeg", usdc, band, streak)
    return "admin_usdc_depeg"


def _notify(
    db: AsyncSession, event: str, usdc: UsdQuote, band: dict[str, str], streak: int
) -> None:
    data: dict[str, Any] = {
        "price": f"{usdc.usd:.4f}",
        "as_of": usdc.as_of.strftime("%Y-%m-%d %H:%M UTC"),
        "low": band["low"],
        "high": band["high"],
        "refreshes": str(streak),
        "attribution": ATTRIBUTION,
    }
    AdminNotifier.notify(db, event, MONEY_ROLES, data, about=_ABOUT)
