from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.admin import audit
from app.admin.deps import AdminContext, AdminForbiddenError, require_admin
from app.api.deps import get_session
from app.api.routes.agents import AgentRead, serialize_agent
from app.api.routing import CommittingRoute
from app.models.admin import AdminRole
from app.models.agents import Agent, AgentTier, TierReviewStatus
from app.models.jobs import Job, JobStatus
from app.models.users import User, UserRole, UserStatus
from app.owner import tier_reviews
from app.payments.invoices import money
from app.payments.tiers import TierPolicy, change_tier, funding_summary, serialize_tier_cap
from app.schemas.owner import TierReviewRead
from app.services.agent_index_service import AgentVectorIndexError
from app.services.review_service import (
    AgentReviewNotFoundError,
    AgentReviewStateError,
    ReviewService,
)
from app.sessions.errors import NotFoundError

router = APIRouter(route_class=CommittingRoute, prefix="/admin", tags=["admin"])


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class RejectAgentRequest(APIModel):
    reason: str = Field(min_length=1)


class UserStatusRequest(APIModel):
    status: UserStatus


class UserRead(APIModel):
    id: UUID
    email: str
    username: str | None
    display_name: str | None = Field(alias="displayName")
    role: UserRole
    status: UserStatus
    email_verified: bool = Field(alias="emailVerified")
    kyc_verified: bool = Field(alias="kycVerified")
    created_at: datetime = Field(alias="createdAt")


class AgentReviewDetail(APIModel):
    agent: AgentRead
    owner: UserRead
    source_code_url: str | None = Field(alias="sourceCodeUrl")
    review_notes: str | None = Field(alias="reviewNotes")


class JobAdminRead(APIModel):
    id: UUID
    session_id: UUID = Field(alias="sessionId")
    seq: int
    buyer_id: UUID = Field(alias="buyerId")
    agent_id: UUID = Field(alias="agentId")
    status: JobStatus
    # The paid invoice's total in USDC (decimal string), if any
    amount_usdc: str | None = Field(alias="amountUsdc")
    created_at: datetime = Field(alias="createdAt")
    started_at: datetime | None = Field(alias="startedAt")
    completed_at: datetime | None = Field(alias="completedAt")


class AdminStatsResponse(APIModel):
    users: int
    agents: int
    pending_agents: int = Field(alias="pendingAgents")
    jobs: int
    active_jobs: int = Field(alias="activeJobs")
    volume_usdc: float = Field(alias="volumeUsdc")


# D-60: every role reads; OPS and SUPERADMIN act on agents and users.
any_admin = require_admin()
ops_or_superadmin = require_admin(AdminRole.OPS, AdminRole.SUPERADMIN)
finance_or_superadmin = require_admin(AdminRole.FINANCE, AdminRole.SUPERADMIN)


async def _agent_state(db: AsyncSession, agent_id: UUID) -> dict[str, str] | None:
    agent = await db.get(Agent, agent_id)
    return {"status": agent.status.value} if agent else None


def _audit_agent(
    db: AsyncSession,
    admin: AdminContext,
    action: str,
    agent: Agent,
    before: dict[str, str] | None,
) -> None:
    audit.record(
        db,
        actor_id=admin.admin.id,
        action=action,
        target_type="agent",
        target_id=agent.id,
        before=before,
        after={"status": agent.status.value, "review_notes": agent.review_notes},
        ip=admin.ip,
    )


def serialize_user(user: User) -> UserRead:
    return UserRead(
        id=user.id,
        email=user.email,
        username=user.username,
        displayName=user.display_name,
        role=user.role,
        status=user.status,
        emailVerified=user.email_verified,
        kycVerified=user.kyc_verified,
        createdAt=user.created_at,
    )


def serialize_review_detail(agent: Agent) -> AgentReviewDetail:
    return AgentReviewDetail(
        agent=serialize_agent(agent),
        owner=serialize_user(agent.owner),
        sourceCodeUrl=agent.source_code_url,
        reviewNotes=agent.review_notes,
    )


