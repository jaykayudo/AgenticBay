"""Jobs for the Jobs page and the job page (FE-07, FE-08).

- `list_jobs`: the user's jobs with filters (dates, agent, paid amount, status
  group), newest first, plus the agents they used (the filter's facets).
- `job_detail`: one job with its agent, invoices, timeline, dispute, review and
  what the user may do next (`canCancel`, `canAccept`, `canDispute`, `canReview`),
  decided here from the job service's rules so the UI never re-derives them.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.dashboard.common import (
    Page,
    agent_summary,
    aware,
    date_window,
    fmt_decimal,
    iso,
    to_units,
    usdc_amount_expr,
)
from app.dashboard.invoices import invoice_detail
from app.models.agents import Agent, AgentAction
from app.models.disputes import Dispute
from app.models.invoices import Invoice
from app.models.jobs import Job, JobStatus
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.sessions.disputes import serialize_dispute
from app.sessions.jobs import serialize_job
from app.sessions.reviews import REVIEWABLE, serialize_review
from app.sessions.reviews import for_job as review_for_job
from app.sessions.states import JOB_CANCELLABLE

J = JobStatus

JOB_GROUPS: dict[str, frozenset[JobStatus]] = {
    "active": frozenset({J.CREATED, J.AWAITING_PAYMENT, J.IN_PROGRESS, J.DELIVERED}),
    "completed": frozenset({J.ACCEPTED, J.SETTLED, J.RESOLVED}),
    "cancelled": frozenset({J.CANCELLED, J.EXPIRED, J.FAILED}),
    "disputed": frozenset({J.DISPUTED}),
}

STEPS = ("requested", "invoiced", "paid", "in_progress", "delivered", "accepted", "paid_out")
# Payouts to the agent: the last step of a job that went well
_PAYOUT_KINDS = (TransferKind.ESCROW_RELEASE, TransferKind.DISPUTE_RELEASE)
_RAN = frozenset(
    {J.IN_PROGRESS, J.DELIVERED, J.ACCEPTED, J.SETTLED, J.DISPUTED, J.RESOLVED, J.FAILED}
)


def group_of(status: JobStatus) -> str:
    """The status group the job is in (active, completed, cancelled, disputed)."""
    return next((name for name, members in JOB_GROUPS.items() if status in members), "active")


@dataclass(frozen=True)
class JobFilters:
    """The Jobs filters (all optional)."""

    start: date | None = None
    end: date | None = None
    agent_id: uuid.UUID | None = None
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    status: str | None = None


# ── List ──────────────────────────────────────────────────────────────────────


async def paid_amounts(
    db: AsyncSession, job_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, str]]:
    """Each job's paid total `{total, token, chain}` (paid invoices; the first one's chain)."""
    out: dict[uuid.UUID, tuple[Decimal, str, str]] = {}
    if not job_ids:
        return {}
    rows = await db.scalars(
        select(Invoice)
        .where(Invoice.job_id.in_(job_ids), Invoice.paid_at.is_not(None))
        .order_by(Invoice.created_at)
    )
    for invoice in rows:
        amount = to_units(invoice.chain, invoice.token, invoice.total_base)
        total, token, chain = out.get(
            invoice.job_id, (Decimal(0), invoice.token, invoice.chain.value)
        )
        out[invoice.job_id] = (total + amount, token, chain)
    return {
        job_id: {"total": fmt_decimal(total), "token": token, "chain": chain}
        for job_id, (total, token, chain) in out.items()
    }


def duration_sec(job: Job) -> int | None:
    """Delivered − paid (or created, for a job that needed no payment); None while running."""
    start, end = aware(job.paid_at or job.created_at), aware(job.delivered_at)
    if start is None or end is None:
        return None
    return max(int((end - start).total_seconds()), 0)


def job_item(
    job: Job,
    agent: Agent | None,
    action: AgentAction | None,
    amount: dict[str, str] | None,
) -> dict[str, Any]:
    """A row of the jobs list."""
    label = (action.description or "").strip().splitlines()[0] if action else None
    return {
        "id": str(job.id),
        "seq": job.seq,
        "sessionId": str(job.session_id),
        "action": job.action,
        "actionLabel": label or None,
        "agent": agent_summary(agent),
        "status": job.status.value,
        "statusGroup": group_of(job.status),
        "amount": amount,
        "createdAt": iso(job.created_at),
        "paidAt": iso(job.paid_at),
        "deliveredAt": iso(job.delivered_at),
        "deliverDeadline": iso(job.deliver_deadline),
        "completedAt": iso(job.completed_at),
        "durationSec": duration_sec(job),
    }


async def job_items(db: AsyncSession, jobs: list[Job]) -> list[dict[str, Any]]:
    """Rows for these jobs, with their agents, actions and paid amounts."""
    agents = {
        a.id: a
        for a in await db.scalars(select(Agent).where(Agent.id.in_({j.agent_id for j in jobs})))
    }
    action_ids = {j.action_id for j in jobs if j.action_id}
    actions = {
        a.id: a
        for a in (
            await db.scalars(select(AgentAction).where(AgentAction.id.in_(action_ids)))
            if action_ids
            else []
        )
    }
    amounts = await paid_amounts(db, [j.id for j in jobs])
    return [
        job_item(
            j,
            agents.get(j.agent_id),
            actions.get(j.action_id) if j.action_id else None,
            amounts.get(j.id),
        )
        for j in jobs
    ]


def _where(user_id: uuid.UUID, filters: JobFilters) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = [Job.buyer_id == user_id]
    date_window(where, Job.created_at, filters.start, filters.end)
    if filters.agent_id:
        where.append(Job.agent_id == filters.agent_id)
    group = JOB_GROUPS.get(filters.status or "")
    if group is not None:
        where.append(Job.status.in_(group))
    if filters.min_amount is not None or filters.max_amount is not None:
        paid = (
            select(func.sum(usdc_amount_expr(Invoice.chain, Invoice.total_base)))
            .where(Invoice.job_id == Job.id, Invoice.paid_at.is_not(None))
            .correlate(Job)
            .scalar_subquery()
        )
        total = func.coalesce(paid, 0)
        if filters.min_amount is not None:
            where.append(total >= filters.min_amount)
        if filters.max_amount is not None:
            where.append(total <= filters.max_amount)
    return where


async def list_jobs(
    db: AsyncSession, user_id: uuid.UUID, filters: JobFilters, page: Page
) -> dict[str, Any]:
    """`{items, meta: {…, facets: {agents}}}`, newest first."""
    where = _where(user_id, filters)
    total = int(await db.scalar(select(func.count(Job.id)).where(*where)) or 0)
    jobs = list(
        await db.scalars(
            select(Job)
            .where(*where)
            .order_by(Job.created_at.desc(), Job.id)
            .offset(page.offset)
            .limit(page.page_size)
        )
    )
    facets = [
        {"id": str(agent_id), "name": name}
        for agent_id, name in (
            await db.execute(
                select(Agent.id, Agent.name)
                .where(Agent.id.in_(select(Job.agent_id).where(Job.buyer_id == user_id)))
                .order_by(Agent.name)
            )
        ).all()
    ]
    return {
        "items": await job_items(db, jobs),
        "meta": page.meta(total, facets={"agents": facets}),
    }


# ── Detail ────────────────────────────────────────────────────────────────────


def timeline(
    job: Job,
    invoices: list[Invoice],
    dispute: Dispute | None,
    paid_out_at: datetime | None,
) -> list[dict[str, Any]]:
    """The job's steps: done, current, upcoming or skipped; a job that ended early
    keeps the steps it reached and ends with what happened (cancelled, expired,
    failed, disputed, resolved)."""
    status = job.status
    first_invoice = min((i.created_at for i in invoices), default=None)
    # Reached IN_PROGRESS: running or past it, paid (payment starts the work), asked to
    # cancel while running, or failed (only a running job fails).
    started = (
        status in _RAN
        or job.delivered_at is not None
        or job.paid_at is not None
        or job.cancel_requested_at is not None
    )
    reached: dict[str, datetime | None] = {
        "requested": job.created_at,
        "invoiced": first_invoice,
        "paid": job.paid_at,
        "in_progress": job.paid_at,
        "delivered": job.delivered_at,
        "accepted": job.accepted_at,
        "paid_out": paid_out_at,
    }
    done = {
        "requested": True,
        "invoiced": first_invoice is not None,
        "paid": job.paid_at is not None,
        "in_progress": started and status != J.IN_PROGRESS,  # running: the current step
        "delivered": job.delivered_at is not None,
        "accepted": job.accepted_at is not None,
        "paid_out": paid_out_at is not None or status == J.SETTLED,
    }
    # A job that needed no payment skips invoicing and paying once it starts.
    skipped = {"invoiced": not invoices and started, "paid": not invoices and started}

    steps: list[dict[str, Any]] = []
    for step in STEPS:
        if skipped.get(step):
            steps.append({"step": step, "at": None, "state": "skipped"})
        elif done[step]:
            steps.append({"step": step, "at": iso(reached[step]), "state": "done"})
        else:
            steps.append({"step": step, "at": None, "state": "upcoming"})

    ends: list[dict[str, Any]] = []
    if status in (J.CANCELLED, J.EXPIRED, J.FAILED):
        at = job.failed_at if status == J.FAILED else (job.cancelled_at or job.completed_at)
        ends.append({"step": status.value.lower(), "at": iso(at), "state": "done"})
    elif status == J.DISPUTED:
        ends.append(
            {
                "step": "disputed",
                "at": iso(dispute.opened_at if dispute else None),
                "state": "current",
            }
        )
    elif status == J.RESOLVED:
        ends.append(
            {"step": "disputed", "at": iso(dispute.opened_at if dispute else None), "state": "done"}
        )
        ends.append(
            {
                "step": "resolved",
                "at": iso(dispute.resolved_at if dispute else None),
                "state": "done",
            }
        )
    if ends:
        # Keep what was reached; the end replaces the tail.
        last = max((i for i, s in enumerate(steps) if s["state"] == "done"), default=0)
        return steps[: last + 1] + ends

    for s in steps:
        if s["state"] == "upcoming":
            s["state"] = "current"
            s["at"] = iso(reached[s["step"]])
            break
    return steps


async def paid_out_at(db: AsyncSession, job: Job) -> datetime | None:
    """When the agent's payout for the job confirmed, if it has."""
    value: datetime | None = await db.scalar(
        select(func.max(Transfer.confirmed_at)).where(
            Transfer.job_id == job.id,
            Transfer.kind.in_(_PAYOUT_KINDS),
            Transfer.status == TransferStatus.CONFIRMED,
        )
    )
    return value


