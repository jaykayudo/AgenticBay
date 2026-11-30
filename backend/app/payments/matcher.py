"""The matcher: FINAL deposits move invoices to PARTIALLY_PAID and PAID (D-21).

Triggers: the `deposit.observed` outbox event, `payments.match_pending` (beat,
every minute) and the payment-hint endpoint. Each deposit is matched in its own
transaction with the deposit and the invoice locked, and every status change is
a guarded transition, so running it twice changes nothing.

A FINAL deposit's invoice is the newest one whose deposit target is the
deposit's address (and `to_ref`) and that was created at or before the
deposit's block time: an old transfer to a pooled address that was reused later
never confirms the newer invoice (the date rule).

| Result                                          | Effect                                 |
|-------------------------------------------------|----------------------------------------|
| received ≥ total − dust, invoice open           | PAID; job IN_PROGRESS; PAYMENT_CONFIRMED to both agents; `invoice.paid` |
| 0 < received < total − dust                     | PARTIALLY_PAID, payable longer; INVOICE_PARTIALLY_PAID to the user agent |
| received > total                                | PAID, plus `refund.requested` (EXCESS) |
| invoice already paid                            | EXCESS, `refund.requested` (EXCESS)     |
| after expiry or cancel                          | LATE, `refund.requested` (LATE)         |
| no invoice                                      | ORPHAN: the admin deposits queue        |

SEEN deposits only set `invoices.detected_at` ("detected, confirming"). Final
deposits that change an invoice (partly paid, paid) also send INVOICE_UPDATE, the
provisional invoice-card update with a payment request for what's still due.
Every FINAL deposit is posted to the ledger: into the invoice's escrow
sub-account, or (orphans) into the escrow address's `unmatched` sub-account.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.admin.notifier import MONEY_ROLES, AdminNotifier
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import (
    DEPOSIT_DUST_THRESHOLD,
    INVOICES_PARTIAL_EXTENSION_MINUTES,
    platform_settings,
)
from app.core.transitions import transition
from app.models.agents import Agent
from app.models.deposits import ChainDeposit, DepositConfirmation, DepositMatchStatus
from app.models.invoices import (
    OPEN_INVOICE_STATUSES,
    Invoice,
    InvoiceDepositTarget,
    InvoiceStatus,
    PayerKind,
    RefundAddressSource,
)
from app.models.jobs import Job, JobStatus
from app.models.ledger import LedgerAccountKind, LedgerDirection, LedgerTxType
from app.models.payments import CustodyWallet, PlatformWallet
from app.models.user_wallets import UserPlatformWallet
from app.notifications.sender import NotificationSender, session_url
from app.outbox import OutboxWriter
from app.payments.balances import refresh_wallet
from app.payments.connect import is_connected
from app.payments.core.enums import Chain
from app.payments.core.money import Money, format_amount
from app.payments.invoices import (
    INVOICE_MACHINE,
    INVOICE_PAID,
    REFUND_REQUESTED,
    InvoiceService,
    deposit_target_of,
    money,
    serialize_invoice,
)
from app.payments.ledger import (
    UNMATCHED_SUB_REF,
    LedgerService,
    Posting,
    account,
    invoice_sub_ref,
)
from app.payments.platform_wallets import refresh_activation
from app.payments.registry import get_gateway
from app.payments.transfer_engine import confirm_by_tx_hash
from app.sessions.jobs import JobService
from app.sessions.outbound import Outbound, unit_of_work

logger = logging.getLogger(__name__)

Factory = async_sessionmaker[AsyncSession]
_BATCH = 200


@dataclass(frozen=True)
class MatchOutcome:
    """What matching one deposit did."""

    deposit_id: uuid.UUID
    match_status: DepositMatchStatus | None
    invoice_id: uuid.UUID | None = None
    invoice_status: InvoiceStatus | None = None


def aware(value: datetime) -> datetime:
    """SQLite hands back naive UTC datetimes; compare everything as aware."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def candidate_invoice(db: AsyncSession, deposit: ChainDeposit) -> Invoice | None:
    """The newest invoice on this deposit target created at or before the block time."""
    to_ref = InvoiceDepositTarget.to_ref
    stmt = (
        select(Invoice)
        .join(InvoiceDepositTarget, InvoiceDepositTarget.invoice_id == Invoice.id)
        .where(
            Invoice.chain == deposit.chain,
            Invoice.token == deposit.token,
            InvoiceDepositTarget.address == deposit.to_address,
            to_ref.is_(None) if deposit.to_ref is None else to_ref == deposit.to_ref,
            Invoice.created_at <= deposit.block_time,
        )
        .order_by(Invoice.created_at.desc())
        .limit(1)
    )
    invoice: Invoice | None = await db.scalar(stmt)
    return invoice


