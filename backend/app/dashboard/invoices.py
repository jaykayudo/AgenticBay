"""Invoices for the Payments page and the job page (FE-14).

- `list_invoices`: the user's invoices with filters (status group, chain, dates,
  amount, agent, job, session), newest first, each with its agent and job.
- `invoice_detail`: one invoice with the deposits that count towards it, the
  refunds sent for it, its agent and its job.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.elements import ColumnElement

from app.dashboard.common import Page, agent_summary, date_window, iso, usdc_amount_expr
from app.models.agents import Agent
from app.models.deposits import ChainDeposit
from app.models.invoices import Invoice, InvoiceStatus
from app.models.jobs import Job
from app.models.transfers import REFUND_KINDS, Transfer, TransferKind
from app.payments.invoices import money, serialize_invoice
from app.payments.registry import chain_config

S = InvoiceStatus

INVOICE_GROUPS: dict[str, frozenset[InvoiceStatus]] = {
    "to_pay": frozenset({S.PENDING, S.PARTIALLY_PAID}),
    "paid": frozenset({S.PAID, S.RELEASING, S.DISBURSED}),
    "refunds": frozenset({S.REFUNDING, S.REFUNDED, S.REFUND_HELD, S.REFUND_UNCLAIMED}),
    "ended": frozenset({S.EXPIRED, S.CANCELLED}),
}

# Refunds of an invoice that go back to the payer
INVOICE_REFUND_KINDS = frozenset(REFUND_KINDS | {TransferKind.REFUND_RESOLVED})


@dataclass(frozen=True)
class InvoiceFilters:
    """The Payments filters (all optional)."""

    status: str | None = None
    chain: str | None = None
    start: date | None = None
    end: date | None = None
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    agent_id: uuid.UUID | None = None
    job_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None


def serialize_deposit(deposit: ChainDeposit, invoice: Invoice | None = None) -> dict[str, Any]:
    """A deposit for API responses (amount in the token's units when the invoice is known)."""
    config = chain_config(deposit.chain)
    return {
        "id": str(deposit.id),
        "chain": deposit.chain.value,
        "token": deposit.token,
        "txHash": deposit.tx_hash,
        "eventIndex": deposit.event_index,
        "explorerUrl": config.explorer_url(deposit.tx_hash),
        "fromAddress": deposit.from_address,
        "toAddress": deposit.to_address,
        "toRef": deposit.to_ref,
        "amount": money(invoice, deposit.amount_base) if invoice else None,
        "amountBase": str(int(deposit.amount_base)),
        "confirmation": deposit.confirmation.value,
        "matchStatus": deposit.match_status.value,
        "blockTime": deposit.block_time,
        "observedAt": deposit.observed_at,
        "invoiceId": str(deposit.invoice_id) if deposit.invoice_id else None,
    }


def serialize_refund(transfer: Transfer, invoice: Invoice) -> dict[str, Any]:
    """A refund sent for the invoice."""
    return {
        "id": str(transfer.id),
        "kind": transfer.kind.value,
        "amount": money(invoice, transfer.amount_base),
        "status": transfer.status.value,
        "toAddress": transfer.to_address,
        "txHash": transfer.tx_hash,
        "explorerUrl": chain_config(transfer.chain).explorer_url(transfer.tx_hash or ""),
        "at": iso(transfer.confirmed_at or transfer.created_at),
    }


def job_summary(job: Job | None) -> dict[str, Any] | None:
    """`{id, seq, action, status}` or None."""
    if job is None:
        return None
    return {"id": str(job.id), "seq": job.seq, "action": job.action, "status": job.status.value}


async def invoice_detail(db: AsyncSession, invoice: Invoice) -> dict[str, Any]:
    """The invoice with its deposits, refunds, agent and job."""
    deposits = list(
        await db.scalars(
            select(ChainDeposit)
            .where(ChainDeposit.invoice_id == invoice.id)
            .order_by(ChainDeposit.block_time)
        )
    )
    refunds = list(
        await db.scalars(
            select(Transfer)
            .where(Transfer.invoice_id == invoice.id, Transfer.kind.in_(INVOICE_REFUND_KINDS))
            .order_by(Transfer.created_at)
        )
    )
    agent = await db.get(Agent, invoice.agent_id)
    job = await db.get(Job, invoice.job_id)
    return {
        **serialize_invoice(invoice),
        "refundAddressSource": invoice.refund_address_source.value
        if invoice.refund_address_source
        else None,
        "payerKind": invoice.payer_kind.value if invoice.payer_kind else None,
        # Pre-fill for the confirmation; never used until the user confirms it (D-44)
        "refundAddressSuggestion": None
        if invoice.refund_address
        else next((d.from_address for d in deposits), None),
        "deposits": [{**serialize_deposit(d, invoice), "at": iso(d.block_time)} for d in deposits],
        "refunds": [serialize_refund(t, invoice) for t in refunds],
        "agent": agent_summary(agent),
        "job": job_summary(job),
    }


def _where(user_id: uuid.UUID, filters: InvoiceFilters) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = [Invoice.user_id == user_id]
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
    if filters.agent_id:
        where.append(Invoice.agent_id == filters.agent_id)
    if filters.job_id:
        where.append(Invoice.job_id == filters.job_id)
    if filters.session_id:
        where.append(Invoice.session_id == filters.session_id)
    return where


async def list_invoices(
    db: AsyncSession, user_id: uuid.UUID, filters: InvoiceFilters, page: Page
) -> dict[str, Any]:
    """`{items, meta}`: the user's invoices, newest first."""
    where = _where(user_id, filters)
    total = int(await db.scalar(select(func.count(Invoice.id)).where(*where)) or 0)
    rows = list(
        await db.scalars(
            select(Invoice)
            .where(*where)
            .options(selectinload(Invoice.items), selectinload(Invoice.deposit_target))
            .order_by(Invoice.created_at.desc(), Invoice.id)
            .offset(page.offset)
            .limit(page.page_size)
        )
    )
    agents = {
        a.id: a
        for a in await db.scalars(select(Agent).where(Agent.id.in_({r.agent_id for r in rows})))
    }
    jobs = {
        j.id: j for j in await db.scalars(select(Job).where(Job.id.in_({r.job_id for r in rows})))
    }
    items = [
        {
            **serialize_invoice(row),
            "agent": agent_summary(agents.get(row.agent_id)),
            "job": job_summary(jobs.get(row.job_id)),
        }
        for row in rows
    ]
    return {"items": items, "meta": page.meta(total)}


__all__ = [
    "INVOICE_GROUPS",
    "INVOICE_REFUND_KINDS",
    "InvoiceFilters",
    "invoice_detail",
    "job_summary",
    "list_invoices",
    "serialize_deposit",
    "serialize_refund",
]
