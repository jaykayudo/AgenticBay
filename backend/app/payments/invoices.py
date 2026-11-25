"""Invoices on the chain layer (D-16, GAP-PAY-11).

`InvoiceService.create` writes, in the caller's one database transaction: the
invoice and its items (with the fee rate, platform fee and network fee
snapshotted), the escrow allocation (a locked pooled address or the next muxed
id), the deposit target, and the `invoice.created` outbox event. Provider calls
(watching the address, Phase 11) happen after commit, from that event.

Payment state is never read from anywhere but `chain_deposits` and the ledger:
`app.payments.matcher` moves invoices to PARTIALLY_PAID and PAID.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.platform_settings import (
    FEES_PLATFORM_FEE_BPS,
    INVOICE_MIN_AMOUNT,
    INVOICES_EXPIRY_MINUTES,
    platform_settings,
)
from app.core.transitions import StateMachine, transition
from app.models.agents import Agent
from app.models.invoices import (
    OPEN_INVOICE_STATUSES,
    Invoice,
    InvoiceDepositTarget,
    InvoiceItem,
    InvoiceItemKind,
    InvoiceStatus,
    ReleasePolicy,
)
from app.models.jobs import Job
from app.notifications.sender import NotificationSender, session_url
from app.outbox import OutboxWriter
from app.payments.core.enums import Chain
from app.payments.core.money import Money, MoneyError, format_amount, parse_amount
from app.payments.core.tokens import TokenRef
from app.payments.core.types import DepositTarget, PaymentRequest
from app.payments.network_fees import network_fee_base
from app.payments.registry import chain_config, get_gateway
from app.sessions.errors import SessionError

logger = logging.getLogger(__name__)

INVOICE_CREATED = "invoice.created"
INVOICE_PAID = "invoice.paid"
REFUND_REQUESTED = "refund.requested"

IS = InvoiceStatus
INVOICE_MACHINE: StateMachine[InvoiceStatus] = StateMachine(
    "invoice",
    {
        IS.PENDING: {IS.PARTIALLY_PAID, IS.PAID, IS.EXPIRED, IS.CANCELLED},
        IS.PARTIALLY_PAID: {IS.PAID, IS.EXPIRED},
        IS.PAID: {IS.RELEASING, IS.REFUNDING},
        # An expired partial payment is refunded as a whole (Phase 9)
        IS.EXPIRED: {IS.REFUNDING},
        IS.RELEASING: {IS.DISBURSED},
        IS.REFUNDING: {IS.REFUNDED, IS.REFUND_HELD},
        IS.REFUND_HELD: {IS.REFUNDING, IS.REFUND_UNCLAIMED},
        IS.REFUND_UNCLAIMED: {IS.REFUNDED},
    },
)


class InvoiceError(SessionError):
    """The payment request can't become an invoice; `code` goes to the agent."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ItemRequest:
    """One line the agent asked for: kind, amount as a decimal string, token symbol."""

    kind: InvoiceItemKind
    amount: str
    token: str


@dataclass(frozen=True)
class CreatedInvoice:
    """A new invoice, where to pay it, and the wallet payment request."""

    invoice: Invoice
    target: DepositTarget
    request: PaymentRequest


def token_for(chain: Chain, symbol: str) -> TokenRef:
    """The chain's payment token with this symbol (USDC only, D-05)."""
    config = get_gateway(chain).config
    if symbol.upper() != config.usdc.symbol.value:
        raise InvoiceError("TOKEN_NOT_ACCEPTED", f"Invoices on {chain} are paid in USDC only.")
    return config.usdc


def parse_item_amount(amount: str, token: TokenRef) -> int:
    """A decimal string in the token's units → base units (INVALID_AMOUNT otherwise)."""
    try:
        money = parse_amount(amount, token)
    except MoneyError as exc:
        raise InvoiceError("INVALID_AMOUNT", f"Invalid amount {amount!r}: {exc}") from exc
    if money.amount_base <= 0:
        raise InvoiceError("INVALID_AMOUNT", "An invoice item needs a positive amount.")
    return money.amount_base