async def _dust(db: AsyncSession, invoice: Invoice) -> int:
    thresholds = await platform_settings.get(db, DEPOSIT_DUST_THRESHOLD)
    return int((thresholds.get(invoice.chain.value) or {}).get(invoice.token) or 0)


class Matcher:
    """Matches deposits in the caller's transaction; protocol messages go through `out`."""

    def __init__(self, db: AsyncSession, out: Outbound) -> None:
        self.db = db
        self.out = out
        self.ledger = LedgerService(db)

    async def match(self, deposit_id: uuid.UUID) -> MatchOutcome:
        """Match one deposit (idempotent)."""
        deposit = await self.db.get(
            ChainDeposit, deposit_id, with_for_update=True, populate_existing=True
        )
        if deposit is None:
            return MatchOutcome(deposit_id, None)
        if deposit.confirmation == DepositConfirmation.SEEN:
            await self._detected(deposit)
            return MatchOutcome(deposit_id, None)
        if deposit.match_status != DepositMatchStatus.UNMATCHED:
            return MatchOutcome(deposit_id, deposit.match_status, deposit.invoice_id)
        # One of our own transfers landing: confirm it; its ledger is already booked.
        ours = await confirm_by_tx_hash(self.db, deposit.chain, deposit.tx_hash)
        wallet = await self._platform_wallet(deposit)
        if wallet is not None:
            await self._topup(deposit, wallet, booked=ours is not None)
            return MatchOutcome(deposit_id, DepositMatchStatus.TOPUP)
        own = await self._own_wallet(deposit)
        if own is not None:
            await self._own_topup(deposit, own, booked=ours is not None)
            return MatchOutcome(deposit_id, DepositMatchStatus.TOPUP)
        candidate = await candidate_invoice(self.db, deposit)
        if candidate is None:
            await self._orphan(deposit)
            return MatchOutcome(deposit_id, DepositMatchStatus.ORPHAN)
        invoice = await self._lock(candidate.id)
        return await self.apply(deposit, invoice, via_adjustment=ours is not None)

    async def _platform_wallet(self, deposit: ChainDeposit) -> UserPlatformWallet | None:
        wallet: UserPlatformWallet | None = await self.db.scalar(
            select(UserPlatformWallet)
            .join(CustodyWallet, CustodyWallet.id == UserPlatformWallet.custody_wallet_id)
            .where(
                CustodyWallet.chain == deposit.chain, CustodyWallet.address == deposit.to_address
            )
        )
        return wallet

    async def _topup(
        self, deposit: ChainDeposit, wallet: UserPlatformWallet, *, booked: bool
    ) -> None:
        """A deposit into a user platform wallet: DEPOSIT in the ledger, balance refreshed."""
        deposit.match_status = DepositMatchStatus.TOPUP
        deposit.matched_at = datetime.now(UTC)
        await self.db.flush()
        if not booked:
            sender = await account(
                self.db,
                chain=deposit.chain,
                token=deposit.token,
                address=deposit.from_address,
                kind=LedgerAccountKind.EXTERNAL,
            )
            target = await account(
                self.db,
                chain=deposit.chain,
                token=deposit.token,
                address=deposit.to_address,
                kind=LedgerAccountKind.CUSTODIAL,
                custody_wallet_id=wallet.custody_wallet_id,
                user_id=wallet.user_id,
            )
            amount = int(deposit.amount_base)
            await self.ledger.post(
                LedgerTxType.DEPOSIT,
                chain=deposit.chain,
                token=deposit.token,
                postings=[Posting(sender, -amount), Posting(target, amount)],
                idempotency_key=f"deposit:{deposit.id}",
                direction=LedgerDirection.INBOUND,
                deposit_id=deposit.id,
                tx_hash=deposit.tx_hash,
                event_index=deposit.event_index,
                explorer_url=get_gateway(deposit.chain).config.explorer_url(deposit.tx_hash),
            )
        await refresh_wallet(self.db, wallet.custody_wallet_id)
        await refresh_activation(self.db, wallet)

    async def _own_wallet(self, deposit: ChainDeposit) -> PlatformWallet | None:
        wallet: PlatformWallet | None = await self.db.scalar(
            select(PlatformWallet)
            .join(CustodyWallet, CustodyWallet.id == PlatformWallet.custody_wallet_id)
            .where(
                CustodyWallet.chain == deposit.chain, CustodyWallet.address == deposit.to_address
            )
        )
        return wallet

    async def _own_topup(
        self, deposit: ChainDeposit, wallet: PlatformWallet, *, booked: bool
    ) -> None:
        """Money into the platform's FEES or GAS wallet. Our own transfers (fees, sweeps,
        gas funding) are booked already; anything else is a DEPOSIT."""
        deposit.match_status = DepositMatchStatus.TOPUP
        deposit.matched_at = datetime.now(UTC)
        await self.db.flush()
        if not booked:
            sender = await account(
                self.db,
                chain=deposit.chain,
                token=deposit.token,
                address=deposit.from_address,
                kind=LedgerAccountKind.EXTERNAL,
            )
            target = await account(
                self.db,
                chain=deposit.chain,
                token=deposit.token,
                address=deposit.to_address,
                kind=LedgerAccountKind.CUSTODIAL,
                custody_wallet_id=wallet.custody_wallet_id,
            )
            amount = int(deposit.amount_base)
            await self.ledger.post(
                LedgerTxType.DEPOSIT,
                chain=deposit.chain,
                token=deposit.token,
                postings=[Posting(sender, -amount), Posting(target, amount)],
                idempotency_key=f"deposit:{deposit.id}",
                direction=LedgerDirection.INBOUND,
                deposit_id=deposit.id,
                tx_hash=deposit.tx_hash,
                event_index=deposit.event_index,
                explorer_url=get_gateway(deposit.chain).config.explorer_url(deposit.tx_hash),
            )
        await refresh_wallet(self.db, wallet.custody_wallet_id)

    async def _lock(self, invoice_id: uuid.UUID) -> Invoice:
        invoice = await self.db.get(
            Invoice, invoice_id, with_for_update=True, populate_existing=True
        )
        assert invoice is not None
        return invoice

    async def _detected(self, deposit: ChainDeposit) -> None:
        candidate = await candidate_invoice(self.db, deposit)
        if candidate is None or candidate.status not in OPEN_INVOICE_STATUSES:
            return
        if candidate.detected_at is None:
            candidate.detected_at = datetime.now(UTC)
            await self.db.flush()

    async def apply(
        self, deposit: ChainDeposit, invoice: Invoice, *, via_adjustment: bool
    ) -> MatchOutcome:
        """Count the deposit towards `invoice` and act on the result."""
        amount = int(deposit.amount_base)
        received = int(invoice.received_base) + amount
        total = int(invoice.total_base)
        in_time = aware(deposit.block_time) <= aware(invoice.expires_at)
        if invoice.status in OPEN_INVOICE_STATUSES and in_time:
            status = DepositMatchStatus.MATCHED
        elif invoice.status in (InvoiceStatus.EXPIRED, InvoiceStatus.CANCELLED) or not in_time:
            status = DepositMatchStatus.LATE
        else:
            status = DepositMatchStatus.EXCESS

        now = datetime.now(UTC)
        deposit.invoice_id = invoice.id
        deposit.match_status = status
        deposit.matched_at = now
        invoice.received_base = Decimal(received)
        if invoice.detected_at is None:
            invoice.detected_at = now
        await self._capture_refund_address(deposit, invoice)
        await self.db.flush()
        if not via_adjustment:
            await self._post_payment(deposit, invoice)

        if status == DepositMatchStatus.MATCHED:
            if received >= total - await _dust(self.db, invoice):
                await self._paid(invoice, excess=max(received - total, 0))
            else:
                await self._partially_paid(invoice, received, total)
        else:
            self._refund(invoice, amount, status.value)
        refreshed = await self._lock(invoice.id)
        return MatchOutcome(deposit.id, status, invoice.id, refreshed.status)

    async def _capture_refund_address(self, deposit: ChainDeposit, invoice: Invoice) -> None:
        """A payment from the user's connected wallet makes it the refund address (D-44).

        A manual transfer's `from_address` isn't used until the user confirms it.
        """
        if invoice.refund_address is not None:
            return
        if await is_connected(self.db, invoice.user_id, deposit.chain, deposit.from_address):
            invoice.refund_address = deposit.from_address
            invoice.refund_address_source = RefundAddressSource.CONNECTED
            invoice.payer_kind = PayerKind.CONNECTED
        elif invoice.payer_kind is None:
            invoice.payer_kind = PayerKind.MANUAL

    async def _post_payment(self, deposit: ChainDeposit, invoice: Invoice) -> None:
        config = get_gateway(deposit.chain).config
        payer = await account(
            self.db,
            chain=deposit.chain,
            token=deposit.token,
            address=deposit.from_address,
            kind=LedgerAccountKind.EXTERNAL,
        )
        escrow = await account(
            self.db,
            chain=deposit.chain,
            token=deposit.token,
            address=deposit.to_address,
            sub_ref=invoice_sub_ref(invoice.id),
            kind=LedgerAccountKind.CUSTODIAL,
            custody_wallet_id=deposit.custody_wallet_id,
            invoice_id=invoice.id,
        )
        amount = int(deposit.amount_base)
        await self.ledger.post(
            LedgerTxType.INVOICE_PAYMENT,
            chain=deposit.chain,
            token=deposit.token,
            postings=[Posting(payer, -amount), Posting(escrow, amount)],
            idempotency_key=f"deposit:{deposit.id}",
            direction=LedgerDirection.INBOUND,
            invoice_id=invoice.id,
            job_id=invoice.job_id,
            deposit_id=deposit.id,
            tx_hash=deposit.tx_hash,
            event_index=deposit.event_index,
            explorer_url=config.explorer_url(deposit.tx_hash),
        )

    async def _paid(self, invoice: Invoice, *, excess: int) -> None:
        moved = await transition(
            self.db,
            Invoice,
            invoice.id,
            InvoiceStatus.PAID,
            machine=INVOICE_MACHINE,
            from_states=OPEN_INVOICE_STATUSES,
            values={"paid_at": datetime.now(UTC)},
        )
        if not moved:
            return
        job_id = invoice.job_id
        job = await JobService(self.db, self.out).paid(job_id) or await self._running(job_id)
        if job is None:
            # The job ended while the money was on its way: it's refunded.
            self._refund(invoice, int(invoice.received_base), "JOB_ENDED")
            return
        OutboxWriter.add(
            self.db,
            INVOICE_PAID,
            aggregate_type="invoice",
            aggregate_id=invoice.id,
            payload={"invoice_id": str(invoice.id), "job_id": str(job_id)},
        )
        confirmed = {"invoice_id": str(invoice.id), "job_id": str(job_id)}
        await self.out.to_user(invoice.session_id, "PAYMENT_CONFIRMED", confirmed, job_id=job_id)
        await self.out.to_service(
            invoice.session_id, {"type": "PAYMENT_CONFIRMED", "data": confirmed}, job_id=job_id
        )
        if excess > 0:
            self._refund(invoice, excess, "EXCESS")
        await self._card(invoice)

    async def _running(self, job_id: uuid.UUID) -> Job | None:
        """A principal top-up (D-49) is paid while its job is IN_PROGRESS."""
        job = await self.db.get(Job, job_id, populate_existing=True)
        return job if job is not None and job.status == JobStatus.IN_PROGRESS else None

    async def _partially_paid(self, invoice: Invoice, received: int, total: int) -> None:
        await transition(
            self.db,
            Invoice,
            invoice.id,
            InvoiceStatus.PARTIALLY_PAID,
            machine=INVOICE_MACHINE,
            from_states={InvoiceStatus.PENDING},
        )
        await self._extend(invoice)
        job = await self.db.get(Job, invoice.job_id)
        await self.out.to_user(
            invoice.session_id,
            "INVOICE_PARTIALLY_PAID",
            {
                "invoice_id": str(invoice.id),
                "received": money(invoice, received),
                "remaining": money(invoice, total - received),
                "token": invoice.token,
                "expires_at": aware(invoice.expires_at).isoformat(),
            },
            job_id=invoice.job_id,
        )
        await self._card(invoice)
        if job is not None:
            agent = await self.db.get(Agent, invoice.agent_id)
            NotificationSender(self.db).invoice_event(
                "invoice_partially_paid",
                invoice.user_id,
                invoice_id=invoice.id,
                job_id=job.id,
                session_id=job.session_id,
                seq=job.seq,
                agent_name=agent.name if agent else "The agent",
                chain=invoice.chain.value,
                token=invoice.token,
                total=money(invoice, total),
                received=money(invoice, received),
                remaining=money(invoice, total - received),
                expires_at=invoice.expires_at.strftime("%Y-%m-%d %H:%M UTC"),
                session_url=session_url(job.session_id),
            )

    async def _extend(self, invoice: Invoice) -> None:
        """A partly paid invoice stays payable at least
        `invoices.partial_payment_extension_minutes` from now (replaces C-6's "never
        extended" for partly paid invoices)."""
        minutes = await platform_settings.get(self.db, INVOICES_PARTIAL_EXTENSION_MINUTES)
        if not minutes:
            return
        extended = datetime.now(UTC) + timedelta(minutes=minutes)
        if extended > aware(invoice.expires_at):
            invoice.expires_at = extended
            await self.db.flush()

    async def _card(self, invoice: Invoice) -> None:
        """INVOICE_UPDATE for the user agent's invoice card, on final deposits only.

        Provisional: the invoice's state plus a payment request for what's still due.
        The card's shape is settled with the frontend (Phase 13).
        """
        await self.db.refresh(
            invoice, ["status", "received_base", "expires_at", "paid_at", "detected_at"]
        )
        remaining = int(invoice.total_base) - int(invoice.received_base)
        request = None
        if remaining > 0 and invoice.status in OPEN_INVOICE_STATUSES:
            gateway = get_gateway(invoice.chain)
            built = gateway.payment_request(
                deposit_target_of(invoice), Money(remaining, gateway.config.token(invoice.token))
            )
            request = {
                "amount": built.amount,
                "token": built.token,
                "address": built.address,
                "to_ref": built.to_ref or None,
                "uri": built.uri,
            }
        await self.out.to_user(
            invoice.session_id,
            "INVOICE_UPDATE",
            {
                "invoice": serialize_invoice(invoice),
                "payment_request": request,
                "provisional": True,
            },
            job_id=invoice.job_id,
        )

    def _refund(self, invoice: Invoice, amount: int, reason: str) -> None:
        OutboxWriter.add(
            self.db,
            REFUND_REQUESTED,
            aggregate_type="invoice",
            aggregate_id=invoice.id,
            payload={"invoice_id": str(invoice.id), "amount_base": str(amount), "reason": reason},
        )

    async def _orphan(self, deposit: ChainDeposit) -> None:
        deposit.match_status = DepositMatchStatus.ORPHAN
        deposit.matched_at = datetime.now(UTC)
        await self.db.flush()
        payer = await account(
            self.db,
            chain=deposit.chain,
            token=deposit.token,
            address=deposit.from_address,
            kind=LedgerAccountKind.EXTERNAL,
        )
        unmatched = await account(
            self.db,
            chain=deposit.chain,
            token=deposit.token,
            address=deposit.to_address,
            sub_ref=UNMATCHED_SUB_REF,
            kind=LedgerAccountKind.CUSTODIAL,
            custody_wallet_id=deposit.custody_wallet_id,
        )
        amount = int(deposit.amount_base)
        config = get_gateway(deposit.chain).config
        await self.ledger.post(
            LedgerTxType.UNMATCHED_DEPOSIT,
            chain=deposit.chain,
            token=deposit.token,
            postings=[Posting(payer, -amount), Posting(unmatched, amount)],
            idempotency_key=f"deposit:{deposit.id}",
            direction=LedgerDirection.INBOUND,
            deposit_id=deposit.id,
            tx_hash=deposit.tx_hash,
            event_index=deposit.event_index,
            explorer_url=config.explorer_url(deposit.tx_hash),
        )
        AdminNotifier.notify(
            self.db,
            "admin_orphan_deposit",
            MONEY_ROLES,
            {
                "chain": deposit.chain.value,
                "token": deposit.token,
                "amount": format_amount(Money(amount, config.token(deposit.token))),
                "to_address": deposit.to_address,
                "to_ref": deposit.to_ref,
                "from_address": deposit.from_address,
                "tx_hash": deposit.tx_hash,
                "admin_url": f"{settings.FRONTEND_URL.rstrip('/')}/admin/deposits/{deposit.id}",
            },
            about=deposit.id,
        )
        logger.warning("Orphan deposit %s on %s (%s)", deposit.id, deposit.chain, deposit.tx_hash)


