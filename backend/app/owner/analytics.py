"""Owner analytics: the overview across agents (FE-20) and one agent's analytics (FE-21).

Definitions (Phase 16), in the window unless said otherwise:

- **earnings**: confirmed payouts of service fees to the agent (escrow and dispute
  releases), by the time they confirmed; principal sent to spend isn't earnings.
- **pending escrow** (now, not windowed): what paid invoices will pay the agent once
  released.
- **held payouts** (now): payouts waiting for a payout address that can receive.
- **jobs** count in the period they were created; **completed** = accepted, settled or
  resolved.
- **success rate**: completed ÷ (completed + failed + disputed); None without any.
- **dispute rate**: disputes opened ÷ jobs delivered; None without deliveries.
- **rating**: the mean of the reviews written in the window.

Computed directly over a bounded range; Phase 17 adds the aggregate cache.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.dashboard.analytics import GROUPS, Granularity, Window, period_of, periods
from app.dashboard.common import aware, fmt_decimal, iso, to_units
from app.dashboard.jobs import group_of
from app.models.agents import Agent, AgentStatus, AgentTierReview, TierReviewStatus
from app.models.disputes import ACTIVE_DISPUTE_STATUSES, Dispute
from app.models.invoices import Invoice, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.payments import AgentPayoutAddress
from app.models.reviews import Review
from app.models.transfers import PAYOUT_KINDS, Transfer, TransferStatus
from app.models.users import User
from app.owner.jobs import SERVICE_PAYOUT_KINDS, expected_payout_base
from app.payments.core.enums import ReadinessStatus
from app.payments.tiers import TierPolicy

J = JobStatus
COMPLETED = frozenset({J.ACCEPTED, J.SETTLED, J.RESOLVED})


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


async def _payouts(
    db: AsyncSession, agent_ids: list[uuid.UUID], window: Window | None = None
) -> list[tuple[Transfer, Invoice]]:
    """Confirmed service payouts of these agents (in the window, by confirmation)."""
    if not agent_ids:
        return []
    query = (
        select(Transfer, Invoice)
        .join(Invoice, Invoice.id == Transfer.invoice_id)
        .where(
            Invoice.agent_id.in_(agent_ids),
            Transfer.kind.in_(SERVICE_PAYOUT_KINDS),
            Transfer.status == TransferStatus.CONFIRMED,
        )
    )
    if window is not None:
        query = query.where(
            Transfer.confirmed_at >= window.start, Transfer.confirmed_at < window.end
        )
    return [(t, i) for t, i in (await db.execute(query)).all()]


async def _jobs(db: AsyncSession, agent_ids: list[uuid.UUID], window: Window) -> list[Job]:
    if not agent_ids:
        return []
    return list(
        await db.scalars(
            select(Job).where(
                Job.agent_id.in_(agent_ids),
                Job.created_at >= window.start,
                Job.created_at < window.end,
            )
        )
    )


async def _reviews(db: AsyncSession, agent_ids: list[uuid.UUID], window: Window) -> list[Review]:
    if not agent_ids:
        return []
    return list(
        await db.scalars(
            select(Review)
            .where(
                Review.agent_id.in_(agent_ids),
                Review.created_at >= window.start,
                Review.created_at < window.end,
            )
            .order_by(Review.created_at.desc())
        )
    )


async def _disputes_opened(db: AsyncSession, agent_ids: list[uuid.UUID], window: Window) -> int:
    if not agent_ids:
        return 0
    rows = await db.scalars(
        select(Dispute.id)
        .join(Job, Job.id == Dispute.job_id)
        .where(
            Job.agent_id.in_(agent_ids),
            Dispute.opened_at >= window.start,
            Dispute.opened_at < window.end,
        )
    )
    return len(list(rows))


def _earned(payouts: list[tuple[Transfer, Invoice]]) -> Decimal:
    return sum((to_units(t.chain, t.token, t.amount_base) for t, _ in payouts), start=Decimal(0))


def _avg_rating(reviews: list[Review]) -> str | None:
    if not reviews:
        return None
    return fmt_decimal(
        (Decimal(sum(r.rating for r in reviews)) / len(reviews)).quantize(Decimal("0.01"))
    )


async def _windowed_kpis(
    db: AsyncSession, agent_ids: list[uuid.UUID], window: Window
) -> dict[str, Any]:
    jobs = await _jobs(db, agent_ids, window)
    payouts = await _payouts(db, agent_ids, window)
    reviews = await _reviews(db, agent_ids, window)
    completed = sum(1 for j in jobs if j.status in COMPLETED)
    failed = sum(1 for j in jobs if j.status == J.FAILED)
    disputed = sum(1 for j in jobs if j.status == J.DISPUTED)
    delivered = sum(1 for j in jobs if j.delivered_at is not None)
    return {
        "netEarnings": fmt_decimal(_earned(payouts)),
        "jobs": len(jobs),
        "jobsCompleted": completed,
        "successRate": _rate(completed, completed + failed + disputed),
        "disputeRate": _rate(await _disputes_opened(db, agent_ids, window), delivered),
        "avgRating": _avg_rating(reviews),
    }


async def _pending_and_held(db: AsyncSession, agent_ids: list[uuid.UUID]) -> dict[str, Any]:
    """Pending escrow and held payouts right now."""
    if not agent_ids:
        return {"pendingEscrow": "0", "heldPayouts": {"amount": "0", "count": 0}}
    invoices = list(
        await db.scalars(
            select(Invoice).where(
                Invoice.agent_id.in_(agent_ids),
                Invoice.status.in_((InvoiceStatus.PAID, InvoiceStatus.RELEASING)),
            )
        )
    )
    sent: set[uuid.UUID | None] = set()
    if invoices:
        sent = set(
            await db.scalars(
                select(Transfer.invoice_id).where(
                    Transfer.invoice_id.in_([i.id for i in invoices]),
                    Transfer.kind.in_(SERVICE_PAYOUT_KINDS),
                    Transfer.status == TransferStatus.CONFIRMED,
                )
            )
        )
    pending = sum(
        (to_units(i.chain, i.token, expected_payout_base(i)) for i in invoices if i.id not in sent),
        start=Decimal(0),
    )
    held = list(
        await db.scalars(
            select(Transfer)
            .join(Invoice, Invoice.id == Transfer.invoice_id)
            .where(
                Invoice.agent_id.in_(agent_ids),
                Transfer.kind.in_(PAYOUT_KINDS),
                Transfer.status == TransferStatus.HELD,
            )
        )
    )
    return {
        "pendingEscrow": fmt_decimal(pending),
        "heldPayouts": {
            "amount": fmt_decimal(
                sum((to_units(t.chain, t.token, t.amount_base) for t in held), start=Decimal(0))
            ),
            "count": len(held),
        },
    }


def _earnings_series(
    payouts: list[tuple[Transfer, Invoice]], keys: list[date], granularity: Granularity
) -> list[dict[str, Any]]:
    by: dict[date, dict[str, Decimal]] = {k: defaultdict(Decimal) for k in keys}
    for t, _ in payouts:
        assert t.confirmed_at is not None
        bucket = by.get(period_of(t.confirmed_at, granularity))
        if bucket is not None:
            bucket[t.chain.value] += to_units(t.chain, t.token, t.amount_base)
    return [
        {"period": k.isoformat(), "byChain": {c: fmt_decimal(v) for c, v in sorted(by[k].items())}}
        for k in keys
    ]


async def _attention(db: AsyncSession, agents: list[Agent]) -> list[dict[str, Any]]:
    """What the owner should fix, each with where."""
    items: list[dict[str, Any]] = []
    ids = [a.id for a in agents]
    names = {a.id: a.name for a in agents}
    policy = TierPolicy(db)
    for agent in agents:
        if agent.status in (AgentStatus.DRAFT, AgentStatus.REJECTED):
            items.append(
                {
                    "kind": "not_verified",
                    "agentId": str(agent.id),
                    "agentName": agent.name,
                    "message": "Not verified yet: finish onboarding to list it."
                    if agent.status == AgentStatus.DRAFT
                    else "The listing was rejected; see the review notes.",
                }
            )
        elif agent.status == AgentStatus.ACTIVE and (
            agent.consecutive_health_failures > 0
            or (agent.last_health_status not in (None, "healthy"))
        ):
            items.append(
                {
                    "kind": "unhealthy",
                    "agentId": str(agent.id),
                    "agentName": agent.name,
                    "message": f"Health checks are failing ({agent.last_health_status or 'unreachable'}).",
                }
            )
        cap = await policy.principal_cap(agent.tier)
        for action in agent.actions:
            funding = action.funding or {}
            if action.is_active and funding and Decimal(str(funding.get("max_principal", 0))) > cap:
                items.append(
                    {
                        "kind": "funding_above_cap",
                        "agentId": str(agent.id),
                        "agentName": agent.name,
                        "message": f"{action.name} asks for up to {funding['max_principal']} USDC of "
                        f"principal; the tier allows {fmt_decimal(cap)}.",
                    }
                )
    if not ids:
        return items
    for payout in await db.scalars(
        select(AgentPayoutAddress).where(
            AgentPayoutAddress.agent_id.in_(ids),
            AgentPayoutAddress.replaced_at.is_(None),
            AgentPayoutAddress.readiness_status != ReadinessStatus.READY,
        )
    ):
        items.append(
            {
                "kind": "payout_not_ready",
                "agentId": str(payout.agent_id),
                "agentName": names.get(payout.agent_id, ""),
                "message": f"{payout.chain.value} payout address can't receive yet: "
                f"{payout.readiness_detail or 'not checked'}",
            }
        )
    rows = await db.execute(
        select(Dispute.id, Job.id, Job.agent_id)
        .join(Job, Job.id == Dispute.job_id)
        .where(
            Job.agent_id.in_(ids),
            Dispute.status.in_(ACTIVE_DISPUTE_STATUSES),
            Dispute.agent_response.is_(None),
        )
    )
    for dispute_id, job_id, agent_id in rows.all():
        items.append(
            {
                "kind": "dispute_awaiting_reply",
                "agentId": str(agent_id),
                "agentName": names.get(agent_id, ""),
                "jobId": str(job_id),
                "disputeId": str(dispute_id),
                "message": "A client disputed a delivery: reply from the job page.",
            }
        )
    for review in await db.scalars(
        select(AgentTierReview).where(
            AgentTierReview.agent_id.in_(ids), AgentTierReview.status == TierReviewStatus.PENDING
        )
    ):
        items.append(
            {
                "kind": "tier_review_pending",
                "agentId": str(review.agent_id),
                "agentName": names.get(review.agent_id, ""),
                "message": f"Tier review to {review.requested_tier.value} is waiting for the team.",
            }
        )
    return items


async def owner_overview(
    db: AsyncSession,
    owner_id: uuid.UUID,
    *,
    first: date,
    last: date,
    granularity: Granularity = "day",
    agent_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """The overview across the owner's agents (or one of them)."""
    window = Window.of(first, last)
    query = select(Agent).where(Agent.owner_id == owner_id, Agent.deleted_at.is_(None))
    if agent_id is not None:
        query = query.where(Agent.id == agent_id)

    agents = list(await db.scalars(query.options(selectinload(Agent.actions)).order_by(Agent.name)))
    ids = [a.id for a in agents]
    kpis = {**await _windowed_kpis(db, ids, window), **await _pending_and_held(db, ids)}
    kpis["previous"] = await _windowed_kpis(db, ids, window.previous())

    keys = periods(window, granularity)
    payouts = await _payouts(db, ids, window)
    jobs = await _jobs(db, ids, window)
    reviews = await _reviews(db, ids, window)
    by_agent: dict[date, dict[str, int]] = {k: defaultdict(int) for k in keys}
    for job in jobs:
        by_agent[period_of(job.created_at, granularity)][str(job.agent_id)] += 1
    ratings: dict[date, list[int]] = {k: [] for k in keys}
    for review in reviews:
        ratings[period_of(review.created_at, granularity)].append(review.rating)
    by_chain: dict[str, Decimal] = defaultdict(Decimal)
    for t, _ in payouts:
        by_chain[t.chain.value] += to_units(t.chain, t.token, t.amount_base)
    return {
        "range": {
            "from": first.isoformat(),
            "to": last.isoformat(),
            "granularity": granularity,
            "agentId": str(agent_id) if agent_id else None,
        },
        "agents": [{"id": str(a.id), "name": a.name} for a in agents],
        "kpis": kpis,
        "series": {
            "earnings": _earnings_series(payouts, keys, granularity),
            "jobsByAgent": [{"period": k.isoformat(), "byAgent": dict(by_agent[k])} for k in keys],
            "ratings": [
                {
                    "period": k.isoformat(),
                    "avg": _avg_rating_values(ratings[k]),
                    "count": len(ratings[k]),
                }
                for k in keys
            ],
        },
        "payoutsByChain": [
            {"chain": c, "amount": fmt_decimal(v)} for c, v in sorted(by_chain.items())
        ],
        "attention": await _attention(db, agents),
    }


