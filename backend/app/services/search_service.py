from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from redis.exceptions import RedisError
from sqlalchemy import ColumnElement, Select, and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agents.orchestrator.vector_search import VectorSearch
from app.core.aggregate_cache import cached_aggregate
from app.core.config import settings
from app.core.platform_settings import MARKETPLACE_CATEGORIES, platform_settings
from app.core.redis import RedisCache
from app.models.agents import Agent, AgentAction, AgentStatus, AgentTier
from app.models.jobs import Job
from app.models.payments import AgentPayoutAddress
from app.models.reviews import Review, ReviewStatus
from app.models.users import User
from app.payments.core.enums import Chain, ReadinessStatus
from app.payments.invoices import paid_volume
from app.payments.network_fees import chains_with_network_fee
from app.payments.tiers import FUNDED_FROM, FundingSummary, allows_funding, funding_summary
from app.services.capabilities import price_range
from app.services.demo_seed import DEMO_HOST_SUFFIX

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
    payable_chains: dict[uuid.UUID, list[str]] = field(default_factory=dict)
    price_ranges: dict[uuid.UUID, Any] = field(default_factory=dict)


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


@dataclass(frozen=True)
class MarketplaceFilters:
    """Listing and search filters (FE-02, D-92). Empty means no filter.

    - `categories`: any of them.
    - `min_price` / `max_price`: an active FIXED-price action within the range; quoted
      agents match only while no price filter is set.
    - `chain`: payable on that chain (an active READY payout address).
    - `funded`: LEVEL_2+ with an active action that takes principal.
    """

    categories: tuple[str, ...] = ()
    min_price: Decimal | None = None
    max_price: Decimal | None = None
    min_rating: Decimal | None = None
    chain: str | None = None
    funded: bool = False

    @property
    def priced(self) -> bool:
        """Whether a price bound is set (quoted-only agents then drop out)."""
        return self.min_price is not None or self.max_price is not None

    def matches(self, agent: Agent, payable_chains: list[str]) -> bool:
        """The same filters in Python, for semantic search hits."""
        if self.categories and not set(self.categories) & {str(c) for c in agent.categories}:
            return False
        if self.min_rating is not None and agent.avg_rating < self.min_rating:
            return False
        if self.priced and not any(
            a.is_active
            and a.price is not None
            and (self.min_price is None or a.price >= self.min_price)
            and (self.max_price is None or a.price <= self.max_price)
            for a in agent.actions
        ):
            return False
        if self.chain and self.chain.upper() not in payable_chains:
            return False
        return not self.funded or is_funded(agent)


def is_funded(agent: Agent) -> bool:
    """LEVEL_2+ with an active action that takes the user's money (D-47)."""
    return allows_funding(agent.tier) and any(a.is_active and a.funding for a in agent.actions)


def parse_categories(values: list[str] | None) -> tuple[str, ...]:
    """`?categories=a&categories=b` or `?categories=a,b` → ("a", "b")."""
    out: list[str] = []
    for value in values or []:
        out.extend(part.strip() for part in value.split(",") if part.strip())
    return tuple(dict.fromkeys(out))


def listed_clause() -> ColumnElement[bool]:
    """Agents the marketplace shows: ACTIVE, and the demo seed's listings only while
    USE_DEMO_DATA is on (D-34)."""
    clause: ColumnElement[bool] = Agent.status == AgentStatus.ACTIVE
    if not settings.USE_DEMO_DATA:
        clause = and_(clause, ~Agent.base_url.like(f"%{DEMO_HOST_SUFFIX}%"))
    return clause


