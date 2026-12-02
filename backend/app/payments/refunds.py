"""Refunds (D-40, D-44; research entry 10 §4).

`RefundService.request(invoice, amount, reason)` handles every refund trigger:

| Trigger                                    | Amount                                  |
|--------------------------------------------|-----------------------------------------|
| job cancelled, REFUND_ALL                  | everything received (up to the total)   |
| job cancelled, REFUND_SERVICE_FEE; failed  | the service fee                         |
| `refund.requested` EXCESS / LATE / PARTIAL | the excess, the late deposit, or what was received |
| `refund.requested` JOB_ENDED               | what was received (the job ended first) |

What's sent is the amount minus the invoice's network fee N. N moves (book-only)
to the escrow address's `network_fee_due` sub-account, which the daily sweep
sends to FEES; a refund no bigger than N is kept whole for the sweep.

Destination, in D-40 order: the user's ACTIVE platform wallet on the invoice's
chain; else the invoice's refund address (captured from a connected wallet, or
confirmed by the user); else the refund is HELD for `refunds.hold_hours`, with
`refund_held`, then `refund_hold_ending` about `refunds.hold_reminder_hours`
before the end. An address confirmed (or a wallet activated) during the hold
sends it. After the hold, `refunds.release_unclaimed` moves it to the FEES
sub-account `unclaimed_refund:<invoice>`: owed to the user, never revenue; FINANCE
pays it out with an approved REFUND_RESOLVED.

Only refunds of the whole invoice move its status (REFUNDING → REFUNDED, or
REFUND_HELD → REFUND_UNCLAIMED); an excess or late deposit is refunded by its own
transfer and the invoice keeps its status.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import (
    REFUNDS_HOLD_HOURS,
    REFUNDS_HOLD_REMINDER_HOURS,
    platform_settings,
)
from app.core.transitions import transition
from app.models.agents import Agent
from app.models.invoices import Invoice, InvoiceStatus, RefundAddressSource
from app.models.jobs import Job
from app.models.ledger import LedgerAccount, LedgerAccountKind, LedgerTxType
from app.models.payments import CustodyWallet, PlatformWalletPurpose
from app.models.transfers import (
    HOLD_REFUND_ADDRESS,
    REFUND_KINDS,
    Transfer,
    TransferKind,
    TransferStatus,
)
from app.models.user_wallets import ActivationStatus
from app.notifications.sender import NotificationSender
from app.payments.accounts import (
    NETWORK_FEE_DUE_SUB_REF,
    NETWORK_FEE_SUB_REF,
    escrow_account,
    escrow_wallet_of,
    network_fee_due_account,
    placeholder_account,
    platform_account,
    platform_custody,
    unclaimed_sub_ref,
)
from app.payments.invoices import INVOICE_MACHINE, leg_network_fee_base, money
from app.payments.ledger import LedgerService, Posting, account, available
from app.payments.platform_wallets import platform_wallet
from app.payments.transfer_engine import cancel, create_transfer, release_hold, retarget

logger = logging.getLogger(__name__)

Factory = async_sessionmaker[AsyncSession]

# Reasons that refund the invoice as a whole (its status follows the refund)
WHOLE_INVOICE_REASONS = frozenset(
    {"REFUND_ALL", "REFUND_SERVICE_FEE", "JOB_FAILED", "JOB_ENDED", "PARTIAL"}
)
_REFUNDABLE_ADDRESS_SOURCES = frozenset(
    {
        RefundAddressSource.CONNECTED,
        RefundAddressSource.CONFIRMED,
        RefundAddressSource.PLATFORM_WALLET,
    }
)


def aware(value: datetime) -> datetime:
    """SQLite hands back naive UTC datetimes."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Destination:
    """Where a refund goes."""

    address: str
    kind: LedgerAccountKind
    custody_wallet_id: uuid.UUID | None = None


def invoice_url(invoice_id: uuid.UUID) -> str:
    """The web app page of an invoice (where the user adds a refund address)."""
    return f"{settings.FRONTEND_URL.rstrip('/')}/user-dashboard/payments?invoice={invoice_id}"


