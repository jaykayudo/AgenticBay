from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_optional_user
from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.models.agents import Agent
from app.models.reviews import Review
from app.models.users import User
from app.payments.tiers import funding_summary
from app.services.agent_stats import public_stats
from app.services.demo_seed import is_demo_listing
from app.services.search_service import (
    MarketplaceFilters,
    MarketplaceSearchError,
    MarketplaceSort,
    SearchService,
    is_funded,
    parse_categories,
)

router = APIRouter(route_class=CommittingRoute, prefix="/marketplace", tags=["marketplace"])


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class PaginationMeta(APIModel):
    total: int
    page: int
    page_size: int = Field(alias="pageSize")
    has_next: bool = Field(alias="hasNext")


class MarketplaceActionRead(APIModel):
    id: UUID
    name: str
    description: str
    input_schema: dict[str, Any] = Field(alias="inputSchema")
    output_schema: dict[str, Any] = Field(alias="outputSchema")
    price_usdc: Decimal | None = Field(alias="priceUsdc")
    is_active: bool = Field(alias="isActive")
    # {"required", "max_principal", "purpose"} for a funded action, else None
    funding: dict[str, Any] | None = None
    # {"model": "FIXED"|"QUOTED", "amount"?, "token"}
    pricing: dict[str, Any] | None = None
    # [{"chain", "token"}] this action can be paid with
    accepted_payment: list[dict[str, Any]] = Field(default_factory=list, alias="acceptedPayment")
    max_duration_minutes: int | None = Field(default=None, alias="maxDurationMinutes")


class PriceRange(APIModel):
    """Over the agent's active FIXED prices; `quoted` when an action is priced per job."""

    min: str | None
    max: str | None
    token: str
    quoted: bool


class MarketplaceAgentCard(APIModel):
    id: UUID
    name: str
    slug: str
    description: str
    profile_image_url: str | None = Field(alias="profileImageUrl")
    categories: list[Any]
    tags: list[Any]
    status: str
    avg_rating: Decimal = Field(alias="avgRating")
    total_jobs: int = Field(alias="totalJobs")
    success_rate: Decimal = Field(alias="successRate")
    starting_price_usdc: Decimal | None = Field(alias="startingPriceUsdc")
    avg_duration_sec: Decimal | None = Field(alias="avgDurationSec")
    # Funded services (D-47): the tier, and whether an action takes the user's money
    tier: str = "LEVEL_1"
    funded: bool = False
    # Chains the agent can be paid on now, and its price range (FE-02)
    payable_chains: list[str] = Field(default_factory=list, alias="payableChains")
    price_range: PriceRange | None = Field(default=None, alias="priceRange")
    # A demo seed listing (D-34): its numbers are made up; the page labels it
    demo: bool = False


class MarketplaceAgentListResponse(APIModel):
    items: list[MarketplaceAgentCard]
    meta: PaginationMeta


class MarketplaceReviewRead(APIModel):
    id: UUID
    rating: int
    body: str | None
    verified_purchase: bool = Field(alias="verifiedPurchase")
    helpful_votes: int = Field(alias="helpfulVotes")
    created_at: datetime = Field(alias="createdAt")
    # The author's display or first name; never the username (D-117)
    reviewer_name: str | None = Field(default=None, alias="reviewerName")


class MarketplaceReviewList(APIModel):
    items: list[MarketplaceReviewRead]
    meta: PaginationMeta


class PublicAgentStats(APIModel):
    """The agent's record from live jobs and reviews (GAP-AGT-07); no earnings (D-91)."""

    completed_jobs: int = Field(alias="completedJobs")
    acceptance_rate: float | None = Field(default=None, alias="acceptanceRate")
    dispute_rate: float | None = Field(default=None, alias="disputeRate")
    reviews: int = 0


class MarketplaceAgentDetail(MarketplaceAgentCard):
    # No base URL: the agent's endpoint is only for the orchestrator (and its owner)
    # The most principal one job may take, in USDC (None below LEVEL_2)
    principal_cap: str | None = Field(default=None, alias="principalCap")
    actions: list[MarketplaceActionRead]
    # The first page of reviews (more at /agents/{id}/reviews)
    reviews: list[MarketplaceReviewRead]
    review_count: int = Field(default=0, alias="reviewCount")
    # True when the signed-in caller owns this agent ("Manage in owner dashboard")
    viewer_is_owner: bool = Field(default=False, alias="viewerIsOwner")
    stats: PublicAgentStats | None = None


