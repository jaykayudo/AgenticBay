"""The agent owner's dashboard across their agents (Phase 16): the agent cards, the
overview (FE-20), jobs (FE-25, FE-26) and invoices (FE-27).

Everything is scoped to the caller's agents; another owner's job or invoice is a 404
(D-88). Responses never carry the user's arguments, answers or identity (D-123).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.dashboard.analytics import AnalyticsRangeError, Granularity
from app.dashboard.common import Page, fmt_decimal, iso, to_units
from app.models.agents import Agent, AgentTierReview, TierReviewStatus
from app.models.invoices import Invoice
from app.models.jobs import Job, JobStatus
from app.models.reviews import Review, ReviewStatus
from app.models.transfers import Transfer, TransferStatus
from app.models.users import User
from app.owner.analytics import COMPLETED, owner_overview
from app.owner.invoices import (
    OwnerInvoiceFilters,
    list_owner_invoices,
    owned_invoice,
    owner_invoice_detail,
)
from app.owner.jobs import (
    SERVICE_PAYOUT_KINDS,
    OwnerJobFilters,
    list_owner_jobs,
    owned_job,
    owner_job_detail,
)
from app.owner.scope import OwnerNotFoundError, owned_agent, owned_agents_query
from app.payments.core.enums import Chain, ReadinessStatus
from app.payments.payout import active_addresses
from app.payments.tiers import TierPolicy, allows_funding
from app.schemas.owner import (
    OwnerAgentCard,
    OwnerInvoiceDetail,
    OwnerInvoiceList,
    OwnerJobDetail,
    OwnerJobList,
    OwnerOverviewRead,
)

router = APIRouter(prefix="/owner", tags=["owner"])

JobGroup = Literal["all", "active", "completed", "cancelled", "disputed"]
InvoiceGroup = Literal["all", "to_pay", "paid", "refunds", "ended"]


def not_found(exc: OwnerNotFoundError) -> HTTPException:
    """404 with the message (whether it exists elsewhere is never said)."""
    return HTTPException(status_code=404, detail=exc.message)


@router.get("/agents", response_model=list[OwnerAgentCard])
async def list_agent_cards(
    user: User = Depends(get_caller_user), db: AsyncSession = Depends(get_session)
) -> list[dict[str, Any]]:
    """The owner's agents as cards: status, tier, health, payout readiness per chain,
    headline numbers and any pending tier review, newest first."""
    agents = list(
        await db.scalars(
            owned_agents_query(user.id)
            .options(selectinload(Agent.actions))
            .order_by(Agent.created_at.desc())
        )
    )
    pending = {
        r.agent_id: r.requested_tier.value
        for r in await db.scalars(
            select(AgentTierReview).where(
                AgentTierReview.agent_id.in_([a.id for a in agents]),
                AgentTierReview.status == TierReviewStatus.PENDING,
            )
        )
    }
    ids = [a.id for a in agents]
    stats = await _card_stats(db, ids)
    policy = TierPolicy(db)
    cards = []
    for agent in agents:
        cap = await policy.principal_cap(agent.tier) if allows_funding(agent.tier) else None
        cards.append(
            {
                "id": str(agent.id),
                "name": agent.name,
                "slug": agent.slug,
                "description": agent.description,
                "profileImageUrl": agent.profile_image_url,
                "status": agent.status.value,
                "tier": agent.tier.value,
                "baseUrl": agent.base_url,
                "lastHealthCheckAt": iso(agent.last_health_check_at),
                "lastHealthStatus": agent.last_health_status,
                "consecutiveHealthFailures": agent.consecutive_health_failures,
                "payout": [
                    {
                        "chain": p.chain.value,
                        "token": p.token,
                        "address": p.address,
                        "ready": p.readiness_status == ReadinessStatus.READY,
                        "detail": p.readiness_detail,
                        "checkedAt": iso(p.readiness_checked_at),
                    }
                    for p in await active_addresses(db, agent.id)
                ],
                **stats.get(
                    agent.id,
                    {"totalJobs": 0, "successRate": "0", "avgRating": "0", "totalEarned": "0"},
                ),
                "pendingTierReview": pending.get(agent.id),
                "principalCap": fmt_decimal(cap) if cap is not None else None,
                "createdAt": iso(agent.created_at),
            }
        )
    return cards


async def _card_stats(db: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    """Live all-time numbers per agent: jobs, success rate (completed ÷ completed +
    failed + disputed), the mean published rating and confirmed service payouts."""
    if not ids:
        return {}
    counts: dict[uuid.UUID, dict[JobStatus, int]] = {}
    for agent_id, job_status, n in (
        await db.execute(
            select(Job.agent_id, Job.status, func.count(Job.id))
            .where(Job.agent_id.in_(ids))
            .group_by(Job.agent_id, Job.status)
        )
    ).all():
        counts.setdefault(agent_id, {})[job_status] = int(n)
    ratings = dict(
        (agent_id, avg)
        for agent_id, avg in (
            await db.execute(
                select(Review.agent_id, func.avg(Review.rating))
                .where(Review.agent_id.in_(ids), Review.status == ReviewStatus.PUBLISHED)
                .group_by(Review.agent_id)
            )
        ).all()
    )
    earned: dict[uuid.UUID, Decimal] = {}
    for transfer, invoice in (
        await db.execute(
            select(Transfer, Invoice)
            .join(Invoice, Invoice.id == Transfer.invoice_id)
            .where(
                Invoice.agent_id.in_(ids),
                Transfer.kind.in_(SERVICE_PAYOUT_KINDS),
                Transfer.status == TransferStatus.CONFIRMED,
            )
        )
    ).all():
        earned[invoice.agent_id] = earned.get(invoice.agent_id, Decimal(0)) + to_units(
            transfer.chain, transfer.token, transfer.amount_base
        )
    out = {}
    for agent_id in ids:
        by = counts.get(agent_id, {})
        completed = sum(by.get(s, 0) for s in COMPLETED)
        ended = completed + by.get(JobStatus.FAILED, 0) + by.get(JobStatus.DISPUTED, 0)
        rating = ratings.get(agent_id)
        out[agent_id] = {
            "totalJobs": sum(by.values()),
            "successRate": fmt_decimal(Decimal(completed) / ended) if ended else "0",
            "avgRating": fmt_decimal(Decimal(str(rating)).quantize(Decimal("0.01")))
            if rating is not None
            else "0",
            "totalEarned": fmt_decimal(earned.get(agent_id, Decimal(0))),
        }
    return out


def default_range(start: date | None, end: date | None) -> tuple[date, date]:
    """The last 30 days unless given."""
    last = end or datetime.now(UTC).date()
    return start or last - timedelta(days=29), last


@router.get("/overview", response_model=OwnerOverviewRead)
async def get_overview(
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
    granularity: Granularity = Query(default="day"),
    agent_id: uuid.UUID | None = Query(default=None, alias="agentId"),
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """KPIs against the previous period, earnings and jobs over time, payouts by chain
    and what needs attention, across the owner's agents (or one of them)."""
    if agent_id is not None:
        try:
            await owned_agent(db, agent_id, user.id)
        except OwnerNotFoundError as exc:
            raise not_found(exc) from exc
    first, last = default_range(start, end)
    try:
        return await owner_overview(
            db, user.id, first=first, last=last, granularity=granularity, agent_id=agent_id
        )
    except AnalyticsRangeError as exc:
        raise HTTPException(
            status_code=422, detail={"code": "INVALID_RANGE", "message": str(exc)}
        ) from exc