class AttachError(ValueError):
    """The deposit can't be attached to that invoice."""


async def attach_orphan(
    db: AsyncSession,
    out: Outbound,
    deposit_id: uuid.UUID,
    invoice_id: uuid.UUID,
    *,
    admin_id: uuid.UUID,
    note: str,
) -> MatchOutcome:
    """An admin attaches an orphan deposit to an invoice: the money moves from the
    `unmatched` sub-account to the invoice's (ADJUSTMENT), then it counts as paid."""
    deposit = await db.get(ChainDeposit, deposit_id, with_for_update=True, populate_existing=True)
    if deposit is None or deposit.match_status != DepositMatchStatus.ORPHAN:
        raise AttachError("Only an orphan deposit can be attached.")
    invoice = await db.get(Invoice, invoice_id, with_for_update=True, populate_existing=True)
    if invoice is None:
        raise AttachError("Invoice not found.")
    target = invoice.deposit_target
    if (
        invoice.chain != deposit.chain
        or invoice.token != deposit.token
        or target is None
        or target.address != deposit.to_address
    ):
        raise AttachError("The invoice isn't paid to this deposit's address.")
    amount = int(deposit.amount_base)
    unmatched = await account(
        db,
        chain=deposit.chain,
        token=deposit.token,
        address=deposit.to_address,
        sub_ref=UNMATCHED_SUB_REF,
        kind=LedgerAccountKind.CUSTODIAL,
        custody_wallet_id=deposit.custody_wallet_id,
    )
    escrow = await account(
        db,
        chain=deposit.chain,
        token=deposit.token,
        address=deposit.to_address,
        sub_ref=invoice_sub_ref(invoice.id),
        kind=LedgerAccountKind.CUSTODIAL,
        custody_wallet_id=deposit.custody_wallet_id,
        invoice_id=invoice.id,
    )
    await LedgerService(db).post(
        LedgerTxType.ADJUSTMENT,
        chain=deposit.chain,
        token=deposit.token,
        postings=[Posting(unmatched, -amount), Posting(escrow, amount)],
        idempotency_key=f"attach:{deposit.id}",
        invoice_id=invoice.id,
        deposit_id=deposit.id,
        metadata={"admin_id": str(admin_id), "note": note, "action": "attach_orphan"},
    )
    deposit.resolved_at = datetime.now(UTC)
    deposit.resolved_by = admin_id
    deposit.resolution_note = note
    return await Matcher(db, out).apply(deposit, invoice, via_adjustment=True)


