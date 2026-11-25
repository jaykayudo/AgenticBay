"""Invoices for the user who pays them (Phase 7).

`POST /invoices/{id}/payment-hint` asks for an immediate look: one indexer sweep
of the invoice's chain, then matching. It is never proof of payment (GAP-ORC-02):
only deposits the indexer stores move an invoice to PAID.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.indexers.base import DepositWriter
from app.indexers.registry import indexer_for
from app.models.deposits import ChainDeposit
from app.models.invoices import Invoice
from app.models.users import User
from app.payments.invoices import money, serialize_invoice
from app.payments.matcher import match_for_invoice
from app.payments.registry import get_gateway
from app.sessions.errors import SessionError
from app.sessions.service import SessionService

logger = logging.getLogger(__name__)

router = APIRouter(tags=["invoices"])


class PaymentHintRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    tx_hash: str | None = Field(default=None, alias="txHash", max_length=200)


def serialize_deposit(deposit: ChainDeposit, invoice: Invoice | None = None) -> dict[str, Any]:
    """A deposit for API responses (amount in the token's units when the invoice is known)."""
    config = get_gateway(deposit.chain).config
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


async def _own_invoice(db: AsyncSession, invoice_id: uuid.UUID, user: User) -> Invoice:
    invoice = await db.get(Invoice, invoice_id, populate_existing=True)
    if invoice is None or invoice.user_id != user.id:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    return invoice


async def invoice_detail(db: AsyncSession, invoice: Invoice) -> dict[str, Any]:
    """The invoice with the deposits that count towards it."""
    deposits = await db.scalars(
        select(ChainDeposit)
        .where(ChainDeposit.invoice_id == invoice.id)
        .order_by(ChainDeposit.block_time)
    )
    return {
        **serialize_invoice(invoice),
        "deposits": [serialize_deposit(d, invoice) for d in deposits],
    }


@router.get("/invoices/{invoice_id}")
async def get_invoice(
    invoice_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """One of the caller's invoices: status, items, deposit target, deposits."""
    return await invoice_detail(db, await _own_invoice(db, invoice_id, user))


@router.get("/sessions/{session_id}/invoices")
async def list_session_invoices(
    session_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """The session's invoices, oldest first."""
    try:
        await SessionService(db).load_for_user(session_id, user.id)
    except SessionError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.message) from exc
    rows = await db.scalars(
        select(Invoice).where(Invoice.session_id == session_id).order_by(Invoice.created_at)
    )
    return [serialize_invoice(i) for i in rows]


@router.post("/invoices/{invoice_id}/payment-hint")
async def payment_hint(
    invoice_id: uuid.UUID,
    payload: PaymentHintRequest | None = None,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """ "I paid": sweep the chain and match now. Never proof of payment (GAP-ORC-02)."""
    invoice = await _own_invoice(db, invoice_id, user)
    chain = invoice.chain
    await db.rollback()  # no transaction held open while the sweep runs
    # The sweep and the matcher commit on their own sessions, on the same database.
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    indexer = indexer_for(chain, factory)
    if indexer is not None:
        try:
            await indexer.sweep(DepositWriter(factory))
        except Exception:
            logger.exception("Payment-hint sweep failed for invoice %s", invoice_id)
    logger.info(
        "Payment hint for invoice %s (tx %s)",
        invoice_id,
        payload.tx_hash if payload else None,
    )
    await match_for_invoice(invoice_id, factory=factory)
    return await invoice_detail(db, await _own_invoice(db, invoice_id, user))