class RefundService:
    """Refunds in the caller's transaction (the transfer engine sends them after commit)."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ── Where to ───────────────────────────────────────────────────────────────

    async def destination(self, invoice: Invoice) -> Destination | None:
        """The D-40 order: ACTIVE platform wallet, then the refund address, else None."""
        wallet = await platform_wallet(self.db, invoice.user_id, invoice.chain)
        if wallet is not None and wallet.activation_status == ActivationStatus.ACTIVE:
            custody = await self.db.get(CustodyWallet, wallet.custody_wallet_id)
            assert custody is not None
            return Destination(custody.address, LedgerAccountKind.CUSTODIAL, custody.id)
        if invoice.refund_address and invoice.refund_address_source in _REFUNDABLE_ADDRESS_SOURCES:
            return Destination(invoice.refund_address, LedgerAccountKind.EXTERNAL)
        return None

    async def _to_account(self, invoice: Invoice, destination: Destination) -> LedgerAccount:
        return await account(
            self.db,
            chain=invoice.chain,
            token=invoice.token,
            address=destination.address,
            kind=destination.kind,
            custody_wallet_id=destination.custody_wallet_id,
            user_id=invoice.user_id,
        )

    # ── Requesting ─────────────────────────────────────────────────────────────

    async def request(
        self, invoice: Invoice, amount: int, reason: str, *, key: str
    ) -> Transfer | None:
        """Refund `amount` (base units) of what the invoice's escrow holds, minus N."""
        whole = reason in WHOLE_INVOICE_REASONS
        if whole and not await transition(
            self.db,
            Invoice,
            invoice.id,
            InvoiceStatus.REFUNDING,
            machine=INVOICE_MACHINE,
            from_states={InvoiceStatus.PAID, InvoiceStatus.EXPIRED},
        ):
            logger.info("Invoice %s is already being settled; no %s refund", invoice.id, reason)
            return None
        escrow = await escrow_account(self.db, invoice)
        held = await available(self.db, escrow.id)
        if amount > held:
            logger.warning(
                "Refund of %s on invoice %s capped at the %s its escrow holds",
                amount,
                invoice.id,
                held,
            )
            amount = held
        if amount <= 0:
            if whole:
                await self._refunded(invoice)
            return None
        network_fee = leg_network_fee_base(invoice)
        kept = min(network_fee, amount)
        if kept > 0:
            wallet = await escrow_wallet_of(self.db, invoice)
            due = await network_fee_due_account(self.db, wallet, invoice.token)
            await LedgerService(self.db).post(
                LedgerTxType.ADJUSTMENT,
                chain=invoice.chain,
                token=invoice.token,
                postings=[Posting(escrow, -kept), Posting(due, kept)],
                idempotency_key=f"{key}:network_fee",
                invoice_id=invoice.id,
                job_id=invoice.job_id,
                metadata={"action": "network_fee_due", "reason": reason},
            )
        net = amount - kept
        if net <= 0:
            if whole:
                await self._refunded(invoice)
            return None
        return await self.send(
            invoice,
            net,
            kind=TransferKind.REFUND,
            ledger_type=LedgerTxType.REFUND,
            key=key,
            whole=whole,
            network_fee=kept,
        )

    async def _refunded(self, invoice: Invoice) -> None:
        await transition(
            self.db,
            Invoice,
            invoice.id,
            InvoiceStatus.REFUNDED,
            machine=INVOICE_MACHINE,
            from_states={InvoiceStatus.REFUNDING},
        )

    async def send(
        self,
        invoice: Invoice,
        net: int,
        *,
        kind: TransferKind,
        ledger_type: LedgerTxType,
        key: str,
        whole: bool,
        network_fee: int,
    ) -> Transfer:
        """A refund transfer of `net` from the invoice's escrow, sent or held."""
        destination = await self.destination(invoice)
        escrow = await escrow_account(self.db, invoice)
        source = await escrow_wallet_of(self.db, invoice)
        to_account = (
            await self._to_account(invoice, destination)
            if destination
            else await placeholder_account(
                self.db, invoice.chain, invoice.token, "refund", invoice.id
            )
        )
        transfer = await create_transfer(
            self.db,
            kind=kind,
            source=source,
            token=invoice.token,
            to_address=destination.address if destination else "",
            to_ref=None,
            amount_base=net,
            idempotency_key=key,
            ledger_type=ledger_type,
            from_account=escrow,
            to_account=to_account,
            network_fee_base=network_fee,
            invoice_id=invoice.id,
            job_id=invoice.job_id,
            user_id=invoice.user_id,
            hold_reason=None if destination else HOLD_REFUND_ADDRESS,
            from_sub_ref=escrow.sub_ref,
        )
        if destination is None:
            await self._hold(invoice, transfer, whole=whole)
        return transfer

    async def _hold(self, invoice: Invoice, transfer: Transfer, *, whole: bool) -> None:
        hours = await platform_settings.get(self.db, REFUNDS_HOLD_HOURS)
        if invoice.refund_hold_until is None:
            invoice.refund_hold_until = datetime.now(UTC) + timedelta(hours=hours)
            invoice.refund_hold_reminded_at = None
        await self.db.flush()
        if whole:
            await transition(
                self.db,
                Invoice,
                invoice.id,
                InvoiceStatus.REFUND_HELD,
                machine=INVOICE_MACHINE,
                from_states={InvoiceStatus.REFUNDING},
            )
        await self._notify("refund_held", invoice, int(transfer.amount_base))

    # ── While held ─────────────────────────────────────────────────────────────

    async def held(self, invoice_id: uuid.UUID) -> list[Transfer]:
        """The invoice's refunds waiting for an address."""
        return list(
            await self.db.scalars(
                select(Transfer)
                .where(
                    Transfer.invoice_id == invoice_id,
                    Transfer.status == TransferStatus.HELD,
                    Transfer.hold_reason == HOLD_REFUND_ADDRESS,
                )
                .order_by(Transfer.created_at)
            )
        )

    async def resume(self, invoice: Invoice) -> int:
        """Send the invoice's held refunds if a destination exists now; how many went."""
        waiting = await self.held(invoice.id)
        if not waiting:
            return 0
        destination = await self.destination(invoice)
        if destination is None:
            return 0
        to_account = await self._to_account(invoice, destination)
        for transfer in waiting:
            await retarget(self.db, transfer, destination.address, to_account)
            await release_hold(self.db, transfer.id)
        await transition(
            self.db,
            Invoice,
            invoice.id,
            InvoiceStatus.REFUNDING,
            machine=INVOICE_MACHINE,
            from_states={InvoiceStatus.REFUND_HELD},
        )
        invoice.refund_hold_until = None
        invoice.refund_hold_reminded_at = None
        await self.db.flush()
        return len(waiting)

    async def tick(self, invoice: Invoice, now: datetime) -> str | None:
        """One held invoice on the beat: send, remind, or move to unclaimed."""
        if await self.resume(invoice):
            return "resumed"
        if invoice.refund_hold_until is None:
            return None
        until = aware(invoice.refund_hold_until)
        if until <= now:
            for transfer in await self.held(invoice.id):
                await self.unclaim(invoice, transfer)
            return "unclaimed"
        reminder = await platform_settings.get(self.db, REFUNDS_HOLD_REMINDER_HOURS)
        if invoice.refund_hold_reminded_at is None and until - timedelta(hours=reminder) <= now:
            invoice.refund_hold_reminded_at = now
            await self.db.flush()
            total = sum(int(t.amount_base) for t in await self.held(invoice.id))
            await self._notify("refund_hold_ending", invoice, total)
            return "reminded"
        return None

    async def unclaim(self, invoice: Invoice, transfer: Transfer) -> Transfer:
        """The hold ended: the money moves from escrow to FEES `unclaimed_refund:<id>`."""
        await cancel(self.db, transfer.id, admin_id=None)  # voids the held ledger entry
        escrow = await escrow_account(self.db, invoice)
        source = await escrow_wallet_of(self.db, invoice)
        fees = await platform_custody(self.db, invoice.chain, PlatformWalletPurpose.FEES)
        owed = await platform_account(
            self.db,
            invoice.chain,
            invoice.token,
            PlatformWalletPurpose.FEES,
            unclaimed_sub_ref(invoice.id),
        )
        moved = await create_transfer(
            self.db,
            kind=TransferKind.REFUND_UNCLAIMED,
            source=source,
            token=invoice.token,
            to_address=fees.address,
            to_ref=None,
            amount_base=int(transfer.amount_base),
            idempotency_key=f"unclaimed:{transfer.id}",
            ledger_type=LedgerTxType.REFUND_UNCLAIMED,
            from_account=escrow,
            to_account=owed,
            invoice_id=invoice.id,
            job_id=invoice.job_id,
            user_id=invoice.user_id,
            from_sub_ref=escrow.sub_ref,
        )
        await transition(
            self.db,
            Invoice,
            invoice.id,
            InvoiceStatus.REFUND_UNCLAIMED,
            machine=INVOICE_MACHINE,
            from_states={InvoiceStatus.REFUND_HELD},
        )
        await self._notify("refund_moved_to_support", invoice, int(transfer.amount_base))
        return moved

    # ── Notifications ──────────────────────────────────────────────────────────

    async def notification_data(self, invoice: Invoice, amount: int) -> dict[str, Any]:
        """What refund notifications show."""
        job = await self.db.get(Job, invoice.job_id)
        agent = await self.db.get(Agent, invoice.agent_id)
        until = invoice.refund_hold_until
        return {
            "invoice_id": invoice.id,
            "job_id": invoice.job_id,
            "seq": job.seq if job else 0,
            "agent_name": agent.name if agent else "The agent",
            "chain": invoice.chain.value,
            "token": invoice.token,
            "amount": money(invoice, amount),
            "hold_until": aware(until).strftime("%Y-%m-%d %H:%M UTC") if until else "",
            "invoice_url": invoice_url(invoice.id),
            "support_url": f"{settings.FRONTEND_URL.rstrip('/')}/support",
        }

    async def _notify(self, event: str, invoice: Invoice, amount: int) -> None:
        NotificationSender(self.db).refund_event(
            event, invoice.user_id, **await self.notification_data(invoice, amount)
        )


