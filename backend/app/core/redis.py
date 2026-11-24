import asyncio
import json
import weakref
from typing import Any

import redis.asyncio as aioredis

from app.core.config import settings

# One client per event loop: a redis.asyncio connection belongs to the loop that opened it.
# The web app has one loop; Celery workers have one per process; tests create many.
_clients: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, aioredis.Redis] = (
    weakref.WeakKeyDictionary()
)


async def get_redis() -> aioredis.Redis:
    """The shared Redis client for the running event loop."""
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None:
        client = aioredis.from_url(settings.REDIS_URL, encoding="utf-8", decode_responses=True)
        _clients[loop] = client
    return client


async def close_redis() -> None:
    """Close the running loop's client (call on shutdown)."""
    client = _clients.pop(asyncio.get_running_loop(), None)
    if client is not None:
        await client.aclose()


class RedisCache:
    def __init__(self, prefix: str = "", default_ttl: int = 300):
        self.prefix = prefix
        self.default_ttl = default_ttl

    def _key(self, key: str) -> str:
        return f"{self.prefix}:{key}" if self.prefix else key

    async def get(self, key: str) -> Any | None:
        redis = await get_redis()
        value = await redis.get(self._key(key))
        if value is None:
            return None
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return value

    async def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        redis = await get_redis()
        serialized = json.dumps(value) if not isinstance(value, str) else value
        await redis.set(self._key(key), serialized, ex=ttl or self.default_ttl)

    async def delete(self, key: str) -> None:
        redis = await get_redis()
        await redis.delete(self._key(key))

    async def exists(self, key: str) -> bool:
        redis = await get_redis()
        return bool(await redis.exists(self._key(key)))

    async def invalidate_pattern(self, pattern: str) -> None:
        redis = await get_redis()
        keys = await redis.keys(self._key(pattern))
        if keys:
            await redis.delete(*keys)