# ── Runners (each deposit in its own transaction) ─────────────────────────────


async def match_deposit(
    deposit_id: uuid.UUID, *, factory: Factory = AsyncSessionLocal
) -> MatchOutcome:
    """Match one deposit and deliver its protocol messages after commit."""
    async with unit_of_work(factory) as (db, out):
        return await Matcher(db, out).match(deposit_id)


async def _match_ids(ids: list[uuid.UUID], factory: Factory) -> int:
    matched = 0
    for deposit_id in ids:
        try:
            outcome = await match_deposit(deposit_id, factory=factory)
        except Exception:
            logger.exception("Matching deposit %s failed", deposit_id)
            continue
        if outcome.match_status is not None:
            matched += 1
    return matched


async def match_pending(*, factory: Factory = AsyncSessionLocal) -> int:
    """Match FINAL deposits not matched yet, and mark SEEN ones as detected (beat)."""
    async with factory() as db:
        ids = list(
            await db.scalars(
                select(ChainDeposit.id)
                .where(ChainDeposit.match_status == DepositMatchStatus.UNMATCHED)
                .order_by(ChainDeposit.block_time)
                .limit(_BATCH)
            )
        )
    return await _match_ids(ids, factory)


async def match_for_invoice(invoice_id: uuid.UUID, *, factory: Factory = AsyncSessionLocal) -> int:
    """Match unmatched deposits to this invoice's target now (the payment hint)."""
    async with factory() as db:
        target = await db.scalar(
            select(InvoiceDepositTarget).where(InvoiceDepositTarget.invoice_id == invoice_id)
        )
        if target is None:
            return 0
        ids = list(
            await db.scalars(
                select(ChainDeposit.id)
                .where(
                    ChainDeposit.to_address == target.address,
                    ChainDeposit.to_ref.is_(None)
                    if target.to_ref is None
                    else ChainDeposit.to_ref == target.to_ref,
                    ChainDeposit.match_status == DepositMatchStatus.UNMATCHED,
                )
                .order_by(ChainDeposit.block_time)
            )
        )
    return await _match_ids(ids, factory)