def deposit_target_of(invoice: Invoice) -> DepositTarget:
    """The invoice's deposit target as the chain layer sees it."""
    row = invoice.deposit_target
    assert row is not None
    return DepositTarget(invoice.chain, row.address, row.to_ref or "", row.escrow_wallet_id)


def money(invoice: Invoice, amount_base: int | Decimal) -> str:
    """Base units of the invoice's token as a decimal string."""
    token = get_gateway(invoice.chain).config.token(invoice.token)
    return format_amount(Money(int(amount_base), token))


class InvoiceService:
    """Issuing, replacing, cancelling and expiring invoices, in the caller's transaction."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(
        self,
        job: Job,
        *,
        chain: Chain,
        items: list[ItemRequest],
        action: str | None,
        description: str | None,
        breakdown: dict[str, Any] | None = None,
    ) -> CreatedInvoice:
        """Issue the invoice and its deposit target (one transaction, GAP-PAY-11)."""
        if not items:
            raise InvoiceError("INVALID_AMOUNT", "A payment request needs at least one item.")
        if any(item.kind == InvoiceItemKind.PRINCIPAL for item in items):
            raise InvoiceError(
                "FUNDING_NOT_SUPPORTED", "Principal (funded services) isn't supported yet."
            )
        gateway = get_gateway(chain)
        token = token_for(chain, items[0].token)
        amounts = []
        for item in items:
            token_for(chain, item.token)
            amounts.append(parse_item_amount(item.amount, token))
        total = sum(amounts)

        minimum = (
            (await platform_settings.get(self.db, INVOICE_MIN_AMOUNT))
            .get(chain.value, {})
            .get(token.symbol.value)
        )
        if minimum is not None and total < int(minimum):
            raise InvoiceError(
                "AMOUNT_TOO_SMALL",
                f"The smallest invoice on {chain} is "
                f"{format_amount(Money(int(minimum), token))} {token.symbol.value}.",
            )
        bps = await platform_settings.get(self.db, FEES_PLATFORM_FEE_BPS)
        network_fee = await network_fee_base(self.db, chain, token.symbol.value)

        now = datetime.now(UTC)
        expiry = await platform_settings.get(self.db, INVOICES_EXPIRY_MINUTES)
        invoice = Invoice(
            id=uuid.uuid4(),
            job_id=job.id,
            session_id=job.session_id,
            user_id=job.buyer_id,
            agent_id=job.agent_id,
            chain=chain,
            token=token.symbol.value,
            status=InvoiceStatus.PENDING,
            action=action,
            description=description,
            breakdown=breakdown,
            total_base=Decimal(total),
            received_base=Decimal(0),
            expires_at=now + timedelta(minutes=expiry),
            created_at=now,
            updated_at=now,
        )
        self.db.add(invoice)
        await self.db.flush()
        for index, (item, amount) in enumerate(zip(items, amounts, strict=True)):
            platform_fee = amount * bps // 10_000
            item_network_fee = network_fee if index == 0 else 0  # one release per invoice
            if amount - platform_fee - item_network_fee <= 0:
                raise InvoiceError(
                    "AMOUNT_TOO_SMALL",
                    "The amount doesn't cover the platform and network fees.",
                )
            self.db.add(
                InvoiceItem(
                    id=uuid.uuid4(),
                    invoice_id=invoice.id,
                    kind=item.kind,
                    amount_base=Decimal(amount),
                    fee_rate_bps=bps,
                    platform_fee_base=Decimal(platform_fee),
                    network_fee_base=Decimal(item_network_fee),
                    release_policy=ReleasePolicy.ON_ACCEPTANCE,
                )
            )
        target = await gateway.escrow.allocate(self.db, invoice.id)
        self.db.add(
            InvoiceDepositTarget(
                id=uuid.uuid4(),
                invoice_id=invoice.id,
                escrow_wallet_id=target.escrow_wallet_id,
                address=target.address,
                to_ref=target.to_ref or None,
            )
        )
        await self.db.flush()
        await self.db.refresh(invoice, ["items", "deposit_target"])
        OutboxWriter.add(
            self.db,
            INVOICE_CREATED,
            aggregate_type="invoice",
            aggregate_id=invoice.id,
            payload={
                "invoice_id": str(invoice.id),
                "chain": chain.value,
                "address": target.address,
                "to_ref": target.to_ref,
            },
        )
        await self._notify_user("invoice_generated", invoice, job)
        request = gateway.payment_request(target, Money(total, token))
        return CreatedInvoice(invoice, target, request)

    async def open_for_job(self, job_id: uuid.UUID) -> list[Invoice]:
        """The job's invoices that can still be paid."""
        return list(
            await self.db.scalars(
                select(Invoice)
                .where(Invoice.job_id == job_id, Invoice.status.in_(OPEN_INVOICE_STATUSES))
                .order_by(Invoice.created_at)
            )
        )

    async def cancel(self, invoice: Invoice, *, replaced_by: uuid.UUID | None = None) -> bool:
        """PENDING → CANCELLED (nothing arrived); the escrow target is released."""
        moved = await transition(
            self.db,
            Invoice,
            invoice.id,
            InvoiceStatus.CANCELLED,
            machine=INVOICE_MACHINE,
            from_states={InvoiceStatus.PENDING},
            values={"cancelled_at": datetime.now(UTC), "replaced_by_id": replaced_by},
        )
        if moved:
            await self.release_target(invoice)
        return moved

    async def cancel_for_job(self, job_id: uuid.UUID) -> int:
        """The job ended before payment: unpaid invoices are cancelled, and a partly
        paid one is closed as expired, so what arrived is refunded."""
        ended = 0
        for invoice in await self.open_for_job(job_id):
            if invoice.status == InvoiceStatus.PENDING:
                ended += int(await self.cancel(invoice))
            elif await self.expire(invoice) is not None:
                ended += 1
        return ended

    async def expire(self, invoice: Invoice) -> InvoiceStatus | None:
        """PENDING or PARTIALLY_PAID past expiry → EXPIRED; returns the status it left."""
        source = invoice.status
        if source not in OPEN_INVOICE_STATUSES:
            return None
        moved = await transition(
            self.db,
            Invoice,
            invoice.id,
            InvoiceStatus.EXPIRED,
            machine=INVOICE_MACHINE,
            from_states={source},
            values={"expired_at": datetime.now(UTC)},
        )
        if not moved:
            return None
        await self.release_target(invoice)
        if source == InvoiceStatus.PARTIALLY_PAID:
            OutboxWriter.add(
                self.db,
                REFUND_REQUESTED,
                aggregate_type="invoice",
                aggregate_id=invoice.id,
                payload={
                    "invoice_id": str(invoice.id),
                    "amount_base": str(int(invoice.received_base)),
                    "reason": "PARTIAL",
                },
            )
        job = await self.db.get(Job, invoice.job_id)
        if job is not None:
            await self._notify_user("invoice_expired", invoice, job)
        return source

    async def release_target(self, invoice: Invoice) -> None:
        """Give the deposit target back (a pooled address goes to cooldown)."""
        if invoice.deposit_target is None:
            await self.db.refresh(invoice, ["deposit_target"])
        if invoice.deposit_target is None:
            return
        await get_gateway(invoice.chain).escrow.release(self.db, deposit_target_of(invoice))

    async def _notify_user(self, event: str, invoice: Invoice, job: Job) -> None:
        agent = await self.db.get(Agent, invoice.agent_id)
        NotificationSender(self.db).invoice_event(
            event,
            invoice.user_id,
            invoice_id=invoice.id,
            job_id=job.id,
            session_id=job.session_id,
            seq=job.seq,
            agent_name=agent.name if agent else "The agent",
            chain=invoice.chain.value,
            token=invoice.token,
            total=money(invoice, invoice.total_base),
            received=money(invoice, invoice.received_base),
            remaining=money(invoice, max(int(invoice.total_base - invoice.received_base), 0)),
            expires_at=invoice.expires_at.strftime("%Y-%m-%d %H:%M UTC"),
            session_url=session_url(job.session_id),
        )


