from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from redis.exceptions import RedisError
from sqlalchemy import ColumnElement, Select, and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agents.orchestrator.vector_search import VectorSearch
from app.core.config import settings
from app.core.redis import RedisCache
from app.models.agents import Agent, AgentAction, AgentStatus
from app.models.jobs import Job
from app.models.payments import AgentPayoutAddress
from app.models.reviews import Review, ReviewStatus
from app.payments.core.enums import ReadinessStatus
from app.payments.invoices import paid_volume
from app.payments.registry import enabled_chains
from app.payments.tiers import FundingSummary, funding_summary
from app.services.capabilities import price_range

MarketplaceSort = Literal["relevance", "rating", "price_asc", "price_desc", "jobs"]


class MarketplaceSearchError(Exception):
    """Raised when marketplace search cannot be completed."""


logger = logging.getLogger(__name__)
SEARCH_CACHE_PREFIX = "search"


@dataclass(frozen=True)
class PaginationMeta:
    """Paging details for a marketplace listing."""

    total: int
    page: int
    page_size: int
    has_next: bool


@dataclass(frozen=True)
class MarketplaceListResult:
    """One page of active agents with its paging details."""

    agents: list[Agent]
    meta: PaginationMeta


@dataclass(frozen=True)
class MarketplaceSearchHit:
    """An agent matched by semantic search, with its score and a short reason."""

    agent: Agent
    relevance_score: float
    match_reason: str
    payable_chains: tuple[str, ...] = ()
    # {"min", "max", "token", "quoted"} over the agent's priced actions (GAP-SRCH-02)
    price_range: dict[str, Any] | None = None
    # {"tier", "funded", "principal_cap"} (funded services, D-47)
    funding: FundingSummary | None = None


@dataclass(frozen=True)
class MarketplaceSearchResult:
    """Semantic search results, plus the enriched query and the orchestrator's pick."""

    query: str
    enriched_query: str
    orchestrator_suggestion: str
    results: list[MarketplaceSearchHit]


def speed_limit_seconds(speed: str | None) -> int | None:
    """Turn a marketplace speed filter (for example `same_day`) into a maximum job duration in
    seconds; None means no limit.
    """
    limits = {
        "instant": 15 * 60,
        "under_1_hour": 60 * 60,
        "same_day": 24 * 60 * 60,
        "one_to_three_days": 3 * 24 * 60 * 60,
        "three_to_seven_days": 7 * 24 * 60 * 60,
    }
    return limits.get(speed or "")


def payable_agent_clause() -> ColumnElement[bool]:
    """Agents with an active READY payout address on an enabled chain (D-45)."""
    return exists().where(
        AgentPayoutAddress.agent_id == Agent.id,
        AgentPayoutAddress.replaced_at.is_(None),
        AgentPayoutAddress.readiness_status == ReadinessStatus.READY,
        AgentPayoutAddress.chain.in_(enabled_chains()),
    )


