"""The price oracle's health for the console (Phase 20, D-130): `GET /admin/market-data`.

Every admin sees the provider, the last refresh, errors, pauses and the quotes with their
age; SUPERADMIN also gets the key's credit usage (`/v1/key/info`, free, cached 10 min).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends
from redis.exceptions import RedisError

from app.admin.deps import AdminContext, require_admin
from app.api.routing import CommittingRoute
from app.core.config import settings
from app.core.redis import get_redis
from app.market_data import (
    ASSETS,
    ATTRIBUTION,
    MarketDataError,
    get_provider,
    is_fresh,
    provider_problem,
)
from app.market_data import cache as market_cache
from app.models.admin import AdminRole

logger = logging.getLogger(__name__)
router = APIRouter(route_class=CommittingRoute, prefix="/admin", tags=["admin"])

any_admin = require_admin()
KEY_INFO_SECONDS = 600


async def _key_info() -> dict[str, Any] | None:
    """Credit usage of the configured key (keyed CoinMarketCap only), cached."""
    try:
        cached = await (await get_redis()).get(market_cache.KEY_INFO_KEY)
    except RedisError:
        cached = None
    if cached:
        return dict(json.loads(cached))
    provider = get_provider()
    if provider is None or getattr(provider, "keyless", True) or not hasattr(provider, "key_info"):
        return None
    try:
        data = await provider.key_info()
    except MarketDataError as exc:
        return {"error": str(exc)}
    finally:
        await provider.aclose()
    usage = data.get("usage") or {}
    info = {
        "plan": data.get("plan") or {},
        "today": usage.get("current_day") or {},
        "month": usage.get("current_month") or {},
        "fetchedAt": datetime.now(UTC).isoformat(),
    }
    try:
        await (await get_redis()).set(
            market_cache.KEY_INFO_KEY, json.dumps(info), ex=KEY_INFO_SECONDS
        )
    except RedisError:
        logger.warning("Market key info cache write failed")
    return info


@router.get("/market-data")
async def market_data_status(admin: AdminContext = Depends(any_admin)) -> dict[str, Any]:
    """The price feed: provider, refresh state, quotes and (SUPERADMIN) credit usage."""
    status = await market_cache.read_json(market_cache.STATUS_KEY)
    quotes = []
    for asset in ASSETS:
        stored = await market_cache.read_quote(asset)
        quotes.append(
            {
                "asset": asset,
                "usd": str(stored.usd) if stored else None,
                "asOf": stored.as_of.isoformat() if stored else None,
                "source": stored.source if stored else None,
                "fresh": bool(stored and is_fresh(stored)),
            }
        )
    paused = await market_cache.read_until(market_cache.PAUSED_KEY)
    cooldown = await market_cache.read_until(market_cache.COOLDOWN_KEY)
    return {
        "provider": settings.MARKET_DATA_PROVIDER,
        "problem": provider_problem(),
        "refreshSeconds": settings.MARKET_REFRESH_SECONDS,
        "staleSeconds": settings.MARKET_STALE_SECONDS,
        "lastSuccessAt": status.get("last_success_at"),
        "lastError": status.get("last_error"),
        "lastErrorCode": status.get("last_error_code"),
        "lastErrorAt": status.get("last_error_at"),
        "lastCreditCount": status.get("last_credit_count"),
        "pausedUntil": paused.isoformat() if paused else None,
        "coolingDownUntil": cooldown.isoformat() if cooldown else None,
        "quotes": quotes,
        "keyInfo": await _key_info() if admin.admin.role == AdminRole.SUPERADMIN else None,
        "attribution": ATTRIBUTION,
    }