async def match_for_address(
    chain: Chain, address: str, *, factory: Factory = AsyncSessionLocal
) -> int:
    """Match unmatched deposits to one address now (a wallet's Refresh, Phase 15)."""
    async with factory() as db:
        ids = list(
            await db.scalars(
                select(ChainDeposit.id)
                .where(
                    ChainDeposit.chain == chain,
                    ChainDeposit.to_address == address,
                    ChainDeposit.match_status == DepositMatchStatus.UNMATCHED,
                )
                .order_by(ChainDeposit.block_time)
            )
        )
    return await _match_ids(ids, factory)


async def expire_due(*, now: datetime | None = None, factory: Factory = AsyncSessionLocal) -> int:
    """Open invoices past expiry → EXPIRED, and their jobs with them (beat).

    Deposits already stored are matched first, so a payment made in time but
    indexed late still counts.
    """
    await match_pending(factory=factory)
    current = now or datetime.now(UTC)
    async with factory() as db:
        ids = list(
            await db.scalars(
                select(Invoice.id)
                .where(
                    Invoice.status.in_(OPEN_INVOICE_STATUSES),
                    Invoice.expires_at <= current,
                )
                .limit(_BATCH)
            )
        )
    expired = 0
    for invoice_id in ids:
        try:
            async with unit_of_work(factory) as (db, out):
                if await _expire_one(db, out, invoice_id):
                    expired += 1
        except Exception:
            logger.exception("Expiring invoice %s failed", invoice_id)
    return expired