# ── Beat tasks ────────────────────────────────────────────────────────────────


async def process_held_refunds(
    *, now: datetime | None = None, factory: Factory = AsyncSessionLocal
) -> dict[str, int]:
    """`refunds.release_unclaimed`: send held refunds that have an address now,
    remind before the hold ends, and move expired holds to unclaimed."""
    current = now or datetime.now(UTC)
    async with factory() as db:
        invoice_ids = list(
            await db.scalars(
                select(Transfer.invoice_id)
                .where(
                    Transfer.status == TransferStatus.HELD,
                    Transfer.hold_reason == HOLD_REFUND_ADDRESS,
                    Transfer.kind.in_(REFUND_KINDS),
                    Transfer.invoice_id.is_not(None),
                )
                .distinct()
            )
        )
    counts: dict[str, int] = {"resumed": 0, "reminded": 0, "unclaimed": 0}
    for invoice_id in invoice_ids:
        try:
            async with factory() as db:
                invoice = await db.get(
                    Invoice, invoice_id, with_for_update=True, populate_existing=True
                )
                if invoice is None:
                    continue
                outcome = await RefundService(db).tick(invoice, current)
                await db.commit()
            if outcome:
                counts[outcome] += 1
        except Exception:
            logger.exception("Processing the held refunds of invoice %s failed", invoice_id)
    return counts


