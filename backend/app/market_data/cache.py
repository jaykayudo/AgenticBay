"""Quotes and refresh state in Redis (D-126, D-129: the latest quote only, no history).

Keys (per mode's Redis DB):
- `market:quote:<ASSET>`: the latest `UsdQuote` (JSON); staleness is judged on read
- `market:status`: provider, last success and last error (JSON)
- `market:backoff`: transient failures in a row; `market:cooldown_until`, `market:paused_until`
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from redis.exceptions import RedisError

from app.core.redis import get_redis
from app.market_data.base import UsdQuote

logger = logging.getLogger(__name__)

QUOTE_PREFIX = "market:quote:"
STATUS_KEY = "market:status"
BACKOFF_KEY = "market:backoff"
COOLDOWN_KEY = "market:cooldown_until"
PAUSED_KEY = "market:paused_until"
KEY_INFO_KEY = "market:key_info"
QUOTE_TTL_SECONDS = 7 * 24 * 3600  # kept for display of "last known"; staleness is separate


async def write_quotes(quotes: dict[str, UsdQuote]) -> None:
    """Store each quote under `market:quote:<ASSET>`."""
    redis = await get_redis()
    for asset, quote in quotes.items():
        await redis.set(QUOTE_PREFIX + asset, quote.to_json(), ex=QUOTE_TTL_SECONDS)


async def read_quote(asset: str) -> UsdQuote | None:
    """The stored quote, fresh or not (None if there's none or Redis is down)."""
    try:
        raw = await (await get_redis()).get(QUOTE_PREFIX + asset.upper())
    except RedisError:
        logger.warning("Market quote read failed for %s", asset)
        return None
    return UsdQuote.from_json(raw) if raw else None


async def read_json(key: str) -> dict[str, Any]:
    """A JSON object from Redis ({} if missing or Redis is down)."""
    try:
        raw = await (await get_redis()).get(key)
    except RedisError:
        return {}
    return json.loads(raw) if raw else {}


async def write_json(key: str, value: dict[str, Any], ttl: int | None = None) -> None:
    """Store a JSON object (optionally expiring)."""
    await (await get_redis()).set(key, json.dumps(value, default=str), ex=ttl)


async def update_status(**fields: Any) -> dict[str, Any]:
    """Merge fields into `market:status`; returns the new status."""
    status = await read_json(STATUS_KEY)
    status.update({k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in fields.items()})
    await write_json(STATUS_KEY, status)
    return status


async def read_until(key: str) -> datetime | None:
    """A stored deadline (cool-down or pause), or None."""
    try:
        raw = await (await get_redis()).get(key)
    except RedisError:
        return None
    return datetime.fromisoformat(raw) if raw else None


async def write_until(key: str, until: datetime | None) -> None:
    """Set or clear a deadline."""
    redis = await get_redis()
    if until is None:
        await redis.delete(key)
    else:
        await redis.set(key, until.isoformat())


async def next_backoff() -> int:
    """Transient failures in a row, counting this one."""
    redis = await get_redis()
    return int(await redis.incr(BACKOFF_KEY))


async def reset_backoff() -> None:
    """A success clears the transient-failure count."""
    await (await get_redis()).delete(BACKOFF_KEY)
