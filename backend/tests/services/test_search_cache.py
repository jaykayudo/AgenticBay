"""Marketplace search cache on Redis (C5, D-35, GAP-SRCH-04)."""

from __future__ import annotations

from typing import Any

from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.platform_settings import MARKETPLACE_CATEGORIES
from app.models.agents import AgentStatus
from app.services.search_service import SearchService
from tests.conftest import make_agent, make_user


class FakeCache:
    def __init__(self, *, broken: bool = False) -> None:
        self.values: dict[str, Any] = {}
        self.broken = broken

    async def get(self, key: str) -> Any | None:
        if self.broken:
            raise RedisConnectionError("down")
        return self.values.get(key)

    async def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        if self.broken:
            raise RedisConnectionError("down")
        self.values[key] = value


def search(db: AsyncSession, cache: FakeCache) -> SearchService:
    return SearchService(db, vector_search=object(), cache=cache)  # type: ignore[arg-type]


async def test_featured_caches_ids_not_orm_objects(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.ACTIVE)
    cache = FakeCache()

    first = await search(db_session, cache).featured(limit=3)

    assert [a.id for a in first] == [agent.id]
    assert cache.values == {"featured:3": [str(agent.id)]}


async def test_featured_cache_hit_drops_agents_no_longer_active(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    live = await make_agent(db_session, owner.id, status=AgentStatus.ACTIVE)
    paused = await make_agent(db_session, owner.id, status=AgentStatus.PAUSED)
    cache = FakeCache()
    cache.values["featured:3"] = [str(paused.id), str(live.id)]

    agents = await search(db_session, cache).featured(limit=3)

    assert [a.id for a in agents] == [live.id]


async def test_stats_and_categories_round_trip_through_the_cache(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    await make_agent(db_session, owner.id, categories=["Research", "retired"])
    cache = FakeCache()
    service = search(db_session, cache)

    stats = await service.stats()
    categories = await service.categories()

    # stats moved to the aggregate cache (Phase 17); category counts stay in the search cache
    assert stats["totalAgents"] == 1 and stats["demo"] is True
    assert cache.values["category_counts"] == {"Research": 1, "retired": 1}
    # The configured list (marketplace.categories), in its order, with counts; a category
    # that isn't configured any more isn't listed
    names = [c["category"] for c in categories]
    assert names == MARKETPLACE_CATEGORIES.default
    assert {"category": "Research", "agentCount": 1} in categories
    assert {"category": "Code", "agentCount": 0} in categories


async def test_redis_outage_falls_back_to_the_database(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    await make_agent(db_session, owner.id)

    stats = await search(db_session, FakeCache(broken=True)).stats()

    assert stats["totalAgents"] == 1
