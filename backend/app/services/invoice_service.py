"""Invoices on the chain layer (interim until Phase 7 rebuilds them with a ledger).

An invoice is issued on one of the agent's payable chains, pays to the agent's
registered payout address there, and gets a deposit target from the chain's escrow
strategy. Payment is confirmed by the escrow address's balance (pooled escrow).
Payouts and refunds return through the settlement worker in Phase 9; detection on
shared accounts (Stellar muxed ids) and webhooks arrive with the Phase 7 indexers.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.database import AsyncSessionLocal
from app.core.platform_settings import (
    FEES_PLATFORM_FEE_BPS,
    INVOICES_EXPIRY_MINUTES,
    platform_settings,
)
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import CustodyWallet, PlatformWalletPurpose
from app.models.wallets import EscrowWallet
from app.payments.core.enums import Chain, EscrowKind
from app.payments.core.money import Money, format_amount, parse_amount
from app.payments.core.types import DepositTarget, PaymentRequest
from app.payments.custody.service import platform_wallet
from app.payments.payout import payable_chains, payout_address_for
from app.payments.registry import get_gateway

logger = logging.getLogger(__name__)


class InvoiceError(RuntimeError):
    """The invoice can't be issued (no payable chain, bad amount)."""


@dataclass(frozen=True)
class CreatedInvoice:
    """A new invoice, where to pay it, and the wallet payment request."""

    invoice: Invoice
    target: DepositTarget
    request: PaymentRequest


def _decimal(money: Money) -> Decimal:
    return Decimal(format_amount(money))


async def choose_chain(db: AsyncSession, agent_id: uuid.UUID) -> Chain:
    """The invoice chain: a payable chain, pooled escrow first (detectable by balance)."""
    chains = await payable_chains(db, agent_id)
    if not chains:
        raise InvoiceError("The agent has no payout address ready on an enabled chain.")
    pooled = [c for c in chains if get_gateway(c).config.escrow_kind == EscrowKind.POOLED_ADDRESS]
    return (pooled or chains)[0]


class InvoiceService:
    """Issuing, confirming and expiring invoices."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal
    ) -> None:
        self.session_factory = session_factory

    async def create_invoice(
        self,
        *,
        session_id: str,
        job_id: str,
        payer_user_id: str,
        service_agent_id: str,
        amount: str | Decimal,
        description: str,
    ) -> CreatedInvoice:
        """Issue the invoice and allocate its escrow deposit target, in one transaction."""
        agent_id = uuid.UUID(service_agent_id)
        async with self.session_factory() as db:
            chain = await choose_chain(db, agent_id)
            gateway = get_gateway(chain)
            usdc = gateway.config.usdc
            try:
                money = parse_amount(str(amount), usdc)
            except ValueError as exc:
                raise InvoiceError(f"Invalid amount {amount!r}: {exc}") from exc
            if money.amount_base == 0:
                raise InvoiceError("An invoice needs a positive amount.")
            payee = await payout_address_for(db, agent_id, chain)
            assert payee is not None  # payable_chains guarantees one
            bps = await platform_settings.get(db, FEES_PLATFORM_FEE_BPS)
            fee = Money(money.amount_base * bps // 10_000, usdc)
            expiry = await platform_settings.get(db, INVOICES_EXPIRY_MINUTES)
            fees_wallet = await platform_wallet(db, chain, PlatformWalletPurpose.FEES)
            fees_address = None
            if fees_wallet is not None:
                custody = await db.get(CustodyWallet, fees_wallet.custody_wallet_id)
                fees_address = custody.address if custody else None
            invoice = Invoice(
                id=uuid.uuid4(),
                session_id=uuid.UUID(session_id),
                job_id=uuid.UUID(job_id),
                payer_user_id=uuid.UUID(payer_user_id),
                service_agent_id=agent_id,
                amount=_decimal(money),
                marketplace_fee=_decimal(fee),
                agent_payout=_decimal(money - fee),
                currency=usdc.symbol.value,
                description=description,
                payee_wallet_address=payee.address,
                marketplace_wallet_address=fees_address,
                status=InvoiceStatus.PENDING,
                expires_at=datetime.now(UTC) + timedelta(minutes=expiry),
            )
            db.add(invoice)
            await db.flush()
            target = await gateway.escrow.allocate(db, invoice.id)
            invoice.escrow_wallet_id = target.escrow_wallet_id
            await db.commit()
            return CreatedInvoice(invoice, target, gateway.payment_request(target, money))

    async def confirm_payment(self, invoice_id: str) -> bool:
        """True once the escrow address holds the invoice amount (pooled escrow)."""
        async with self.session_factory() as db:
            invoice = await db.get(
                Invoice, uuid.UUID(invoice_id), options=[selectinload(Invoice.escrow_wallet)]
            )
            if invoice is None or invoice.status not in (
                InvoiceStatus.PENDING,
                InvoiceStatus.PAYMENT_CHECKING,
            ):
                return False
            escrow = invoice.escrow_wallet
            if escrow is None:
                return False
            custody = await db.get(CustodyWallet, escrow.custody_wallet_id)
            assert custody is not None
            if escrow.escrow_kind == EscrowKind.SHARED_ACCOUNT:
                logger.info("Invoice %s: memo-based detection arrives in Phase 7", invoice_id)
                return False
            gateway = get_gateway(custody.chain)
            usdc = gateway.config.usdc
            due = parse_amount(str(invoice.amount), usdc)
            held = sum(
                m.amount_base
                for m in await gateway.wallets.get_balances(db, custody.address)
                if m.token == usdc
            )
            if held < due.amount_base:
                await db.commit()  # keep any transfers the balance read settled
                return False
            invoice.status = InvoiceStatus.PENDING_RELEASE
            invoice.paid_at = datetime.now(UTC)
            await db.commit()
            return True

    async def expire_unpaid_invoices(self) -> int:
        """PENDING invoices past `expires_at` → EXPIRED; their escrow goes to cooldown."""
        now = datetime.now(UTC)
        async with self.session_factory() as db:
            expired = list(
                await db.scalars(
                    select(Invoice)
                    .where(Invoice.status == InvoiceStatus.PENDING, Invoice.expires_at < now)
                    .options(selectinload(Invoice.escrow_wallet))
                )
            )
            for invoice in expired:
                invoice.status = InvoiceStatus.EXPIRED
                escrow: EscrowWallet | None = invoice.escrow_wallet
                if escrow is None:
                    continue
                custody = await db.get(CustodyWallet, escrow.custody_wallet_id)
                if custody is None:
                    continue
                target = DepositTarget(custody.chain, custody.address, "", escrow.id)
                await get_gateway(custody.chain).escrow.release(db, target)
            await db.commit()
        return len(expired)
