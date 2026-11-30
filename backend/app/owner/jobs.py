"""Jobs of the owner's agents (FE-25, FE-26).

What the owner sees (D-123): the action, a client pseudonym, what *their agent* did
(progress, deliverable, spend report), the money and the timeline; that inputs were
requested (the agent's own message and field titles) and when they were answered.
Never: the job's arguments, answered values, the user's identity, session ids or the
transcript. `FORBIDDEN_KEYS` lists what tests check is absent.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.dashboard.common import (
    Page,
    agent_summary,
    date_window,
    fmt_units,
    iso,
    to_units,
    usdc_amount_expr,
)
from app.dashboard.jobs import JOB_GROUPS, group_of, paid_out_at, timeline
from app.models.agents import Agent
from app.models.disputes import ACTIVE_DISPUTE_STATUSES, Dispute
from app.models.invoices import Invoice, InvoiceItemKind, InvoiceStatus
from app.models.jobs import Job
from app.models.reviews import Review
from app.models.sessions import MessageDirection, SessionInputRequest, SessionMessage
from app.models.transfers import Transfer, TransferKind
from app.owner.scope import OwnerNotFoundError, client_pseudonym, owned_agent_ids
from app.payments.invoices import principal_base
from app.payments.registry import chain_config

# Keys an owner response must never contain (D-123)
FORBIDDEN_KEYS = frozenset(
    {"arguments", "values", "prefill", "valuesRedacted", "sessionId", "userId", "buyerId", "email"}
)
SERVICE_PAYOUT_KINDS = (TransferKind.ESCROW_RELEASE, TransferKind.DISPUTE_RELEASE)
PAID_STATUSES = frozenset({InvoiceStatus.PAID, InvoiceStatus.RELEASING, InvoiceStatus.DISBURSED})


@dataclass(frozen=True)
class OwnerJobFilters:
    """The owner Jobs filters (all optional)."""

    agent_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    status: str | None = None
    start: date | None = None
    end: date | None = None


def expected_payout_base(invoice: Invoice) -> int:
    """What the agent gets from the invoice's service fee: S − platform fee − network fee."""
    return sum(
        int(i.amount_base) - int(i.platform_fee_base) - int(i.network_fee_base)
        for i in invoice.items
        if i.kind == InvoiceItemKind.SERVICE_FEE
    )


def payout_of(invoice: Invoice | None, transfer: Transfer | None) -> dict[str, Any] | None:
    """`{amount, token, chain, status}`: the payout sent (or held), else what's in escrow."""
    if transfer is not None:
        return {
            "amount": fmt_units(transfer.chain, transfer.token, transfer.amount_base),
            "token": transfer.token,
            "chain": transfer.chain.value,
            "status": transfer.status.value,
        }
    if invoice is not None and invoice.status in (InvoiceStatus.PAID, InvoiceStatus.RELEASING):
        return {
            "amount": fmt_units(invoice.chain, invoice.token, expected_payout_base(invoice)),
            "token": invoice.token,
            "chain": invoice.chain.value,
            "status": "IN_ESCROW",
        }
    return None


def _where(owner_id: uuid.UUID, filters: OwnerJobFilters) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = [Job.agent_id.in_(owned_agent_ids(owner_id))]
    if filters.agent_id:
        where.append(Job.agent_id == filters.agent_id)
    if filters.session_id:
        where.append(Job.session_id == filters.session_id)
    group = JOB_GROUPS.get(filters.status or "")
    if group is not None:
        where.append(Job.status.in_(group))
    date_window(where, Job.created_at, filters.start, filters.end)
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


async def _latest_invoices(db: AsyncSession, job_ids: list[uuid.UUID]) -> dict[uuid.UUID, Invoice]:
    """Each job's paid invoice, else its newest one."""
    out: dict[uuid.UUID, Invoice] = {}
    if not job_ids:
        return out
    for invoice in await db.scalars(
        select(Invoice).where(Invoice.job_id.in_(job_ids)).order_by(Invoice.created_at)
    ):
        current = out.get(invoice.job_id)
        if current is None or current.paid_at is None or invoice.paid_at is not None:
            out[invoice.job_id] = invoice
    return out


async def _payout_transfers(
    db: AsyncSession, job_ids: list[uuid.UUID]
) -> dict[uuid.UUID, Transfer]:
    out: dict[uuid.UUID, Transfer] = {}
    if not job_ids:
        return out
    rows = await db.execute(
        select(Transfer, Invoice.job_id)
        .join(Invoice, Invoice.id == Transfer.invoice_id)
        .where(Invoice.job_id.in_(job_ids), Transfer.kind.in_(SERVICE_PAYOUT_KINDS))
        .order_by(Transfer.created_at)
    )
    for transfer, job_id in rows.all():
        out[job_id] = transfer
    return out