PAID_STATUSES = frozenset({InvoiceStatus.PAID, InvoiceStatus.RELEASING, InvoiceStatus.DISBURSED})


def service_fee_base(invoice: Invoice) -> int:
    """The invoice's SERVICE_FEE items: what's released to the agent on acceptance."""
    return sum(
        int(item.amount_base) for item in invoice.items if item.kind == InvoiceItemKind.SERVICE_FEE
    )


def service_platform_fee_base(invoice: Invoice) -> int:
    """The platform fee snapshotted on the SERVICE_FEE items."""
    return sum(
        int(item.platform_fee_base)
        for item in invoice.items
        if item.kind == InvoiceItemKind.SERVICE_FEE
    )


async def paid_volume(db: AsyncSession) -> Decimal:
    """Total of paid invoices in USDC, across chains (each in its own decimals)."""
    rows = (
        await db.execute(
            select(Invoice.chain, Invoice.token, func.coalesce(func.sum(Invoice.total_base), 0))
            .where(Invoice.status.in_(PAID_STATUSES))
            .group_by(Invoice.chain, Invoice.token)
        )
    ).all()
    total = Decimal(0)
    for chain, token, amount in rows:
        decimals = chain_config(Chain(chain)).token(token).decimals
        total += Decimal(int(amount)).scaleb(-decimals)
    return total