async def _expire_one(db: AsyncSession, out: Outbound, invoice_id: uuid.UUID) -> bool:
    invoice = await db.get(Invoice, invoice_id, with_for_update=True, populate_existing=True)
    if invoice is None:
        return False
    if await InvoiceService(db).expire(invoice) is None:
        return False
    data = {"invoice_id": str(invoice.id), "job_id": str(invoice.job_id)}
    await out.to_user(invoice.session_id, "INVOICE_EXPIRED", data, job_id=invoice.job_id)
    await out.to_service(
        invoice.session_id, {"type": "INVOICE_EXPIRED", "data": data}, job_id=invoice.job_id
    )
    job = await db.get(Job, invoice.job_id, populate_existing=True)
    still_open = await db.scalar(
        select(Invoice.id).where(
            Invoice.job_id == invoice.job_id,
            Invoice.status.in_(OPEN_INVOICE_STATUSES),
            Invoice.id != invoice.id,
        )
    )
    if job is not None and job.status == JobStatus.AWAITING_PAYMENT and still_open is None:
        await JobService(db, out).expire(job.id)
    return True


def unmatched_deposits_filter() -> object:
    """The admin deposits queue: orphans and late deposits nobody resolved yet."""
    return or_(
        ChainDeposit.match_status == DepositMatchStatus.ORPHAN,
        ChainDeposit.match_status == DepositMatchStatus.LATE,
    )


__all__ = [
    "AttachError",
    "MatchOutcome",
    "Matcher",
    "attach_orphan",
    "candidate_invoice",
    "expire_due",
    "match_deposit",
    "match_for_invoice",
    "match_pending",
]
