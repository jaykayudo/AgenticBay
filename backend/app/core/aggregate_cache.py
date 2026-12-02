"""The aggregate cache (D-56, D-35): read-side aggregates kept in Redis for 20 minutes.

`cached_aggregate(name, params, compute)` returns the cached value of
`agg:<name>:<hash of params>`, or computes it. A value older than the TTL is stale:
the first caller to take a short lock recomputes it, while the others get the
stale copy at once (or, with nothing cached yet, wait briefly for the first
caller's result). Values are stored for twice the TTL so a stale copy is there to
serve.

Only aggregates go here (marketplace and agent stats, analytics, admin totals).
Never wallet balances, invoice status, transfers or anything a user acts on.

Redis down: every call computes (correct, just slower).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from pydantic_core import to_jsonable_python
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.redis import get_redis

logger = logging.getLogger(__name__)

T = TypeVar("T")
_LOCK_SECONDS = 30
_WAIT_SECONDS = 5.0
_POLL_SECONDS = 0.1


def cache_key(name: str, params: dict[str, Any]) -> str:
    """`agg:<name>:<sha256 of the sorted params>` (16 hex characters)."""
    blob = json.dumps(to_jsonable_python(params), sort_keys=True, separators=(",", ":"))
    return f"agg:{name}:{hashlib.sha256(blob.encode()).hexdigest()[:16]}"


async def cached_aggregate(
    name: str,
    params: dict[str, Any],
    compute: Callable[[], Awaitable[T]],
    *,
    ttl: int | None = None,
) -> T:
    """The aggregate `name` for `params`: cached, or computed once and cached.

    The value must be JSON-serialisable (dicts, lists, strings, numbers); it comes
    back as decoded JSON."""
    lifetime = ttl if ttl is not None else settings.AGGREGATE_CACHE_TTL_SECONDS
    if lifetime <= 0:
        return await compute()
    key = cache_key(name, params)
    lock = f"{key}:lock"
    try:
        redis = await get_redis()
        entry = _decode(await redis.get(key))
    except RedisError:
        logger.warning("Aggregate cache unavailable for %s: computing", name)
        return await compute()

    now = time.time()
    if entry is not None and now - entry["at"] < lifetime:
        return entry["value"]  # type: ignore[no-any-return]

    try:
        mine = bool(await redis.set(lock, "1", nx=True, ex=_LOCK_SECONDS))
    except RedisError:
        mine = True
    if not mine:
        if entry is not None:
            return entry["value"]  # type: ignore[no-any-return]  # stale, while another recomputes
        waited = 0.0
        while waited < _WAIT_SECONDS:
            await asyncio.sleep(_POLL_SECONDS)
            waited += _POLL_SECONDS
            try:
                entry = _decode(await redis.get(key))
            except RedisError:
                break
            if entry is not None:
                return entry["value"]  # type: ignore[no-any-return]
        return await compute()  # the other caller is slow or gone: don't wait forever

    try:
        value = await compute()
        payload = json.dumps({"at": time.time(), "value": to_jsonable_python(value)})
        try:
            await redis.set(key, payload, ex=lifetime * 2)
        except RedisError:
            logger.warning("Could not store aggregate %s", name)
        return json.loads(payload)["value"]  # type: ignore[no-any-return]
    finally:
        try:
            await redis.delete(lock)
        except RedisError:
            pass


async def invalidate(name: str, params: dict[str, Any]) -> None:
    """Drop one cached aggregate (e.g. after an admin changes what it counts)."""
    try:
        await (await get_redis()).delete(cache_key(name, params))
    except RedisError:
        pass


def _decode(raw: str | bytes | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        entry = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return entry if isinstance(entry, dict) and "at" in entry and "value" in entry else None


__all__ = ["cache_key", "cached_aggregate", "invalidate"]