async def sweep_network_fees(*, factory: Factory = AsyncSessionLocal) -> int:
    """`fees.sweep_network_fees`: one NETWORK_FEE_SWEEP per escrow wallet, moving the
    network fees kept back from refunds to FEES `network_fee`. Returns how many."""
    async with factory() as db:
        ids = list(
            await db.scalars(
                select(LedgerAccount.id).where(
                    LedgerAccount.sub_ref == NETWORK_FEE_DUE_SUB_REF,
                    LedgerAccount.kind == LedgerAccountKind.CUSTODIAL,
                    LedgerAccount.balance_base > 0,
                )
            )
        )
    swept = 0
    for account_id in ids:
        try:
            async with factory() as db:
                due = await db.get(LedgerAccount, account_id, with_for_update=True)
                assert due is not None and due.custody_wallet_id is not None
                amount = await available(db, due.id)
                if amount <= 0:
                    continue
                source = await db.get(CustodyWallet, due.custody_wallet_id)
                assert source is not None
                fees = await platform_custody(db, due.chain, PlatformWalletPurpose.FEES)
                to_account = await platform_account(
                    db, due.chain, due.token, PlatformWalletPurpose.FEES, NETWORK_FEE_SUB_REF
                )
                await create_transfer(
                    db,
                    kind=TransferKind.NETWORK_FEE_SWEEP,
                    source=source,
                    token=due.token,
                    to_address=fees.address,
                    to_ref=None,
                    amount_base=amount,
                    idempotency_key=f"sweep:{due.id}:{uuid.uuid4().hex}",
                    ledger_type=LedgerTxType.NETWORK_FEE_SWEEP,
                    from_account=due,
                    to_account=to_account,
                    network_fee_base=amount,
                    from_sub_ref=NETWORK_FEE_DUE_SUB_REF,
                )
                await db.commit()
                swept += 1
        except Exception:
            logger.exception("Sweeping network fees from ledger account %s failed", account_id)
    return swept


__all__ = [
    "WHOLE_INVOICE_REASONS",
    "Destination",
    "RefundService",
    "invoice_url",
    "process_held_refunds",
    "sweep_network_fees",
]
