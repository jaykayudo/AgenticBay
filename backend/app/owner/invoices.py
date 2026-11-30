"""Invoices for the owner's agents (FE-27): what each job was billed and where the
money went (escrow, the payout, the platform's fee, refunds to the client).

The client is a pseudonym; refunds show only their amount and status (not where
they went), and the escrow address is masked (D-123).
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

from app.dashboard.common import Page, agent_summary, date_window, fmt_units, iso, usdc_amount_expr
from app.dashboard.invoices import INVOICE_GROUPS, INVOICE_REFUND_KINDS
from app.models.agents import Agent
from app.models.invoices import Invoice, InvoiceItemKind
from app.models.jobs import Job
from app.models.transfers import Transfer, TransferKind
from app.owner.jobs import SERVICE_PAYOUT_KINDS, payout_of
from app.owner.scope import OwnerNotFoundError, client_pseudonym, owned_agent_ids
from app.payments.invoices import principal_base
from app.payments.registry import chain_config

# The legs an owner sees: the agent's payouts and the platform's share
LEG_KINDS = (
    TransferKind.ESCROW_RELEASE,
    TransferKind.DISPUTE_RELEASE,
    TransferKind.PRINCIPAL_RELEASE,
    TransferKind.PLATFORM_FEE,
)


@dataclass(frozen=True)
class OwnerInvoiceFilters:
    """The owner Invoices filters (all optional)."""

    agent_id: uuid.UUID | None = None
    job_id: uuid.UUID | None = None
    status: str | None = None
    chain: str | None = None
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    start: date | None = None
    end: date | None = None


def mask(address: str | None) -> str | None:
    """`0x52908…9EE7`: enough to recognise, not to copy."""
    if not address:
        return None
    return address if len(address) <= 12 else f"{address[:6]}…{address[-4:]}"


def _where(owner_id: uuid.UUID, filters: OwnerInvoiceFilters) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = [Invoice.agent_id.in_(owned_agent_ids(owner_id))]
    if filters.agent_id:
        where.append(Invoice.agent_id == filters.agent_id)
    if filters.job_id:
        where.append(Invoice.job_id == filters.job_id)
    group = INVOICE_GROUPS.get(filters.status or "")
    if group is not None:
        where.append(Invoice.status.in_(group))
    if filters.chain:
        where.append(Invoice.chain == filters.chain)
    date_window(where, Invoice.created_at, filters.start, filters.end)
    amount = usdc_amount_expr(Invoice.chain, Invoice.total_base)
    if filters.min_amount is not None:
        where.append(amount >= filters.min_amount)
    if filters.max_amount is not None:
        where.append(amount <= filters.max_amount)
    return where


async def _context(
    db: AsyncSession, invoices: list[Invoice]
) -> tuple[dict[uuid.UUID, Agent], dict[uuid.UUID, Job], dict[uuid.UUID, list[Transfer]]]:
    agents = {
        a.id: a
        for a in await db.scalars(select(Agent).where(Agent.id.in_({i.agent_id for i in invoices})))
    }
    jobs = {
        j.id: j
        for j in await db.scalars(select(Job).where(Job.id.in_({i.job_id for i in invoices})))
    }
    transfers: dict[uuid.UUID, list[Transfer]] = {}
    if invoices:
        for t in await db.scalars(
            select(Transfer)
            .where(Transfer.invoice_id.in_([i.id for i in invoices]))
            .order_by(Transfer.created_at)
        ):
            assert t.invoice_id is not None
            transfers.setdefault(t.invoice_id, []).append(t)
    return agents, jobs, transfers


def _item(
    invoice: Invoice, agent: Agent | None, job: Job | None, transfers: list[Transfer]
) -> dict[str, Any]:
    payout = next((t for t in reversed(transfers) if t.kind in SERVICE_PAYOUT_KINDS), None)
    return {
        "id": str(invoice.id),
        "job": {
            "id": str(job.id),
            "seq": job.seq,
            "action": job.action,
            "status": job.status.value,
        }
        if job
        else None,
        "agent": agent_summary(agent),
        "client": client_pseudonym(invoice.user_id, invoice.agent_id),
        "chain": invoice.chain.value,
        "token": invoice.token,
        "status": invoice.status.value,
        "total": fmt_units(invoice.chain, invoice.token, invoice.total_base),
        "payout": payout_of(invoice, payout),
        "createdAt": iso(invoice.created_at),
        "paidAt": iso(invoice.paid_at),
    }


async def list_owner_invoices(
    db: AsyncSession, owner_id: uuid.UUID, filters: OwnerInvoiceFilters, page: Page
) -> dict[str, Any]:
    """`{items, meta}`: invoices of the owner's agents, newest first."""
    where = _where(owner_id, filters)
    total = int(await db.scalar(select(func.count(Invoice.id)).where(*where)) or 0)
    rows = list(
        await db.scalars(
            select(Invoice)
            .where(*where)
            .order_by(Invoice.created_at.desc(), Invoice.id)
            .offset(page.offset)
            .limit(page.page_size)
        )
    )
    agents, jobs, transfers = await _context(db, rows)
    return {
        "items": [
            _item(i, agents.get(i.agent_id), jobs.get(i.job_id), transfers.get(i.id, []))
            for i in rows
        ],
        "meta": page.meta(total),
    }