async def job_detail(db: AsyncSession, job: Job) -> dict[str, Any]:
    """The job with everything the job page shows."""
    agent = await db.get(Agent, job.agent_id)
    invoices = list(
        await db.scalars(
            select(Invoice).where(Invoice.job_id == job.id).order_by(Invoice.created_at)
        )
    )
    dispute: Dispute | None = await db.scalar(
        select(Dispute).where(Dispute.job_id == job.id).order_by(Dispute.opened_at.desc()).limit(1)
    )
    review = await review_for_job(db, job.id)
    payout_at = await paid_out_at(db, job)
    now = datetime.now(UTC)
    accept_deadline = aware(job.accept_deadline)
    item = (await job_items(db, [job]))[0]
    return {
        **serialize_job(job),
        "id": str(job.id),
        "actionLabel": item["actionLabel"],
        "amount": item["amount"],
        "durationSec": item["durationSec"],
        "statusGroup": item["statusGroup"],
        "agent": {
            **(agent_summary(agent) or {}),
            "avgRating": str(agent.avg_rating) if agent and agent.avg_rating is not None else None,
        }
        if agent
        else None,
        "invoices": [await invoice_detail(db, invoice) for invoice in invoices],
        "timeline": timeline(job, invoices, dispute, payout_at),
        "dispute": serialize_dispute(dispute) if dispute else None,
        "review": serialize_review(review) if review else None,
        "canCancel": job.status in JOB_CANCELLABLE and job.cancel_requested_at is None,
        "canAccept": job.status == J.DELIVERED,
        "canDispute": job.status == J.DELIVERED
        and (accept_deadline is None or accept_deadline > now),
        "canReview": job.status in REVIEWABLE and review is None,
    }


__all__ = [
    "JOB_GROUPS",
    "JobFilters",
    "group_of",
    "job_detail",
    "job_item",
    "job_items",
    "list_jobs",
    "timeline",
]