class SearchService:
    """Marketplace browsing and semantic search over active agents."""

    def __init__(
        self,
        db: AsyncSession,
        *,
        vector_search: VectorSearch | None = None,
        cache: RedisCache | None = None,
    ) -> None:
        self.db = db
        self.vector_search = vector_search or VectorSearch()
        # Shared across web instances (D-35); a Redis outage falls back to the database.
        self.cache = cache or RedisCache(
            prefix=SEARCH_CACHE_PREFIX, default_ttl=settings.SEARCH_CACHE_TTL_SECONDS
        )

    async def _cache_get(self, key: str) -> Any | None:
        try:
            return await self.cache.get(key)
        except RedisError:
            logger.warning("Search cache read failed for %s; using the database", key)
            return None

    async def _cache_set(self, key: str, value: Any) -> None:
        try:
            await self.cache.set(key, value)
        except RedisError:
            logger.warning("Search cache write failed for %s", key)

    async def list_agents(
        self,
        *,
        category: str | None,
        min_rating: float | None,
        max_price: Decimal | None,
        speed: str | None,
        sort: MarketplaceSort,
        page: int,
        page_size: int,
        q: str | None,
    ) -> MarketplaceListResult:
        """List active agents with filters, sorting and paging."""
        page = max(1, page)
        page_size = min(max(1, page_size), 100)
        stmt = self._base_active_agent_query()
        stmt = self._apply_filters(
            stmt,
            category=category,
            min_rating=min_rating,
            max_price=max_price,
            speed=speed,
            q=q,
        )

        total = await self._count(stmt)
        stmt = self._apply_sort(stmt, sort=sort, q=q)
        result = await self.db.execute(
            stmt.offset((page - 1) * page_size)
            .limit(page_size)
            .options(selectinload(Agent.actions))
        )
        agents = list(result.scalars().unique().all())

        return MarketplaceListResult(
            agents=agents,
            meta=PaginationMeta(
                total=total,
                page=page,
                page_size=page_size,
                has_next=page * page_size < total,
            ),
        )

    async def get_agent_detail(self, agent_id: uuid.UUID) -> Agent | None:
        """Load one active agent with its actions, or None if it isn't active."""
        result = await self.db.execute(
            select(Agent)
            .where(Agent.id == agent_id, Agent.status == AgentStatus.ACTIVE)
            .options(selectinload(Agent.actions))
        )
        return result.scalar_one_or_none()

    async def get_reviews(self, agent_id: uuid.UUID, *, limit: int = 10) -> list[Review]:
        """The agent's most recent published reviews."""
        result = await self.db.execute(
            select(Review)
            .where(Review.agent_id == agent_id, Review.status == ReviewStatus.PUBLISHED)
            .order_by(Review.created_at.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def search(
        self, *, query: str, limit: int = 10, chain: str | None = None
    ) -> MarketplaceSearchResult:
        """Semantic search: enrich the query, search the vector index, then rank and explain the
        hits. `chain` keeps only agents payable on that chain (D-03: no swaps).
        """
        normalized_query = query.strip()
        if not normalized_query:
            raise MarketplaceSearchError("Search query is required.")

        enriched_query = await self.enrich_query(normalized_query)
        raw_hits = await self.vector_search.search(query=enriched_query, top_k=limit)
        hits_by_id = {
            str(hit.get("id")): float(hit.get("similarity_score") or hit.get("score") or 0)
            for hit in raw_hits
            if hit.get("id")
        }

        agents = await self._agents_by_ranked_ids(list(hits_by_id.keys()))
        if not agents:
            agents = await self._keyword_fallback(normalized_query, limit)
            hits_by_id = {
                str(agent.id): max(0.3, 0.72 - (index * 0.04)) for index, agent in enumerate(agents)
            }

        chains = await self._payable_chains([agent.id for agent in agents[:limit]])
        ranges = await self._price_ranges([agent.id for agent in agents[:limit]])
        funding = await self._funding(agents[:limit])
        wanted = chain.strip().upper() if chain else None
        ranked_hits = [
            MarketplaceSearchHit(
                agent=agent,
                relevance_score=round(hits_by_id.get(str(agent.id), 0), 4),
                match_reason=self.build_match_reason(agent, normalized_query),
                payable_chains=tuple(chains.get(agent.id, [])),
                price_range=ranges.get(agent.id),
                funding=funding.get(agent.id),
            )
            for agent in agents[:limit]
            if chains.get(agent.id) and (wanted is None or wanted in chains[agent.id])
        ]

        return MarketplaceSearchResult(
            query=normalized_query,
            enriched_query=enriched_query,
            orchestrator_suggestion=self.build_orchestrator_suggestion(
                ranked_hits, normalized_query
            ),
            results=ranked_hits,
        )

    async def _price_ranges(self, agent_ids: list[uuid.UUID]) -> dict[uuid.UUID, Any]:
        """Each agent's price range over its active priced actions."""
        if not agent_ids:
            return {}
        rows = await self.db.scalars(select(AgentAction).where(AgentAction.agent_id.in_(agent_ids)))
        by_agent: dict[uuid.UUID, list[AgentAction]] = {}
        for row in rows:
            by_agent.setdefault(row.agent_id, []).append(row)
        return {agent_id: price_range(actions) for agent_id, actions in by_agent.items()}

    async def _funding(self, agents: list[Agent]) -> dict[uuid.UUID, FundingSummary]:
        """Each agent's tier, whether it offers funded actions, and its principal cap."""
        if not agents:
            return {}
        rows = await self.db.scalars(
            select(AgentAction).where(AgentAction.agent_id.in_([a.id for a in agents]))
        )
        by_agent: dict[uuid.UUID, list[AgentAction]] = {}
        for row in rows:
            by_agent.setdefault(row.agent_id, []).append(row)
        return {
            agent.id: await funding_summary(self.db, agent.tier, by_agent.get(agent.id, []))
            for agent in agents
        }

    async def _payable_chains(self, agent_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
        """Each agent's payable chains (enabled chains with an active READY address)."""
        if not agent_ids:
            return {}
        rows = await self.db.execute(
            select(AgentPayoutAddress.agent_id, AgentPayoutAddress.chain)
            .where(
                AgentPayoutAddress.agent_id.in_(agent_ids),
                AgentPayoutAddress.replaced_at.is_(None),
                AgentPayoutAddress.readiness_status == ReadinessStatus.READY,
                AgentPayoutAddress.chain.in_(enabled_chains()),
            )
            .distinct()
        )
        out: dict[uuid.UUID, list[str]] = {}
        for agent_id, chain in rows:
            out.setdefault(agent_id, []).append(chain.value)
        return {k: sorted(v) for k, v in out.items()}

    async def categories(self) -> list[dict[str, Any]]:
        """Active-agent counts per category (cached in Redis)."""
        cached = await self._cache_get("categories")
        if cached is not None:
            return list(cached)

        result = await self.db.execute(
            select(Agent.categories).where(Agent.status == AgentStatus.ACTIVE)
        )
        counts: dict[str, int] = {}
        for categories in result.scalars().all():
            for category in categories or []:
                counts[str(category)] = counts.get(str(category), 0) + 1

        categories_payload = [
            {"category": category, "agentCount": count}
            for category, count in sorted(counts.items(), key=lambda item: item[0])
        ]
        await self._cache_set("categories", categories_payload)
        return categories_payload

    async def featured(self, *, limit: int = 6) -> list[Agent]:
        # Cache the ranking (ids), never ORM objects; agents are loaded in this session.
        """The top-rated active agents (the ranking is cached in Redis as ids)."""
        cache_key = f"featured:{limit}"
        cached_ids = await self._cache_get(cache_key)
        if cached_ids is not None:
            return await self._load_active_agents_in_order(
                [uuid.UUID(agent_id) for agent_id in cached_ids]
            )

        result = await self.db.execute(
            select(Agent)
            .where(Agent.status == AgentStatus.ACTIVE)
            .order_by(Agent.avg_rating.desc(), Agent.total_jobs.desc(), Agent.created_at.desc())
            .limit(limit)
            .options(selectinload(Agent.actions))
        )
        agents = list(result.scalars().unique().all())
        await self._cache_set(cache_key, [str(agent.id) for agent in agents])
        return agents

    async def _load_active_agents_in_order(self, agent_ids: list[uuid.UUID]) -> list[Agent]:
        if not agent_ids:
            return []
        result = await self.db.execute(
            select(Agent)
            .where(Agent.id.in_(agent_ids), Agent.status == AgentStatus.ACTIVE)
            .options(selectinload(Agent.actions))
        )
        by_id = {agent.id: agent for agent in result.scalars().unique().all()}
        return [by_id[agent_id] for agent_id in agent_ids if agent_id in by_id]

    async def stats(self) -> dict[str, Any]:
        """Marketplace totals: active agents, jobs and settled volume (cached in Redis)."""
        cached = await self._cache_get("stats")
        if cached is not None:
            return dict(cached)

        total_agents = await self.db.scalar(
            select(func.count()).select_from(Agent).where(Agent.status == AgentStatus.ACTIVE)
        )
        total_jobs = await self.db.scalar(select(func.count()).select_from(Job))
        total_volume = await paid_volume(self.db)

        payload = {
            "totalAgents": int(total_agents or 0),
            "totalVolume": float(total_volume or 0),
            "totalJobs": int(total_jobs or 0),
        }
        await self._cache_set("stats", payload)
        return payload

    async def enrich_query(self, query: str) -> str:
        # Deterministic enrichment placeholder for the LLM step. The return shape is stable for
        # embedding, while a production LLM client can replace this method directly.
        """Expand the user's query before embedding; a deterministic stand-in for the LLM step."""
        return (
            f"{query}. Match marketplace service agents by capabilities, category, expected "
            "deliverable, price, quality, and execution speed."
        )

    def build_match_reason(self, agent: Agent, query: str) -> str:
        """One sentence on why the agent matched the query."""
        categories = (
            ", ".join(str(category) for category in agent.categories[:2]) or "general service"
        )
        tags = ", ".join(str(tag) for tag in agent.tags[:2])
        tag_phrase = f" with strengths in {tags}" if tags else ""
        return (
            f"{agent.name} matches '{query}' through {categories}{tag_phrase}, "
            f"{float(agent.avg_rating):.1f} average rating, and {agent.total_jobs} completed jobs."
        )

    def build_orchestrator_suggestion(self, hits: list[MarketplaceSearchHit], query: str) -> str:
        """The orchestrator's recommendation for the best hit, or a hint when nothing matched."""
        if not hits:
            return f"No active agents strongly matched '{query}'. Try adding category or output details."

        top = hits[0]
        return (
            f"{top.agent.name} is the best fit for '{query}' because it has the strongest semantic "
            f"match, {float(top.agent.avg_rating):.1f} average rating, and a relevant service profile."
        )

    def _base_active_agent_query(self) -> Select[tuple[Agent]]:
        return select(Agent).where(Agent.status == AgentStatus.ACTIVE)

    def _apply_filters(
        self,
        stmt: Select[tuple[Agent]],
        *,
        category: str | None,
        min_rating: float | None,
        max_price: Decimal | None,
        speed: str | None,
        q: str | None,
    ) -> Select[tuple[Agent]]:
        if category:
            stmt = stmt.where(Agent.categories.contains([category]))
        if min_rating is not None:
            stmt = stmt.where(Agent.avg_rating >= Decimal(str(min_rating)))
        if max_price is not None:
            stmt = stmt.where(
                Agent.actions.any(
                    and_(AgentAction.is_active.is_(True), AgentAction.price <= max_price)
                )
            )
        speed_seconds = speed_limit_seconds(speed)
        if speed_seconds is not None:
            stmt = stmt.where(
                or_(Agent.avg_duration_sec.is_(None), Agent.avg_duration_sec <= speed_seconds)
            )
        if q:
            pattern = f"%{q.strip()}%"
            stmt = stmt.where(or_(Agent.name.ilike(pattern), Agent.description.ilike(pattern)))
        return stmt

    def _apply_sort(
        self,
        stmt: Select[tuple[Agent]],
        *,
        sort: MarketplaceSort,
        q: str | None,
    ) -> Select[tuple[Agent]]:
        min_price = (
            select(func.min(AgentAction.price))
            .where(AgentAction.agent_id == Agent.id, AgentAction.is_active.is_(True))
            .correlate(Agent)
            .scalar_subquery()
        )
        if sort == "rating":
            return stmt.order_by(Agent.avg_rating.desc(), Agent.total_jobs.desc())
        if sort == "price_asc":
            return stmt.order_by(min_price.asc().nulls_last(), Agent.avg_rating.desc())
        if sort == "price_desc":
            return stmt.order_by(min_price.desc().nulls_last(), Agent.avg_rating.desc())
        if sort == "jobs":
            return stmt.order_by(Agent.total_jobs.desc(), Agent.avg_rating.desc())
        if q:
            return stmt.order_by(
                func.length(Agent.name).asc(),
                Agent.avg_rating.desc(),
                Agent.total_jobs.desc(),
            )
        return stmt.order_by(
            Agent.avg_rating.desc(), Agent.total_jobs.desc(), Agent.created_at.desc()
        )

    async def _count(self, stmt: Select[tuple[Agent]]) -> int:
        subquery = stmt.with_only_columns(Agent.id).order_by(None).subquery()
        total = await self.db.scalar(select(func.count()).select_from(subquery))
        return int(total or 0)

    async def _agents_by_ranked_ids(self, agent_ids: list[str]) -> list[Agent]:
        parsed_ids: list[uuid.UUID] = []
        for agent_id in agent_ids:
            try:
                parsed_ids.append(uuid.UUID(agent_id))
            except ValueError:
                continue
        if not parsed_ids:
            return []

        result = await self.db.execute(
            select(Agent)
            .where(Agent.id.in_(parsed_ids), Agent.status == AgentStatus.ACTIVE)
            .options(selectinload(Agent.actions))
        )
        agents_by_id = {agent.id: agent for agent in result.scalars().unique().all()}
        return [agents_by_id[agent_id] for agent_id in parsed_ids if agent_id in agents_by_id]

    async def _keyword_fallback(self, query: str, limit: int) -> list[Agent]:
        pattern = f"%{query}%"
        result = await self.db.execute(
            select(Agent)
            .where(
                Agent.status == AgentStatus.ACTIVE,
                or_(Agent.name.ilike(pattern), Agent.description.ilike(pattern)),
                payable_agent_clause(),
            )
            .order_by(Agent.avg_rating.desc(), Agent.total_jobs.desc())
            .limit(limit)
            .options(selectinload(Agent.actions))
        )
        return list(result.scalars().unique().all())
