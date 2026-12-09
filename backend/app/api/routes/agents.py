from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, HttpUrl
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_access_token, get_optional_user
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.auth.jwt import AccessTokenPayload
from app.dashboard.analytics import AnalyticsRangeError, Granularity
from app.models.agents import Agent, AgentStatus, AgentTier, new_orchestrator_key
from app.models.invoices import Invoice
from app.models.transfers import PAYOUT_KINDS, Transfer
from app.models.users import User, UserStatus
from app.owner import tier_reviews
from app.owner.analytics import agent_analytics
from app.owner.scope import OwnerNotFoundError, owned_agent
from app.owner.tier_reviews import TierReviewError
from app.payments.payout import (
    PayoutAddressError,
    active_addresses,
    add_address,
    address_history,
    check_readiness,
    owned_address,
    payable_chains,
    remove_address,
    replace_address,
    serialize_payout_address,
)
from app.payments.transfer_engine import serialize_transfer
from app.schemas.agents import (
    AgentStatusUpdateRequest,
    AgentSubmitRequest,
    AgentUpdateRequest,
    AgentValidateRequest,
)
from app.schemas.dashboard import TransferRead
from app.schemas.owner import (
    AgentAnalyticsRead,
    CapabilitiesRefreshRead,
    PayoutAddressList,
    PayoutAddressRead,
    TierReviewRead,
)
from app.schemas.sessions import DisputeRead
from app.services.agent_index_service import AgentVectorIndexError
from app.services.agent_service import (
    AgentConflictError,
    AgentImageUploadError,
    AgentNotFoundError,
    AgentOwnershipError,
    AgentPayoutAddressError,
    AgentService,
    AgentServiceError,
    AgentStateError,
)
from app.services.agent_validator import AgentValidationError
from app.sessions.disputes import DisputeService, serialize_dispute
from app.sessions.errors import SessionError

logger = logging.getLogger(__name__)
router = APIRouter(route_class=CommittingRoute, prefix="/agents", tags=["agents"])


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class AgentActionRead(APIModel):
    id: UUID
    name: str
    description: str
    input_schema: dict[str, Any] = Field(alias="inputSchema")
    output_schema: dict[str, Any] = Field(alias="outputSchema")
    price_usdc: Decimal | None = Field(alias="priceUsdc")
    is_active: bool = Field(alias="isActive")
    funding: dict[str, Any] | None = None
    pricing: dict[str, Any] | None = None
    accepted_payment: list[dict[str, Any]] | None = Field(default=None, alias="acceptedPayment")
    max_duration_minutes: int | None = Field(default=None, alias="maxDurationMinutes")


class AgentRead(APIModel):
    id: UUID
    owner_id: UUID = Field(alias="ownerId")
    name: str
    slug: str
    description: str
    profile_image_url: str | None = Field(alias="profileImageUrl")
    base_url: str = Field(alias="baseUrl")
    source_code_url: str | None = Field(alias="sourceCodeUrl")
    status: AgentStatus
    tier: str = "LEVEL_1"
    categories: list[Any]
    tags: list[Any]
    # Returned only when a key is issued (create, rotate): it's shown once.
    orchestrator_api_key: str | None = Field(default=None, alias="orchestratorApiKey")
    embedding_id: str | None = Field(alias="embeddingId")
    capabilities_cache: dict[str, Any] | None = Field(alias="capabilitiesCache")
    pricing_summary: dict[str, Any] = Field(alias="pricingSummary")
    total_jobs: int = Field(alias="totalJobs")
    success_rate: Decimal = Field(alias="successRate")
    avg_rating: Decimal = Field(alias="avgRating")
    total_earned: Decimal = Field(alias="totalEarned")
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")
    # Health tracking
    last_health_check_at: datetime | None = Field(default=None, alias="lastHealthCheckAt")
    last_health_status: str | None = Field(default=None, alias="lastHealthStatus")
    consecutive_health_failures: int = Field(default=0, alias="consecutiveHealthFailures")
    agent_version: str | None = Field(default=None, alias="agentVersion")
    actions: list[AgentActionRead] = Field(default_factory=list)


class AgentPublicActionRead(APIModel):
    """An action as anyone may see it: what it does, takes and costs."""

    name: str
    description: str
    input_schema: dict[str, Any] = Field(alias="inputSchema")
    pricing: dict[str, Any] | None = None
    funding: dict[str, Any] | None = None
    accepted_payment: list[dict[str, Any]] | None = Field(default=None, alias="acceptedPayment")
    max_duration_minutes: int | None = Field(default=None, alias="maxDurationMinutes")