def payable_agent_clause(
    available: Sequence[Chain], chain: str | None = None
) -> ColumnElement[bool]:
    """Agents with an active READY payout address on one of the `available` chains
    (enabled, with a network fee: `chains_with_network_fee`), or on `chain` only when given (D-45)."""
    chains = list(available)
    if chain is not None:
        wanted = chain.strip().upper()
        chains = [c for c in chains if c.value == wanted]
    return exists().where(
        AgentPayoutAddress.agent_id == Agent.id,
        AgentPayoutAddress.replaced_at.is_(None),
        AgentPayoutAddress.readiness_status == ReadinessStatus.READY,
        AgentPayoutAddress.chain.in_(chains),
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
        filters: MarketplaceFilters,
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
            stmt, filters=filters, q=q, fee_chains=await chains_with_network_fee(self.db)
        )

        total = await self._count(stmt)
        stmt = self._apply_sort(stmt, sort=sort, q=q)
        result = await self.db.execute(
            stmt.offset((page - 1) * page_size)
            .limit(page_size)
            .options(selectinload(Agent.actions))
        )
        agents = list(result.scalars().unique().all())
        ids = [agent.id for agent in agents]

        return MarketplaceListResult(
            agents=agents,
            meta=PaginationMeta(
                total=total,
                page=page,
                page_size=page_size,
                has_next=page * page_size < total,
            ),
            payable_chains=await self.payable_chains(ids),
            price_ranges=await self.price_ranges(ids),
        )

    async def get_agent_detail(self, agent_id: uuid.UUID) -> Agent | None:
        """Load one active agent with its actions, or None if it isn't active."""
        result = await self.db.execute(
            select(Agent)
            .where(Agent.id == agent_id, listed_clause())
            .options(selectinload(Agent.actions))
        )
        return result.scalar_one_or_none()

    async def get_reviews(
        self, agent_id: uuid.UUID, *, page: int = 1, page_size: int = 10
    ) -> tuple[list[tuple[Review, str | None]], PaginationMeta]:
        """The agent's published reviews, newest first, each with its author's public
        name (display name or first name; never the username, D-117)."""
        where = (Review.agent_id == agent_id, Review.status == ReviewStatus.PUBLISHED)
        total = int(await self.db.scalar(select(func.count(Review.id)).where(*where)) or 0)
        rows = await self.db.execute(
            select(Review, func.coalesce(User.display_name, User.first_name))
            .outerjoin(User, User.id == Review.reviewer_id)
            .where(*where)
            .order_by(Review.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        meta = PaginationMeta(
            total=total, page=page, page_size=page_size, has_next=page * page_size < total
        )
        return [(review, name) for review, name in rows.tuples()], meta

    async def search(
        self, *, query: str, limit: int = 10, filters: MarketplaceFilters | None = None
    ) -> MarketplaceSearchResult:
        """Semantic search: enrich the query, search the vector index, then rank and explain the
        hits. Only payable agents are returned, narrowed by `filters` (FE-02); `chain`
        keeps agents payable on that chain (D-03: no swaps).
        """
        filters = filters or MarketplaceFilters()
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

        chains = await self.payable_chains([agent.id for agent in agents[:limit]])
        ranges = await self.price_ranges([agent.id for agent in agents[:limit]])
        funding = await self._funding(agents[:limit])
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
            if chains.get(agent.id) and filters.matches(agent, chains[agent.id])
        ]

        return MarketplaceSearchResult(
            query=normalized_query,
            enriched_query=enriched_query,
            orchestrator_suggestion=self.build_orchestrator_suggestion(
                ranked_hits, normalized_query
            ),
            results=ranked_hits,
        )

    async def price_ranges(self, agent_ids: list[uuid.UUID]) -> dict[uuid.UUID, Any]:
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

    async def payable_chains(self, agent_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
        """Each agent's payable chains: enabled, with a network fee set, and an active
        READY address (what buyers can pay on)."""
        if not agent_ids:
            return {}
        with_fee = await chains_with_network_fee(self.db)
        rows = await self.db.execute(
            select(AgentPayoutAddress.agent_id, AgentPayoutAddress.chain)
            .where(
                AgentPayoutAddress.agent_id.in_(agent_ids),
                AgentPayoutAddress.replaced_at.is_(None),
                AgentPayoutAddress.readiness_status == ReadinessStatus.READY,
                AgentPayoutAddress.chain.in_(with_fee),
            )
            .distinct()
        )
        out: dict[uuid.UUID, list[str]] = {}
        for agent_id, chain in rows:
            out.setdefault(agent_id, []).append(chain.value)
        return {k: sorted(v) for k, v in out.items()}

    async def categories(self) -> list[dict[str, Any]]:
        """The configured categories (`marketplace.categories`, in its order) with how
        many listed agents have each; the counts are cached in Redis."""
        counts = await self._cache_get("category_counts")
        if counts is None:
            result = await self.db.execute(select(Agent.categories).where(listed_clause()))
            counts = {}
            for categories in result.scalars().all():
                for category in categories or []:
                    counts[str(category)] = counts.get(str(category), 0) + 1
            await self._cache_set("category_counts", counts)
        configured = await platform_settings.get(self.db, MARKETPLACE_CATEGORIES)
        return [{"category": name, "agentCount": int(counts.get(name, 0))} for name in configured]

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
            .where(listed_clause())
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
            .where(Agent.id.in_(agent_ids), listed_clause())
            .options(selectinload(Agent.actions))
        )
        by_id = {agent.id: agent for agent in result.scalars().unique().all()}
        return [by_id[agent_id] for agent_id in agent_ids if agent_id in by_id]

    async def stats(self) -> dict[str, Any]:
        """Marketplace totals: listed agents, jobs and settled volume (aggregate cache);
        `demo` says whether demo listings are included."""

        async def compute() -> dict[str, Any]:
            total_agents = await self.db.scalar(
                select(func.count()).select_from(Agent).where(listed_clause())
            )
            total_jobs = await self.db.scalar(select(func.count()).select_from(Job))
            total_volume = await paid_volume(self.db)
            return {
                "totalAgents": int(total_agents or 0),
                "totalVolume": float(total_volume or 0),
                "totalJobs": int(total_jobs or 0),
                "demo": settings.USE_DEMO_DATA,
            }

        return await cached_aggregate(
            "marketplace_stats", {"demo": settings.USE_DEMO_DATA}, compute
        )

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
        return select(Agent).where(listed_clause())

    def _apply_filters(
        self,
        stmt: Select[tuple[Agent]],
        *,
        filters: MarketplaceFilters,
        q: str | None,
        fee_chains: Sequence[Chain] = (),
    ) -> Select[tuple[Agent]]:
        if filters.categories:
            stmt = stmt.where(or_(*(Agent.categories.contains([c]) for c in filters.categories)))
        if filters.min_rating is not None:
            stmt = stmt.where(Agent.avg_rating >= filters.min_rating)
        if filters.priced:
            in_range: list[ColumnElement[bool]] = [
                AgentAction.is_active.is_(True),
                AgentAction.price.is_not(None),
            ]
            if filters.min_price is not None:
                in_range.append(AgentAction.price >= filters.min_price)
            if filters.max_price is not None:
                in_range.append(AgentAction.price <= filters.max_price)
            stmt = stmt.where(Agent.actions.any(and_(*in_range)))
        if filters.chain:
            stmt = stmt.where(payable_agent_clause(fee_chains, filters.chain))
        if filters.funded:
            stmt = stmt.where(
                Agent.tier.in_([t for t in AgentTier if t.level >= FUNDED_FROM]),
                # A JSON null is stored for "no funding", so test for an object
                Agent.actions.any(
                    and_(
                        AgentAction.is_active.is_(True),
                        func.jsonb_typeof(AgentAction.funding) == "object",
                    )
                ),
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
            .where(Agent.id.in_(parsed_ids), listed_clause())
            .options(selectinload(Agent.actions))
        )
        agents_by_id = {agent.id: agent for agent in result.scalars().unique().all()}
        return [agents_by_id[agent_id] for agent_id in parsed_ids if agent_id in agents_by_id]

    async def _keyword_fallback(self, query: str, limit: int) -> list[Agent]:
        pattern = f"%{query}%"
        result = await self.db.execute(
            select(Agent)
            .where(
                listed_clause(),
                or_(Agent.name.ilike(pattern), Agent.description.ilike(pattern)),
                payable_agent_clause(await chains_with_network_fee(self.db)),
            )
            .order_by(Agent.avg_rating.desc(), Agent.total_jobs.desc())
            .limit(limit)
            .options(selectinload(Agent.actions))
        )
        return list(result.scalars().unique().all())