class MarketplaceSearchHit(APIModel):
    agent: MarketplaceAgentCard
    relevance_score: float = Field(alias="relevanceScore")
    match_reason: str = Field(alias="matchReason")
    payable_chains: list[str] = Field(default_factory=list, alias="payableChains")
    price_range: PriceRange | None = Field(default=None, alias="priceRange")
    principal_cap: str | None = Field(default=None, alias="principalCap")


class MarketplaceSearchResponse(APIModel):
    query: str
    enriched_query: str = Field(alias="enrichedQuery")
    orchestrator_suggestion: str = Field(alias="orchestratorSuggestion")
    results: list[MarketplaceSearchHit]


class MarketplaceCategoryRead(APIModel):
    category: str
    agent_count: int = Field(alias="agentCount")


class MarketplaceStatsResponse(APIModel):
    total_agents: int = Field(alias="totalAgents")
    total_volume: float = Field(alias="totalVolume")
    total_jobs: int = Field(alias="totalJobs")
    # Demo listings are included in these numbers
    demo: bool = False


def starting_price(agent: Agent) -> Decimal | None:
    prices = [
        action.price for action in agent.actions if action.is_active and action.price is not None
    ]
    return min(prices) if prices else None


def serialize_action(action: Any) -> MarketplaceActionRead:
    return MarketplaceActionRead(
        id=action.id,
        name=action.name,
        description=action.description,
        inputSchema=action.input_schema,
        outputSchema=action.output_schema,
        priceUsdc=action.price,
        isActive=action.is_active,
        funding=action.funding,
        pricing=action.pricing,
        acceptedPayment=action.accepted_payment or [],
        maxDurationMinutes=action.max_duration_minutes,
    )


def serialize_agent_card(
    agent: Agent,
    *,
    payable_chains: list[str] | None = None,
    price_range: dict[str, Any] | None = None,
) -> MarketplaceAgentCard:
    return MarketplaceAgentCard(
        id=agent.id,
        name=agent.name,
        slug=agent.slug,
        description=agent.description,
        profileImageUrl=agent.profile_image_url,
        categories=agent.categories,
        tags=agent.tags,
        status=agent.status.value,
        avgRating=agent.avg_rating,
        totalJobs=agent.total_jobs,
        successRate=agent.success_rate,
        startingPriceUsdc=starting_price(agent),
        avgDurationSec=agent.avg_duration_sec,
        tier=agent.tier.value,
        funded=is_funded(agent),
        payableChains=payable_chains or [],
        priceRange=PriceRange.model_validate(price_range) if price_range else None,
        demo=is_demo_listing(agent.base_url),
    )


def serialize_review(review: Review, reviewer_name: str | None = None) -> MarketplaceReviewRead:
    return MarketplaceReviewRead(
        id=review.id,
        rating=review.rating,
        body=review.body,
        verifiedPurchase=review.verified_purchase,
        helpfulVotes=review.helpful_votes,
        createdAt=review.created_at,
        reviewerName=reviewer_name,
    )


def marketplace_filters(
    categories: list[str] | None = Query(
        default=None, description="Any of these (repeat the parameter or separate with commas)"
    ),
    min_price: Decimal | None = Query(default=None, ge=0, description="USDC, FIXED prices only"),
    max_price: Decimal | None = Query(default=None, ge=0, description="USDC, FIXED prices only"),
    min_rating: Decimal | None = Query(default=None, ge=0, le=5),
    chain: str | None = Query(default=None, description="Only agents payable on this chain"),
    funded: bool = Query(default=False, description="Only agents with funded actions"),
) -> MarketplaceFilters:
    """The shared filters of the agent list and search (FE-02)."""
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(422, "min_price can't be above max_price.")
    return MarketplaceFilters(
        categories=parse_categories(categories),
        min_price=min_price,
        max_price=max_price,
        min_rating=min_rating,
        chain=chain.strip().upper() if chain else None,
        funded=funded,
    )