class AgentPublicRead(APIModel):
    """A live agent for anyone but its owner: no owner, endpoint, key, health or earnings."""

    id: UUID
    name: str
    slug: str
    description: str
    profile_image_url: str | None = Field(alias="profileImageUrl")
    status: AgentStatus
    tier: str
    categories: list[Any]
    tags: list[Any]
    pricing_summary: dict[str, Any] = Field(alias="pricingSummary")
    total_jobs: int = Field(alias="totalJobs")
    success_rate: Decimal = Field(alias="successRate")
    avg_rating: Decimal = Field(alias="avgRating")
    actions: list[AgentPublicActionRead] = Field(default_factory=list)


class AgentHealthRead(APIModel):
    status: str
    ready: bool
    agent_version: str | None = Field(alias="agentVersion")
    response_time_ms: float = Field(alias="responseTimeMs")


class AgentPrecheckResponse(APIModel):
    ok: bool
    base_url: str = Field(alias="baseUrl")
    health: AgentHealthRead


async def get_active_user(
    token: AccessTokenPayload = Depends(get_current_access_token),
    db: AsyncSession = Depends(get_session),
) -> User:
    try:
        user_id = UUID(token.sub)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token subject is invalid.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user = await db.get(User, user_id)
    if user is None or user.status != UserStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Current user could not be found or is not active.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def serialize_agent(agent: Agent, *, include_orchestrator_key: bool = False) -> AgentRead:
    return AgentRead(
        id=agent.id,
        ownerId=agent.owner_id,
        name=agent.name,
        slug=agent.slug,
        description=agent.description,
        profileImageUrl=agent.profile_image_url,
        baseUrl=agent.base_url,
        sourceCodeUrl=agent.source_code_url,
        status=agent.status,
        tier=agent.tier.value,
        categories=agent.categories,
        tags=agent.tags,
        orchestratorApiKey=agent.orchestrator_api_key if include_orchestrator_key else None,
        embeddingId=agent.embedding_id,
        capabilitiesCache=agent.capabilities_cache,
        pricingSummary=agent.pricing_summary,
        totalJobs=agent.total_jobs,
        successRate=agent.success_rate,
        avgRating=agent.avg_rating,
        totalEarned=agent.total_earned,
        createdAt=agent.created_at,
        updatedAt=agent.updated_at,
        lastHealthCheckAt=agent.last_health_check_at,
        lastHealthStatus=agent.last_health_status,
        consecutiveHealthFailures=agent.consecutive_health_failures,
        agentVersion=agent.agent_version,
        actions=[
            AgentActionRead(
                id=action.id,
                name=action.name,
                description=action.description,
                inputSchema=action.input_schema,
                outputSchema=action.output_schema,
                priceUsdc=action.price,
                isActive=action.is_active,
                funding=action.funding,
                pricing=action.pricing,
                acceptedPayment=action.accepted_payment,
                maxDurationMinutes=action.max_duration_minutes,
            )
            for action in agent.actions
        ],
    )


def serialize_public_agent(agent: Agent) -> AgentPublicRead:
    return AgentPublicRead(
        id=agent.id,
        name=agent.name,
        slug=agent.slug,
        description=agent.description,
        profileImageUrl=agent.profile_image_url,
        status=agent.status,
        tier=agent.tier.value,
        categories=agent.categories,
        tags=agent.tags,
        pricingSummary=agent.pricing_summary,
        totalJobs=agent.total_jobs,
        successRate=agent.success_rate,
        avgRating=agent.avg_rating,
        actions=[
            AgentPublicActionRead(
                name=action.name,
                description=action.description,
                inputSchema=action.input_schema,
                pricing=action.pricing,
                funding=action.funding,
                acceptedPayment=action.accepted_payment,
                maxDurationMinutes=action.max_duration_minutes,
            )
            for action in agent.actions
            if action.is_active
        ],
    )


def map_service_error(exc: Exception) -> HTTPException:
    if isinstance(exc, AgentNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, AgentOwnershipError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, (AgentConflictError, AgentStateError)):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, (AgentValidationError, AgentPayoutAddressError)):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    if isinstance(exc, (AgentVectorIndexError, AgentImageUploadError)):
        return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    if isinstance(exc, AgentServiceError):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Agent operation failed."
    )