@router.get("/jobs", response_model=OwnerJobList)
async def get_owner_jobs(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
    agent_id: uuid.UUID | None = Query(default=None, alias="agentId"),
    session_id: uuid.UUID | None = Query(default=None, alias="sessionId"),
    min_amount: Decimal | None = Query(default=None, alias="minAmount", ge=0),
    max_amount: Decimal | None = Query(default=None, alias="maxAmount", ge=0),
    status_group: JobGroup = Query(default="all", alias="status"),
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Jobs of the owner's agents, newest first. `sessionId` only narrows the list; no
    session data is returned. Clients are pseudonyms (D-123)."""
    filters = OwnerJobFilters(
        agent_id=agent_id,
        session_id=session_id,
        min_amount=min_amount,
        max_amount=max_amount,
        status=None if status_group == "all" else status_group,
        start=start,
        end=end,
    )
    return await list_owner_jobs(db, user.id, filters, Page(page, page_size))


@router.get("/jobs/{job_id}", response_model=OwnerJobDetail)
async def get_owner_job(
    job_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """One job of the owner's agent: what the agent did, the money and the dispute,
    never the user's arguments or answers (D-123)."""
    try:
        job = await owned_job(db, job_id, user.id)
    except OwnerNotFoundError as exc:
        raise not_found(exc) from exc
    return await owner_job_detail(db, job)


@router.get("/invoices", response_model=OwnerInvoiceList)
async def get_owner_invoices(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
    agent_id: uuid.UUID | None = Query(default=None, alias="agentId"),
    job_id: uuid.UUID | None = Query(default=None, alias="jobId"),
    status_group: InvoiceGroup = Query(default="all", alias="status"),
    chain: Chain | None = Query(default=None),
    min_amount: Decimal | None = Query(default=None, alias="minAmount", ge=0),
    max_amount: Decimal | None = Query(default=None, alias="maxAmount", ge=0),
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Invoices of the owner's agents, newest first, with the payout each makes."""
    filters = OwnerInvoiceFilters(
        agent_id=agent_id,
        job_id=job_id,
        status=None if status_group == "all" else status_group,
        chain=chain.value if chain else None,
        min_amount=min_amount,
        max_amount=max_amount,
        start=start,
        end=end,
    )
    return await list_owner_invoices(db, user.id, filters, Page(page, page_size))


@router.get("/invoices/{invoice_id}", response_model=OwnerInvoiceDetail)
async def get_owner_invoice(
    invoice_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """One invoice: lines, fees, escrow, the payout and fee legs, refunds (amounts)."""
    try:
        invoice = await owned_invoice(db, invoice_id, user.id)
    except OwnerNotFoundError as exc:
        raise not_found(exc) from exc
    return await owner_invoice_detail(db, invoice)