@router.get("/agents", response_model=MarketplaceAgentListResponse)
async def list_marketplace_agents(
    filters: MarketplaceFilters = Depends(marketplace_filters),
    sort: MarketplaceSort = Query(default="relevance"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    q: str | None = Query(default=None),
    db: AsyncSession = Depends(get_session),
) -> MarketplaceAgentListResponse:
    result = await SearchService(db).list_agents(
        filters=filters, sort=sort, page=page, page_size=page_size, q=q
    )
    return MarketplaceAgentListResponse(
        items=[
            serialize_agent_card(
                agent,
                payable_chains=result.payable_chains.get(agent.id),
                price_range=result.price_ranges.get(agent.id),
            )
            for agent in result.agents
        ],
        meta=PaginationMeta(
            total=result.meta.total,
            page=result.meta.page,
            pageSize=result.meta.page_size,
            hasNext=result.meta.has_next,
        ),
    )


@router.get("/agents/{agent_id}", response_model=MarketplaceAgentDetail)
async def get_marketplace_agent_detail(
    agent_id: UUID,
    viewer: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_session),
) -> MarketplaceAgentDetail:
    service = SearchService(db)
    agent = await service.get_agent_detail(agent_id)
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found.")
    reviews, review_meta = await service.get_reviews(agent.id, page=1, page_size=5)
    chains = await service.payable_chains([agent.id])
    ranges = await service.price_ranges([agent.id])
    card = serialize_agent_card(
        agent, payable_chains=chains.get(agent.id), price_range=ranges.get(agent.id)
    )
    funding = await funding_summary(db, agent.tier, agent.actions)
    return MarketplaceAgentDetail(
        **card.model_dump(by_alias=True),
        principalCap=funding["principal_cap"],
        actions=[serialize_action(action) for action in agent.actions if action.is_active],
        reviews=[serialize_review(review, name) for review, name in reviews],
        reviewCount=review_meta.total,
        viewerIsOwner=viewer is not None and viewer.id == agent.owner_id,
        stats=PublicAgentStats.model_validate(await public_stats(db, agent)),
    )


@router.get("/agents/{agent_id}/reviews", response_model=MarketplaceReviewList)
async def list_marketplace_agent_reviews(
    agent_id: UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=50),
    db: AsyncSession = Depends(get_session),
) -> MarketplaceReviewList:
    """An active agent's published reviews, newest first."""
    service = SearchService(db)
    if await service.get_agent_detail(agent_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found.")
    reviews, meta = await service.get_reviews(agent_id, page=page, page_size=page_size)
    return MarketplaceReviewList(
        items=[serialize_review(review, name) for review, name in reviews],
        meta=PaginationMeta(
            total=meta.total, page=meta.page, pageSize=meta.page_size, hasNext=meta.has_next
        ),
    )


@router.get("/search", response_model=MarketplaceSearchResponse)
async def search_marketplace(
    q: str = Query(min_length=1),
    limit: int = Query(default=10, ge=1, le=50),
    filters: MarketplaceFilters = Depends(marketplace_filters),
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> MarketplaceSearchResponse:
    """Ranked semantic search (LLM query enrichment and match reasons): signed-in users
    only, since every call costs model tokens. Signed-out visitors filter
    `/marketplace/agents?q=` instead."""
    del user
    try:
        result = await SearchService(db).search(query=q, limit=limit, filters=filters)
    except MarketplaceSearchError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return MarketplaceSearchResponse(
        query=result.query,
        enrichedQuery=result.enriched_query,
        orchestratorSuggestion=result.orchestrator_suggestion,
        results=[
            MarketplaceSearchHit(
                agent=serialize_agent_card(
                    hit.agent,
                    payable_chains=list(hit.payable_chains),
                    price_range=hit.price_range,
                ),
                relevanceScore=hit.relevance_score,
                matchReason=hit.match_reason,
                payableChains=list(hit.payable_chains),
                priceRange=PriceRange.model_validate(hit.price_range) if hit.price_range else None,
                principalCap=hit.funding["principal_cap"] if hit.funding else None,
            )
            for hit in result.results
        ],
    )


@router.get("/categories", response_model=list[MarketplaceCategoryRead])
async def list_marketplace_categories(
    db: AsyncSession = Depends(get_session),
) -> list[MarketplaceCategoryRead]:
    categories = await SearchService(db).categories()
    return [MarketplaceCategoryRead.model_validate(category) for category in categories]


@router.get("/featured", response_model=list[MarketplaceAgentCard])
async def get_featured_agents(
    limit: int = Query(default=6, ge=1, le=24),
    db: AsyncSession = Depends(get_session),
) -> list[MarketplaceAgentCard]:
    agents = await SearchService(db).featured(limit=limit)
    return [serialize_agent_card(agent) for agent in agents]


@router.get("/stats", response_model=MarketplaceStatsResponse)
async def get_marketplace_stats(
    db: AsyncSession = Depends(get_session),
) -> MarketplaceStatsResponse:
    stats = await SearchService(db).stats()
    return MarketplaceStatsResponse.model_validate(stats)