async def owned_invoice(db: AsyncSession, invoice_id: uuid.UUID, owner_id: uuid.UUID) -> Invoice:
    """An invoice of one of the owner's agents, or OwnerNotFoundError."""
    invoice: Invoice | None = await db.scalar(
        select(Invoice).where(
            Invoice.id == invoice_id, Invoice.agent_id.in_(owned_agent_ids(owner_id))
        )
    )
    if invoice is None:
        raise OwnerNotFoundError("Invoice not found.")
    return invoice


async def owner_invoice_detail(db: AsyncSession, invoice: Invoice) -> dict[str, Any]:
    """The invoice's lines, fees, escrow, the payout and fee legs, refunds (amounts)."""
    agents, jobs, transfers = await _context(db, [invoice])
    rows = transfers.get(invoice.id, [])

    def money(base: int | Decimal) -> str:
        return fmt_units(invoice.chain, invoice.token, base)

    config = chain_config(invoice.chain)
    service = sum(
        int(i.amount_base) for i in invoice.items if i.kind == InvoiceItemKind.SERVICE_FEE
    )
    return {
        **_item(invoice, agents.get(invoice.agent_id), jobs.get(invoice.job_id), rows),
        "items": [
            {
                "kind": item.kind.value,
                "amount": money(item.amount_base),
                "platformFee": money(item.platform_fee_base),
                "networkFee": money(item.network_fee_base),
                "releasePolicy": item.release_policy.value,
            }
            for item in invoice.items
        ],
        "serviceFee": money(service),
        "platformFee": money(invoice.platform_fee_base),
        "networkFee": money(invoice.network_fee_base),
        "principal": money(principal_base(invoice)),
        "received": money(invoice.received_base),
        "escrowAddress": mask(invoice.deposit_target.address if invoice.deposit_target else None),
        "legs": [
            {
                "kind": t.kind.value,
                "amount": money(t.amount_base),
                "status": t.status.value,
                "txHash": t.tx_hash,
                "explorerUrl": config.explorer_url(t.tx_hash or "") or None,
                "holdReason": t.hold_reason,
                "at": iso(t.confirmed_at or t.created_at),
            }
            for t in rows
            if t.kind in LEG_KINDS
        ],
        "refunds": [
            {"amount": money(t.amount_base), "status": t.status.value, "at": iso(t.created_at)}
            for t in rows
            if t.kind in INVOICE_REFUND_KINDS
        ],
        "expiresAt": iso(invoice.expires_at),
    }


__all__ = [
    "LEG_KINDS",
    "OwnerInvoiceFilters",
    "list_owner_invoices",
    "mask",
    "owned_invoice",
    "owner_invoice_detail",
]