async def owner_job_items(db: AsyncSession, jobs: list[Job]) -> list[dict[str, Any]]:
    """Rows of the owner Jobs list."""
    ids = [j.id for j in jobs]
    agents = {
        a.id: a
        for a in await db.scalars(select(Agent).where(Agent.id.in_({j.agent_id for j in jobs})))
    }
    invoices = await _latest_invoices(db, ids)
    payouts = await _payout_transfers(db, ids)
    items = []
    for job in jobs:
        invoice = invoices.get(job.id)
        amount = (
            {
                "total": fmt_units(invoice.chain, invoice.token, invoice.total_base),
                "token": invoice.token,
                "chain": invoice.chain.value,
            }
            if invoice is not None and invoice.paid_at is not None
            else None
        )
        items.append(
            {
                "id": str(job.id),
                "seq": job.seq,
                "agent": agent_summary(agents.get(job.agent_id)),
                "action": job.action,
                "client": client_pseudonym(job.buyer_id, job.agent_id),
                "status": job.status.value,
                "statusGroup": group_of(job.status),
                "amount": amount,
                "payout": payout_of(invoice, payouts.get(job.id)),
                "createdAt": iso(job.created_at),
                "deliveredAt": iso(job.delivered_at),
                "completedAt": iso(job.completed_at),
            }
        )
    return items


async def list_owner_jobs(
    db: AsyncSession, owner_id: uuid.UUID, filters: OwnerJobFilters, page: Page
) -> dict[str, Any]:
    """`{items, meta: {…, facets: {agents}}}` newest first, the owner's agents only."""
    where = _where(owner_id, filters)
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
                select(Agent.id, Agent.name).where(Agent.owner_id == owner_id).order_by(Agent.name)
            )
        ).all()
    ]
    return {
        "items": await owner_job_items(db, jobs),
        "meta": page.meta(total, facets={"agents": facets}),
    }


async def owned_job(db: AsyncSession, job_id: uuid.UUID, owner_id: uuid.UUID) -> Job:
    """A job of one of the owner's agents, or OwnerNotFoundError."""
    job: Job | None = await db.scalar(
        select(Job).where(Job.id == job_id, Job.agent_id.in_(owned_agent_ids(owner_id)))
    )
    if job is None:
        raise OwnerNotFoundError("Job not found.")
    return job


def _field_titles(schema: dict[str, Any]) -> list[str]:
    properties = schema.get("properties") or {}
    return [
        str((spec or {}).get("title") or name)
        for name, spec in properties.items()
        if isinstance(spec, dict) or spec is None
    ]