def _avg_rating_values(values: list[int]) -> str | None:
    if not values:
        return None
    return fmt_decimal((Decimal(sum(values)) / len(values)).quantize(Decimal("0.01")))


async def agent_analytics(
    db: AsyncSession,
    agent: Agent,
    *,
    first: date,
    last: date,
    granularity: Granularity = "day",
) -> dict[str, Any]:
    """One agent's analytics (FE-21), for its owner."""
    window = Window.of(first, last)
    ids = [agent.id]

    async def kpis_for(w: Window) -> dict[str, Any]:
        jobs = await _jobs(db, ids, w)
        reviews = await _reviews(db, ids, w)
        completed = sum(1 for j in jobs if j.status in COMPLETED)
        failed = sum(1 for j in jobs if j.status == J.FAILED)
        disputed = sum(1 for j in jobs if j.status in (J.DISPUTED, J.RESOLVED))
        durations = [
            (aware(j.delivered_at) - aware(j.paid_at or j.created_at)).total_seconds()  # type: ignore[operator]
            for j in jobs
            if j.delivered_at is not None
        ]
        return {
            "earned": fmt_decimal(_earned(await _payouts(db, ids, w))),
            "jobs": len(jobs),
            "completed": completed,
            "failed": failed,
            "cancelled": sum(1 for j in jobs if j.status in (J.CANCELLED, J.EXPIRED)),
            "disputed": disputed,
            "successRate": _rate(completed, completed + failed + disputed),
            "avgRating": _avg_rating(reviews),
            "avgDurationSec": int(sum(durations) / len(durations)) if durations else None,
        }

    kpis = await kpis_for(window)
    kpis["previous"] = await kpis_for(window.previous())
    keys = periods(window, granularity)
    payouts = await _payouts(db, ids, window)
    jobs = await _jobs(db, ids, window)
    reviews = await _reviews(db, ids, window)

    jobs_by: dict[date, dict[str, int]] = {k: dict.fromkeys(GROUPS, 0) for k in keys}
    for job in jobs:
        jobs_by[period_of(job.created_at, granularity)][group_of(job.status)] += 1
    job_action = {j.id: j.action or "—" for j in jobs}
    by_action: dict[str, dict[str, Any]] = defaultdict(lambda: {"jobs": 0, "earned": Decimal(0)})
    for job in jobs:
        by_action[job.action or "—"]["jobs"] += 1
    for t, invoice in payouts:
        action = job_action.get(invoice.job_id) or invoice.action or "—"
        by_action[action]["earned"] += to_units(t.chain, t.token, t.amount_base)
    reviewers = {
        u.id: u
        for u in (
            await db.scalars(select(User).where(User.id.in_({r.reviewer_id for r in reviews[:5]})))
            if reviews
            else []
        )
    }
    return {
        "range": {"from": first.isoformat(), "to": last.isoformat(), "granularity": granularity},
        "kpis": kpis,
        "series": {
            "earnings": _earnings_series(payouts, keys, granularity),
            "jobsByStatus": [{"period": k.isoformat(), **jobs_by[k]} for k in keys],
        },
        "byAction": [
            {"action": name, "jobs": v["jobs"], "earned": fmt_decimal(v["earned"])}
            for name, v in sorted(by_action.items(), key=lambda kv: (-kv[1]["jobs"], kv[0]))
        ],
        "ratings": [
            {"rating": n, "count": sum(1 for r in reviews if r.rating == n)} for n in range(1, 6)
        ],
        "recentReviews": [
            {
                "rating": r.rating,
                "comment": r.body,
                "reviewerName": _reviewer_name(reviewers.get(r.reviewer_id)),
                "createdAt": iso(r.created_at),
            }
            for r in reviews[:5]
        ],
    }


def _reviewer_name(user: User | None) -> str | None:
    """The public review name (display name or first name), as on the agent's page."""
    if user is None:
        return None
    return user.display_name or user.first_name or None


__all__ = ["COMPLETED", "agent_analytics", "owner_overview"]
