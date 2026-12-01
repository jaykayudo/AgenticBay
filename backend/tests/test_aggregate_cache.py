"""The aggregate cache (D-56): 20-minute values, one computation per miss."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from redis.exceptions import RedisError

from app.core import aggregate_cache
from app.core.aggregate_cache import cache_key, cached_aggregate
from app.core.config import settings
from tests.fakes import FakeRedis


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()

    async def _get_redis() -> FakeRedis:
        return fake

    monkeypatch.setattr(aggregate_cache, "get_redis", _get_redis)
    monkeypatch.setattr(settings, "AGGREGATE_CACHE_TTL_SECONDS", 1200)
    return fake


class Counter:
    def __init__(self, value: Any = None, delay: float = 0) -> None:
        self.calls = 0
        self.value = value if value is not None else {"total": 1}
        self.delay = delay

    async def __call__(self) -> Any:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.value


def test_keys_hash_the_sorted_params() -> None:
    assert cache_key("x", {"a": 1, "b": 2}) == cache_key("x", {"b": 2, "a": 1})
    assert cache_key("x", {"a": 1}) != cache_key("x", {"a": 2})
    assert cache_key("dash", {}).startswith("agg:dash:")


async def test_a_second_request_within_the_ttl_is_not_computed(redis: FakeRedis) -> None:
    compute = Counter({"jobs": 3})
    first = await cached_aggregate("dashboard", {"range": "7d"}, compute)
    second = await cached_aggregate("dashboard", {"range": "7d"}, compute)
    other = await cached_aggregate("dashboard", {"range": "30d"}, compute)
    assert first == second == {"jobs": 3} and other == {"jobs": 3}
    assert compute.calls == 2, "the same params are computed once"
    key = cache_key("dashboard", {"range": "7d"})
    assert redis.ttls[key] == 2400, "kept for twice the TTL so a stale copy can be served"


async def test_concurrent_misses_compute_once(redis: FakeRedis) -> None:
    compute = Counter({"jobs": 5}, delay=0.3)
    results = await asyncio.gather(*(cached_aggregate("dashboard", {}, compute) for _ in range(5)))
    assert results == [{"jobs": 5}] * 5
    assert compute.calls == 1


async def test_a_stale_value_is_served_while_one_caller_recomputes(redis: FakeRedis) -> None:
    key = cache_key("dashboard", {})
    redis.values[key] = json.dumps({"at": 0, "value": {"jobs": "old"}})  # long expired
    redis.values[f"{key}:lock"] = "1"  # someone else is recomputing
    compute = Counter({"jobs": "new"})
    assert await cached_aggregate("dashboard", {}, compute) == {"jobs": "old"}
    assert compute.calls == 0
    del redis.values[f"{key}:lock"]
    assert await cached_aggregate("dashboard", {}, compute) == {"jobs": "new"}
    assert compute.calls == 1 and f"{key}:lock" not in redis.values


async def test_redis_down_or_ttl_zero_computes(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken() -> Any:
        raise RedisError("down")

    monkeypatch.setattr(aggregate_cache, "get_redis", broken)
    monkeypatch.setattr(settings, "AGGREGATE_CACHE_TTL_SECONDS", 1200)
    compute = Counter()
    await cached_aggregate("x", {}, compute)
    await cached_aggregate("x", {}, compute)
    assert compute.calls == 2
    assert await cached_aggregate("x", {}, compute, ttl=0) == {"total": 1}