def serialize_invoice(invoice: Invoice) -> dict[str, Any]:
    """An invoice for the API and protocol messages (decimal strings and base units)."""
    target = invoice.deposit_target
    return {
        "invoiceId": str(invoice.id),
        "jobId": str(invoice.job_id),
        "sessionId": str(invoice.session_id),
        "agentId": str(invoice.agent_id),
        "chain": invoice.chain.value,
        "token": invoice.token,
        "status": invoice.status.value,
        "action": invoice.action,
        "description": invoice.description,
        "breakdown": invoice.breakdown,
        "total": money(invoice, invoice.total_base),
        "totalBase": str(int(invoice.total_base)),
        "received": money(invoice, invoice.received_base),
        "receivedBase": str(int(invoice.received_base)),
        "networkFee": money(invoice, invoice.network_fee_base),
        "platformFee": money(invoice, invoice.platform_fee_base),
        "items": [
            {
                "kind": item.kind.value,
                "amount": money(invoice, item.amount_base),
                "feeRateBps": item.fee_rate_bps,
                "platformFee": money(invoice, item.platform_fee_base),
                "networkFee": money(invoice, item.network_fee_base),
                "releasePolicy": item.release_policy.value,
            }
            for item in invoice.items
        ],
        "depositTarget": {"address": target.address, "toRef": target.to_ref} if target else None,
        "expiresAt": _iso(invoice.expires_at),
        "detectedAt": _iso(invoice.detected_at),
        "paidAt": _iso(invoice.paid_at),
        "expiredAt": _iso(invoice.expired_at),
        "cancelledAt": _iso(invoice.cancelled_at),
        "refundAddress": invoice.refund_address,
        "refundHoldUntil": _iso(invoice.refund_hold_until),
        "createdAt": _iso(invoice.created_at),
    }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


__all__ = [
    "INVOICE_CREATED",
    "INVOICE_MACHINE",
    "INVOICE_PAID",
    "REFUND_REQUESTED",
    "CreatedInvoice",
    "InvoiceError",
    "InvoiceService",
    "ItemRequest",
    "deposit_target_of",
    "money",
    "paid_volume",
    "parse_item_amount",
    "serialize_invoice",
    "service_fee_base",
    "service_platform_fee_base",
    "token_for",
]
