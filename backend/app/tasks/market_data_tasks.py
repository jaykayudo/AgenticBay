"""Market data (Phase 20): refresh the USD quotes into Redis (beat, every
MARKET_REFRESH_SECONDS). Prices never move money (D-125)."""

from __future__ import annotations

from typing import Any

from app.core.database import AsyncSessionLocal
from app.market_data.refresh import refresh_quotes
from app.tasks.tracking import tracked_task


@tracked_task("market_data.refresh", lock_seconds=120)
async def refresh_market_data() -> dict[str, Any]:
    """One CoinMarketCap call for USDC, XLM and SOL (1 credit), or a skip while paused."""
    async with AsyncSessionLocal() as db:
        result = await refresh_quotes(db)
        await db.commit()  # the quota and config alerts
    return result