@router.get("/mine", response_model=list[AgentRead])
async def list_my_agents(
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> list[AgentRead]:
    agents = await AgentService(db).list_owner_agents(current_user)
    return [serialize_agent(agent) for agent in agents]


@router.post("", response_model=AgentRead, status_code=status.HTTP_201_CREATED)
async def submit_agent(
    payload: AgentSubmitRequest,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> AgentRead:
    try:
        agent = await AgentService(db).submit_agent(current_user, payload)
        return serialize_agent(agent, include_orchestrator_key=True)
    except Exception as exc:
        raise map_service_error(exc) from exc


@router.post("/validate", response_model=AgentPrecheckResponse)
async def validate_agent(
    payload: AgentValidateRequest,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> AgentPrecheckResponse:
    """Key-less pre-submission check: GET /health only."""
    del current_user
    try:
        result = await AgentService(db).validate_base_url(str(payload.base_url))
        return AgentPrecheckResponse(
            ok=True,
            baseUrl=result.base_url,
            health=AgentHealthRead(
                status=result.health.status,
                ready=result.health.ready,
                agentVersion=result.health.agent_version,
                responseTimeMs=result.health.response_time_ms,
            ),
        )
    except Exception as exc:
        raise map_service_error(exc) from exc


@router.post("/{agent_id}/verify", response_model=AgentRead)
async def verify_agent(
    agent_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> AgentRead:
    """Full onboarding check with the listing's key. DRAFT → PENDING (admin review)."""
    try:
        agent = await AgentService(db).verify_agent(current_user, agent_id)
        return serialize_agent(agent)
    except Exception as exc:
        raise map_service_error(exc) from exc


@router.post("/{agent_id}/orchestrator-key/rotate", response_model=AgentRead)
async def rotate_orchestrator_key(
    agent_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> AgentRead:
    """Issue a new orchestrator key; the old one stops working at once.

    Set the new key in the agent (ORCHESTRATOR_API_KEY) right away: until then the
    orchestrator's calls to it fail.
    """
    try:
        service = AgentService(db)
        agent = await service.get_agent(agent_id)
        service._ensure_owner(agent, current_user)
        agent.orchestrator_api_key = new_orchestrator_key()
        await db.flush()
        rotated = await service._get_agent_with_actions(agent.id)
        assert rotated is not None
        return serialize_agent(rotated, include_orchestrator_key=True)
    except Exception as exc:
        raise map_service_error(exc) from exc


class DisputeResponseRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@router.post("/{agent_id}/disputes/{dispute_id}/response", response_model=DisputeRead)
async def respond_to_dispute(
    agent_id: UUID,
    dispute_id: UUID,
    payload: DisputeResponseRequest,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The owner's one reply to a dispute on their agent's job (D-53)."""
    try:
        service = AgentService(db)
        agent = await service.get_agent(agent_id)
        service._ensure_owner(agent, current_user)
    except Exception as exc:
        raise map_service_error(exc) from exc
    try:
        dispute = await DisputeService(db).agent_respond(
            dispute_id, agent_id=agent_id, text=payload.text
        )
    except SessionError as exc:
        raise HTTPException(
            status_code=exc.http_status, detail={"code": exc.code, "message": exc.message}
        ) from exc
    return serialize_dispute(dispute)


@router.get("/{agent_id}", response_model=AgentRead | AgentPublicRead)
async def get_agent_detail(
    agent_id: UUID,
    viewer: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_session),
) -> AgentRead | AgentPublicRead:
    """The owner gets the full listing in any status; anyone else (signed in or not)
    gets the public view of a live (ACTIVE) agent, and 404 for any other."""
    try:
        agent = await AgentService(db).get_agent(agent_id)
    except Exception as exc:
        raise map_service_error(exc) from exc
    if viewer is not None and agent.owner_id == viewer.id:
        return serialize_agent(agent)
    if agent.status != AgentStatus.ACTIVE or agent.deleted_at is not None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found.")
    return serialize_public_agent(agent)


@router.patch("/{agent_id}", response_model=AgentRead)
async def update_agent(
    agent_id: UUID,
    payload: AgentUpdateRequest,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> AgentRead:
    try:
        agent = await AgentService(db).update_agent(current_user, agent_id, payload)
        return serialize_agent(agent)
    except Exception as exc:
        raise map_service_error(exc) from exc


@router.delete("/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_agent(
    agent_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> Response:
    try:
        await AgentService(db).delete_agent(current_user, agent_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as exc:
        raise map_service_error(exc) from exc


@router.patch("/{agent_id}/status", response_model=AgentRead)
async def update_agent_status(
    agent_id: UUID,
    payload: AgentStatusUpdateRequest,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> AgentRead:
    try:
        agent = await AgentService(db).set_status(current_user, agent_id, payload.status)
        return serialize_agent(agent)
    except Exception as exc:
        raise map_service_error(exc) from exc


# ── Payout addresses (D-36, C-2) ──────────────────────────────────────────────


class PayoutAddressCreate(APIModel):
    chain: str
    token: str = "USDC"
    address: str = Field(min_length=1, max_length=128)
    generated_in_browser: bool = Field(default=False, alias="generatedInBrowser")


class PayoutAddressReplace(APIModel):
    address: str = Field(min_length=1, max_length=128)
    generated_in_browser: bool = Field(default=False, alias="generatedInBrowser")


async def _owned_agent(db: AsyncSession, agent_id: UUID, user: User) -> Agent:
    try:
        service = AgentService(db)
        agent = await service.get_agent(agent_id)
        service._ensure_owner(agent, user)
        return agent
    except Exception as exc:
        raise map_service_error(exc) from exc


def _payout_error(exc: PayoutAddressError) -> HTTPException:
    not_found = str(exc) == "Payout address not found."
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND
        if not_found
        else status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=str(exc),
    )


@router.get("/{agent_id}/payout-addresses", response_model=PayoutAddressList)
async def list_payout_addresses(
    agent_id: UUID,
    history: bool = False,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The agent's payout addresses (with `history=true`, replaced ones too) and payable chains."""
    await _owned_agent(db, agent_id, current_user)
    rows = await (address_history(db, agent_id) if history else active_addresses(db, agent_id))
    return {
        "addresses": [serialize_payout_address(row) for row in rows],
        "payableChains": [c.value for c in await payable_chains(db, agent_id)],
    }


@router.get("/{agent_id}/payouts", response_model=list[TransferRead])
async def list_payouts(
    agent_id: UUID,
    limit: int = 100,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """What the agent was paid (and what's held for its payout address), newest first."""
    await _owned_agent(db, agent_id, current_user)
    rows = await db.scalars(
        select(Transfer)
        .join(Invoice, Invoice.id == Transfer.invoice_id)
        .where(Invoice.agent_id == agent_id, Transfer.kind.in_(PAYOUT_KINDS))
        .order_by(Transfer.created_at.desc())
        .limit(min(max(limit, 1), 500))
    )
    return [serialize_transfer(t) for t in rows]


@router.post(
    "/{agent_id}/payout-addresses",
    status_code=status.HTTP_201_CREATED,
    response_model=PayoutAddressRead,
)
async def add_payout_address(
    agent_id: UUID,
    payload: PayoutAddressCreate,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """Set the address for a chain and token (replacing the current one), then check readiness."""
    await _owned_agent(db, agent_id, current_user)
    try:
        payout = await add_address(
            db,
            agent_id,
            chain=payload.chain,
            token=payload.token,
            address=payload.address,
            generated_in_browser=payload.generated_in_browser,
            user_id=current_user.id,
        )
    except PayoutAddressError as exc:
        raise _payout_error(exc) from exc
    logger.info("Payout address %s added to agent %s by %s", payout.id, agent_id, current_user.id)
    return serialize_payout_address(payout)


@router.put("/{agent_id}/payout-addresses/{payout_id}", response_model=PayoutAddressRead)
async def replace_payout_address(
    agent_id: UUID,
    payout_id: UUID,
    payload: PayoutAddressReplace,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """A new address for the same chain and token; the old one stays in the history."""
    await _owned_agent(db, agent_id, current_user)
    try:
        payout = await replace_address(
            db,
            agent_id,
            payout_id,
            address=payload.address,
            generated_in_browser=payload.generated_in_browser,
            user_id=current_user.id,
        )
    except PayoutAddressError as exc:
        raise _payout_error(exc) from exc
    logger.info("Payout address %s replaced by %s on agent %s", payout_id, payout.id, agent_id)
    return serialize_payout_address(payout)


@router.delete("/{agent_id}/payout-addresses/{payout_id}", status_code=204)
async def delete_payout_address(
    agent_id: UUID,
    payout_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> Response:
    """Remove the address (kept in the history). Without a READY one, search skips the agent."""
    await _owned_agent(db, agent_id, current_user)
    try:
        await remove_address(db, agent_id, payout_id)
    except PayoutAddressError as exc:
        raise _payout_error(exc) from exc
    logger.info(
        "Payout address %s removed from agent %s by %s", payout_id, agent_id, current_user.id
    )
    return Response(status_code=204)


@router.post("/{agent_id}/payout-addresses/recheck", response_model=list[PayoutAddressRead])
async def recheck_all_payout_addresses(
    agent_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, object]]:
    """Check every active address again (FE-24); one that turns READY releases the
    payouts held for it."""
    await _owner_scoped(db, agent_id, current_user)
    rows = await active_addresses(db, agent_id)
    for payout in rows:
        await check_readiness(db, payout)
    return [serialize_payout_address(row) for row in rows]


@router.post("/{agent_id}/payout-addresses/{payout_id}/recheck", response_model=PayoutAddressRead)
async def recheck_payout_address(
    agent_id: UUID,
    payout_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """Check readiness again (after activating the address: trustline, token account)."""
    await _owned_agent(db, agent_id, current_user)
    try:
        payout = await owned_address(db, agent_id, payout_id)
    except PayoutAddressError as exc:
        raise _payout_error(exc) from exc
    await check_readiness(db, payout)
    return serialize_payout_address(payout)


@router.get("/{agent_id}/analytics", response_model=AgentAnalyticsRead)
async def get_agent_analytics(
    agent_id: UUID,
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
    granularity: Granularity = Query(default="day"),
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The agent's earnings, jobs, per-action usage, ratings and recent reviews (FE-21).
    Its owner only: earnings aren't public (D-91); others get 404."""
    agent = await _owner_scoped(db, agent_id, current_user)
    last = end or datetime.now(UTC).date()
    first = start or last - timedelta(days=29)
    try:
        return await agent_analytics(db, agent, first=first, last=last, granularity=granularity)
    except AnalyticsRangeError as exc:
        raise HTTPException(
            status_code=422, detail={"code": "INVALID_RANGE", "message": str(exc)}
        ) from exc


async def _owner_scoped(db: AsyncSession, agent_id: UUID, user: User) -> Agent:
    """The caller's agent, or 404 (another owner's agent isn't confirmed to exist)."""
    try:
        return await owned_agent(db, agent_id, user.id)
    except OwnerNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=exc.message) from exc


@router.post("/{agent_id}/capabilities/refresh", response_model=CapabilitiesRefreshRead)
async def refresh_capabilities(
    agent_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Fetch GET /capabilities again and sync the actions (FE-22, D-63): what was added,
    changed and removed. The agent's status doesn't change; a document the checks
    refuse is a 422 with the reason, and nothing changes."""
    await _owner_scoped(db, agent_id, current_user)
    try:
        return await AgentService(db).refresh_capabilities(current_user, agent_id)
    except Exception as exc:
        await db.rollback()
        raise map_service_error(exc) from exc


class TierReviewRequest(APIModel):
    requested_tier: AgentTier = Field(alias="requestedTier")
    note: str = Field(default="", max_length=2000)
    links: list[HttpUrl] = Field(default_factory=list, max_length=5)


def _tier_review_error(exc: TierReviewError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


@router.post(
    "/{agent_id}/tier-review", response_model=TierReviewRead, status_code=status.HTTP_201_CREATED
)
async def request_tier_review(
    agent_id: UUID,
    payload: TierReviewRequest,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Ask the team to move the agent up a tier (D-64). One at a time; the agent must
    have passed onboarding."""
    agent = await _owner_scoped(db, agent_id, current_user)
    try:
        review = await tier_reviews.request_review(
            db,
            agent,
            requested_tier=payload.requested_tier,
            note=payload.note,
            links=[str(link) for link in payload.links],
        )
    except TierReviewError as exc:
        raise _tier_review_error(exc) from exc
    return tier_reviews.serialize_tier_review(review)


@router.get("/{agent_id}/tier-review", response_model=TierReviewRead | None)
async def get_tier_review(
    agent_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any] | None:
    """The agent's latest tier review, or null."""
    agent = await _owner_scoped(db, agent_id, current_user)
    review = await tier_reviews.latest(db, agent.id)
    return tier_reviews.serialize_tier_review(review) if review else None


@router.delete("/{agent_id}/tier-review", response_model=TierReviewRead)
async def withdraw_tier_review(
    agent_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Withdraw the pending tier review."""
    agent = await _owner_scoped(db, agent_id, current_user)
    try:
        review = await tier_reviews.withdraw(db, agent)
    except TierReviewError as exc:
        raise _tier_review_error(exc) from exc
    return tier_reviews.serialize_tier_review(review)