async def owner_job_detail(db: AsyncSession, job: Job) -> dict[str, Any]:
    """Everything the owner's job page shows, and nothing the user sent (D-123)."""
    agent = await db.get(Agent, job.agent_id)
    invoices = list(
        await db.scalars(
            select(Invoice).where(Invoice.job_id == job.id).order_by(Invoice.created_at)
        )
    )
    invoice = next((i for i in reversed(invoices) if i.paid_at is not None), None) or (
        invoices[-1] if invoices else None
    )
    about_job: ColumnElement[bool] = Transfer.job_id == job.id
    if invoices:
        about_job = about_job | Transfer.invoice_id.in_([i.id for i in invoices])
    transfers = list(
        await db.scalars(select(Transfer).where(about_job).order_by(Transfer.created_at))
    )
    payout_transfer = next((t for t in reversed(transfers) if t.kind in SERVICE_PAYOUT_KINDS), None)
    dispute: Dispute | None = await db.scalar(
        select(Dispute).where(Dispute.job_id == job.id).order_by(Dispute.opened_at.desc()).limit(1)
    )
    review: Review | None = await db.scalar(select(Review).where(Review.job_id == job.id))
    inputs = list(
        await db.scalars(
            select(SessionInputRequest)
            .where(SessionInputRequest.job_id == job.id)
            .order_by(SessionInputRequest.created_at)
        )
    )
    progress_rows = list(
        await db.scalars(
            select(SessionMessage)
            .where(
                SessionMessage.job_id == job.id,
                SessionMessage.direction == MessageDirection.ORC_TO_UA,
                SessionMessage.type == "SERVICE_AGENT",
            )
            .order_by(SessionMessage.seq)
        )
    )
    progress = []
    for row in progress_rows:
        data = (row.payload or {}).get("data") or {}
        if "data" in data:
            continue  # the agent's generic output to the user, not a progress line
        value = data.get("progress")
        progress.append(
            {
                "message": str(data.get("message") or "")[:2000],
                "progress": value if isinstance(value, (int, float)) else None,
                "at": iso(row.created_at),
            }
        )

    def explorer(transfer: Transfer) -> str | None:
        return chain_config(transfer.chain).explorer_url(transfer.tx_hash or "") or None

    invoice_view = None
    if invoice is not None:
        service = sum(
            int(i.amount_base) for i in invoice.items if i.kind == InvoiceItemKind.SERVICE_FEE
        )
        invoice_view = {
            "id": str(invoice.id),
            "chain": invoice.chain.value,
            "token": invoice.token,
            "status": invoice.status.value,
            "serviceFee": fmt_units(invoice.chain, invoice.token, service),
            "platformFee": fmt_units(invoice.chain, invoice.token, invoice.platform_fee_base),
            "networkFee": fmt_units(invoice.chain, invoice.token, invoice.network_fee_base),
            "principal": fmt_units(invoice.chain, invoice.token, principal_base(invoice)),
            "total": fmt_units(invoice.chain, invoice.token, invoice.total_base),
            "payout": fmt_units(invoice.chain, invoice.token, expected_payout_base(invoice)),
            "paidAt": iso(invoice.paid_at),
        }
    dispute_view = None
    if dispute is not None:
        dispute_view = {
            "id": str(dispute.id),
            "reason": dispute.reason.value,
            "description": dispute.description,
            "status": dispute.status.value,
            "agentResponse": dispute.agent_response,
            "agentRespondedAt": iso(dispute.agent_responded_at),
            "outcome": dispute.outcome.value if dispute.outcome else None,
            "agentAmount": fmt_units(invoice.chain, invoice.token, dispute.agent_amount_base)
            if invoice is not None and dispute.agent_amount_base is not None
            else None,
            "userAmount": fmt_units(invoice.chain, invoice.token, dispute.user_amount_base)
            if invoice is not None and dispute.user_amount_base is not None
            else None,
            "resolutionNote": dispute.resolution_note,
            "openedAt": iso(dispute.opened_at),
            "resolvedAt": iso(dispute.resolved_at),
            "canRespond": dispute.status in ACTIVE_DISPUTE_STATUSES
            and dispute.agent_response is None,
        }
    return {
        "id": str(job.id),
        "seq": job.seq,
        "agent": agent_summary(agent),
        "action": job.action,
        "client": client_pseudonym(job.buyer_id, job.agent_id),
        "status": job.status.value,
        "statusGroup": group_of(job.status),
        "timeline": timeline(job, invoices, dispute, await paid_out_at(db, job)),
        "createdAt": iso(job.created_at),
        "paidAt": iso(job.paid_at),
        "deliverDeadline": iso(job.deliver_deadline),
        "deliveredAt": iso(job.delivered_at),
        "acceptDeadline": iso(job.accept_deadline),
        "acceptedAt": iso(job.accepted_at),
        "completedAt": iso(job.completed_at),
        "cancelReason": job.cancel_reason,
        "cancelOutcome": job.cancel_outcome,
        "failureReason": job.failure_reason,
        "inputs": [
            {
                "requestId": r.request_id,
                "message": r.message,
                "fields": _field_titles(r.schema or {}),
                "status": r.status.value,
                "requestedAt": iso(r.created_at),
                "answeredAt": iso(r.answered_at),
            }
            for r in inputs
        ],
        "progress": progress,
        "deliverable": job.service_response,
        "spendReport": job.spend_report,
        "principalReleases": [
            {
                "amount": fmt_units(t.chain, t.token, t.amount_base),
                "token": t.token,
                "status": t.status.value,
                "txHash": t.tx_hash,
                "explorerUrl": explorer(t),
                "at": iso(t.confirmed_at or t.created_at),
            }
            for t in transfers
            if t.kind == TransferKind.PRINCIPAL_RELEASE
        ],
        "invoice": invoice_view,
        "payoutTransfer": {
            "amount": fmt_units(
                payout_transfer.chain, payout_transfer.token, payout_transfer.amount_base
            ),
            "token": payout_transfer.token,
            "status": payout_transfer.status.value,
            "toAddress": payout_transfer.to_address,
            "txHash": payout_transfer.tx_hash,
            "explorerUrl": explorer(payout_transfer),
            "holdReason": payout_transfer.hold_reason,
            "at": iso(payout_transfer.confirmed_at or payout_transfer.created_at),
        }
        if payout_transfer is not None
        else None,
        "dispute": dispute_view,
        "review": {
            "rating": review.rating,
            "comment": review.body,
            "createdAt": iso(review.created_at),
        }
        if review is not None
        else None,
    }


def earned(transfers: list[Transfer]) -> Decimal:
    """Confirmed payouts, in whole USDC."""
    return sum((to_units(t.chain, t.token, t.amount_base) for t in transfers), start=Decimal(0))


__all__ = [
    "FORBIDDEN_KEYS",
    "PAID_STATUSES",
    "SERVICE_PAYOUT_KINDS",
    "OwnerJobFilters",
    "earned",
    "expected_payout_base",
    "list_owner_jobs",
    "owned_job",
    "owner_job_detail",
    "owner_job_items",
    "payout_of",
]
