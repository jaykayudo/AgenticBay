"""Invoices for the user who pays them (Phase 7).

- `GET /invoices`: the Payments page's list with filters (Phase 15, FE-14).
- `GET /invoices/{id}`: one invoice with its deposits, refunds, agent and job.

`POST /invoices/{id}/payment-hint` asks for an immediate look: one indexer sweep
of the invoice's chain, then matching. It is never proof of payment (GAP-ORC-02):
only deposits the indexer stores move an invoice to PAID.

Paying (Phase 8):
- `POST /invoices/{id}/pay`: from the user's platform wallet; the user confirmed in
  the app (actor USER_UI), or an API client (EXTERNAL_API_KEY).
- `GET /invoices/{id}/payment-request?address=`: what an external wallet needs
  (EIP-681, Solana Pay or SEP-7 URI, also the QR payload) for the remaining amount.
- `PUT /invoices/{id}/refund-address`: confirm where a refund goes after a manual
  transfer; a deposit's sender is only a suggestion until confirmed (D-44). A
  refund held for want of an address is sent at once.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.dashboard.common import Page
from app.dashboard.invoices import InvoiceFilters, invoice_detail, list_invoices
from app.indexers.base import DepositWriter
from app.indexers.registry import indexer_for
from app.models.invoices import OPEN_INVOICE_STATUSES, Invoice, RefundAddressSource
from app.models.users import User
from app.payments.connect import is_connected
from app.payments.core.addresses import AddressFormatError
from app.payments.core.enums import Chain
from app.payments.core.money import Money
from app.payments.invoices import deposit_target_of, serialize_invoice
from app.payments.matcher import match_for_invoice
from app.payments.pay import PaymentActor, PaymentAuthorizationService
from app.payments.platform_wallets import WalletError
from app.payments.refunds import RefundService
from app.payments.registry import get_gateway
from app.schemas.dashboard import InvoiceList
from app.schemas.sessions import (
    InvoiceDetailRead,
    InvoiceRead,
    PayInvoiceRead,
    PaymentRequestRead,
)
from app.sessions.errors import SessionError
from app.sessions.service import SessionService

logger = logging.getLogger(__name__)

router = APIRouter(route_class=CommittingRoute, tags=["invoices"])


class PaymentHintRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    tx_hash: str | None = Field(default=None, alias="txHash", max_length=200)


async def _own_invoice(db: AsyncSession, invoice_id: uuid.UUID, user: User | uuid.UUID) -> Invoice:
    user_id = user if isinstance(user, uuid.UUID) else user.id
    invoice = await db.get(Invoice, invoice_id, populate_existing=True)
    if invoice is None or invoice.user_id != user_id:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    return invoice


@router.get("/invoices", response_model=InvoiceList)
async def get_invoices(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
    status_group: Literal["all", "to_pay", "paid", "refunds", "ended"] = Query(
        default="all", alias="status"
    ),
    chain: Chain | None = Query(default=None),
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
    min_amount: Decimal | None = Query(default=None, alias="minAmount", ge=0),
    max_amount: Decimal | None = Query(default=None, alias="maxAmount", ge=0),
    agent_id: uuid.UUID | None = Query(default=None, alias="agentId"),
    job_id: uuid.UUID | None = Query(default=None, alias="jobId"),
    session_id: uuid.UUID | None = Query(default=None, alias="sessionId"),
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The caller's invoices, newest first, each with its agent and job (FE-14).
    `status` is a group: to_pay, paid, refunds, ended or all; amounts in USDC."""
    filters = InvoiceFilters(
        status=None if status_group == "all" else status_group,
        chain=chain.value if chain else None,
        start=start,
        end=end,
        min_amount=min_amount,
        max_amount=max_amount,
        agent_id=agent_id,
        job_id=job_id,
        session_id=session_id,
    )
    return await list_invoices(db, user.id, filters, Page(page, page_size))


@router.get("/invoices/{invoice_id}", response_model=InvoiceDetailRead)
async def get_invoice(
    invoice_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """One of the caller's invoices: status, items, deposit target, deposits."""
    return await invoice_detail(db, await _own_invoice(db, invoice_id, user))


@router.get("/sessions/{session_id}/invoices", response_model=list[InvoiceRead])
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


@router.post("/invoices/{invoice_id}/payment-hint", response_model=InvoiceDetailRead)
async def payment_hint(
    invoice_id: uuid.UUID,
    payload: PaymentHintRequest | None = None,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """ "I paid": sweep the chain and match now. Never proof of payment (GAP-ORC-02)."""
    user_id = user.id  # the rollback below expires `user`
    invoice = await _own_invoice(db, invoice_id, user_id)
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
    return await invoice_detail(db, await _own_invoice(db, invoice_id, user_id))


class RefundAddressRequest(BaseModel):
    address: str = Field(min_length=1, max_length=128)


@router.post("/invoices/{invoice_id}/pay", status_code=202, response_model=PayInvoiceRead)
async def pay_invoice(
    invoice_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Pay what's left from the caller's platform wallet (limits apply; PAID follows)."""
    try:
        result = await PaymentAuthorizationService(db).pay_invoice(
            user, invoice_id, PaymentActor.USER_UI
        )
    except WalletError as exc:
        raise HTTPException(
            status_code=exc.status, detail={"code": exc.code, "message": exc.message}
        ) from exc
    await db.commit()
    return {
        "status": result.status.value,
        "amount": result.amount,
        "token": result.token,
        "transferId": str(result.transfer_id) if result.transfer_id else None,
        "reason": result.reason,
    }


@router.get("/invoices/{invoice_id}/payment-request", response_model=PaymentRequestRead)
async def payment_request(
    invoice_id: uuid.UUID,
    address: str | None = Query(default=None, description="The connected wallet paying"),
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The wallet request (and QR payload) for what's left to pay."""
    invoice = await _own_invoice(db, invoice_id, user)
    if invoice.status not in OPEN_INVOICE_STATUSES or invoice.deposit_target is None:
        raise HTTPException(status_code=409, detail="The invoice isn't open for payment.")
    gateway = get_gateway(invoice.chain)
    remaining = max(int(invoice.total_base) - int(invoice.received_base), 0)
    built = gateway.payment_request(
        deposit_target_of(invoice), Money(remaining, gateway.config.token(invoice.token))
    )
    payer = None
    if address:
        try:
            payer = gateway.addresses.validate(address)
        except AddressFormatError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "invoiceId": str(invoice.id),
        "chain": invoice.chain.value,
        "token": built.token,
        "amount": built.amount,
        "address": built.address,
        "toRef": built.to_ref or None,
        "uri": built.uri,
        "qr": built.uri,
        "extra": built.extra,
        "payer": payer,
        "payerConnected": bool(payer and await is_connected(db, user.id, invoice.chain, payer)),
        "expiresAt": invoice.expires_at,
    }


@router.put("/invoices/{invoice_id}/refund-address", response_model=InvoiceDetailRead)
async def confirm_refund_address(
    invoice_id: uuid.UUID,
    payload: RefundAddressRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Confirm the address refunds of this invoice go to (source CONFIRMED)."""
    invoice = await db.get(Invoice, invoice_id, with_for_update=True, populate_existing=True)
    if invoice is None or invoice.user_id != user.id:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    try:
        address = get_gateway(invoice.chain).addresses.validate(payload.address)
    except AddressFormatError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    invoice.refund_address = address
    invoice.refund_address_source = RefundAddressSource.CONFIRMED
    await db.flush()
    await RefundService(db).resume(invoice)  # a refund held for this address goes now
    await db.commit()
    return await invoice_detail(db, await _own_invoice(db, invoice_id, user))