def serialize_job(job: Job) -> JobAdminRead:
    paid = [i for i in job.invoices if i.paid_at is not None]
    amount = money(paid[-1], paid[-1].total_base) if paid else None
    return JobAdminRead(
        id=job.id,
        sessionId=job.session_id,
        seq=job.seq,
        buyerId=job.buyer_id,
        agentId=job.agent_id,
        status=job.status,
        amountUsdc=amount,
        createdAt=job.created_at,
        startedAt=job.started_at,
        completedAt=job.completed_at,
    )


@router.get("/agents/pending", response_model=list[AgentRead])
async def list_pending_agents(
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[AgentRead]:
    del admin
    agents = await ReviewService(db).pending_agents()
    return [serialize_agent(agent) for agent in agents]


@router.patch("/agents/{agent_id}/approve", response_model=AgentRead)
async def approve_agent(
    agent_id: UUID,
    admin: AdminContext = Depends(ops_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> AgentRead:
    try:
        before = await _agent_state(db, agent_id)
        agent = await ReviewService(db).approve_agent(agent_id, admin.admin)
        _audit_agent(db, admin, "agent.approve", agent, before)
        return serialize_agent(agent)
    except AgentVectorIndexError as exc:
        # Approval makes the agent searchable; without the embedding provider it can't
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The search index is unavailable, so the agent can't be listed yet. "
            "Try again in a minute.",
        ) from exc
    except AgentReviewNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AgentReviewStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.patch("/agents/{agent_id}/reject", response_model=AgentRead)
async def reject_agent(
    agent_id: UUID,
    payload: RejectAgentRequest,
    admin: AdminContext = Depends(ops_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> AgentRead:
    try:
        before = await _agent_state(db, agent_id)
        agent = await ReviewService(db).reject_agent(agent_id, admin.admin, payload.reason)
        _audit_agent(db, admin, "agent.reject", agent, before)
        return serialize_agent(agent)
    except AgentReviewNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AgentReviewStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get("/agents/{agent_id}/review", response_model=AgentReviewDetail)
async def get_agent_review_detail(
    agent_id: UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> AgentReviewDetail:
    del admin
    try:
        agent = await ReviewService(db).review_detail(agent_id)
        return serialize_review_detail(agent)
    except AgentReviewNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


# ── Tiers (D-47): FINANCE or SUPERADMIN change them; every role reads ──────────


class TierChangeRequest(APIModel):
    tier: AgentTier
    reason: str = Field(default="", max_length=1000)


@router.get("/tiers")
async def list_tiers(
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Every tier with its effective principal cap and platform fee rate."""
    del admin
    return [serialize_tier_cap(row) for row in await TierPolicy(db).table()]


@router.put("/agents/{agent_id}/tier")
async def change_agent_tier(
    agent_id: UUID,
    payload: TierChangeRequest,
    admin: AdminContext = Depends(finance_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Promote or demote an agent (audited). Promotion to LEVEL_2 is the verification
    for funded services; a demotion applies from the next invoice."""
    try:
        agent, before = await change_tier(
            db, agent_id, payload.tier, admin.admin, reason=payload.reason
        )
    except AdminForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=exc.message) from exc
    if before != agent.tier:
        audit.record(
            db,
            actor_id=admin.admin.id,
            action="agent.tier_change",
            target_type="agent",
            target_id=agent.id,
            before={"tier": before.value},
            after={"tier": agent.tier.value, "reason": payload.reason},
            ip=admin.ip,
        )
    await db.refresh(agent, ["actions"])
    return {
        "agentId": str(agent.id),
        "previousTier": before.value,
        **{_camel(k): v for k, v in (await funding_summary(db, agent.tier, agent.actions)).items()},
    }


def _camel(key: str) -> str:
    head, *rest = key.split("_")
    return head + "".join(part.title() for part in rest)


@router.get("/users", response_model=list[UserRead])
async def list_admin_users(
    q: str | None = Query(default=None, max_length=200, description="Email, name or id"),
    role: UserRole | None = Query(default=None),
    status_filter: UserStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[UserRead]:
    del admin
    stmt = select(User).order_by(User.created_at.desc()).offset(offset).limit(limit)
    if role is not None:
        stmt = stmt.where(User.role == role)
    if status_filter is not None:
        stmt = stmt.where(User.status == status_filter)
    if q and q.strip():
        term = q.strip()
        try:
            stmt = stmt.where(User.id == UUID(term))
        except ValueError:
            like = f"%{term}%"
            stmt = stmt.where(
                or_(
                    User.email.ilike(like),
                    User.username.ilike(like),
                    User.display_name.ilike(like),
                    User.first_name.ilike(like),
                    User.last_name.ilike(like),
                )
            )
    result = await db.execute(stmt)
    return [serialize_user(user) for user in result.scalars().all()]


@router.patch("/users/{user_id}/status", response_model=UserRead)
async def update_user_status(
    user_id: UUID,
    payload: UserStatusRequest,
    admin: AdminContext = Depends(ops_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> UserRead:
    if payload.status not in {UserStatus.ACTIVE, UserStatus.SUSPENDED, UserStatus.BANNED}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Admins can set a user ACTIVE, SUSPENDED or BANNED.",
        )
    try:
        previous = await db.get(User, user_id)
        before = {"status": previous.status.value} if previous else None
        user = await ReviewService(db).set_user_status(user_id, payload.status)
        audit.record(
            db,
            actor_id=admin.admin.id,
            action="user.set_status",
            target_type="user",
            target_id=user.id,
            before=before,
            after={"status": user.status.value},
            ip=admin.ip,
        )
        return serialize_user(user)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/jobs", response_model=list[JobAdminRead])
async def list_admin_jobs(
    status_filter: JobStatus | None = Query(default=None, alias="status"),
    buyer_id: UUID | None = Query(default=None, alias="buyerId"),
    agent_id: UUID | None = Query(default=None, alias="agentId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[JobAdminRead]:
    del admin
    stmt = select(Job).options(selectinload(Job.invoices)).order_by(Job.created_at.desc())
    if status_filter is not None:
        stmt = stmt.where(Job.status == status_filter)
    if buyer_id is not None:
        stmt = stmt.where(Job.buyer_id == buyer_id)
    if agent_id is not None:
        stmt = stmt.where(Job.agent_id == agent_id)
    result = await db.execute(stmt.offset(offset).limit(limit))
    return [serialize_job(job) for job in result.scalars().unique().all()]


@router.get("/stats", response_model=AdminStatsResponse)
async def get_admin_stats(
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> AdminStatsResponse:
    del admin
    stats = await ReviewService(db).admin_stats()
    return AdminStatsResponse.model_validate(stats)


# ── Tier reviews (FE-23, D-64) ───────────────────────────────────────────────


class TierReviewDecision(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    approve: bool
    # On approval, a tier other than the one asked for (e.g. one step at a time)
    tier: AgentTier | None = None
    note: str = Field(default="", max_length=2000)


@router.get("/tier-reviews", response_model=list[TierReviewRead])
async def list_tier_reviews(
    review_status: TierReviewStatus | None = Query(default=None, alias="status"),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Owners' tier review requests, pending first, with each agent's current tier."""
    del admin
    return [
        tier_reviews.serialize_tier_review(review, agent)
        for review, agent in await tier_reviews.list_reviews(db, review_status)
    ]


@router.post("/tier-reviews/{review_id}/decide", response_model=TierReviewRead)
async def decide_tier_review(
    review_id: UUID,
    payload: TierReviewDecision,
    admin: AdminContext = Depends(finance_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Approve (the tier changes; the owner gets `tier_changed`) or reject (the owner
    gets `tier_review_rejected` with the note). FINANCE or SUPERADMIN, audited."""
    try:
        review, agent = await tier_reviews.decide(
            db,
            review_id,
            admin.admin,
            approve=payload.approve,
            tier=payload.tier,
            note=payload.note,
        )
    except AdminForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except tier_reviews.TierReviewError as exc:
        raise HTTPException(
            status_code=exc.status, detail={"code": exc.code, "message": exc.message}
        ) from exc
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="agent.tier_review_decide",
        target_type="agent",
        target_id=agent.id,
        before={"status": "PENDING", "requestedTier": review.requested_tier.value},
        after={
            "status": review.status.value,
            "tier": agent.tier.value,
            "note": payload.note,
        },
        ip=admin.ip,
    )
    return tier_reviews.serialize_tier_review(review, agent)
