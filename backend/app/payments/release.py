"""Paying out escrow: acceptance (D-23), cancel and fail outcomes, dispute
resolution (D-53), and what happens as those transfers confirm.

Release on acceptance (`job.accepted`), for each PAID invoice of the job, in one
database transaction:
1. invoice → RELEASING;
2. ESCROW_RELEASE: S − P − N to the agent's payout address active at release
   time (HELD with PAYOUT_ADDRESS_NOT_READY if there is none or it isn't READY;
   `payout_address.ready` resumes it);
3. PLATFORM_FEE: P + N to FEES, crediting `platform_fee` and `network_fee`.
S, P and N come from the invoice items' snapshot (D-41), never today's settings.

As transfers confirm (`transfer.confirmed`): RELEASING → DISBURSED once its payout
and fee transfers are confirmed, and the job → SETTLED when no invoice is left to
pay out; REFUNDING → REFUNDED likewise. A pooled escrow address goes to COOLDOWN
once the invoice is finished and its sub-account is zero.

Principal (funded services, Phase 10, D-17): on `invoice.paid` the PRINCIPAL line
goes to the agent's payout address at once as PRINCIPAL_RELEASE (PR − N, with the
Phase 9 HELD rules); its N stays at the escrow address in `network_fee_due` for
the sweep once the release confirms. Then PRINCIPAL_RELEASED reaches the service
agent (and the user's chat) and the user gets `principal_released`. The service
fee on the same invoice still waits for acceptance; a principal-only top-up
invoice (D-49) goes RELEASING → DISBURSED with its release. Released principal is
the agent's: refunds and disputes only cover what is still in escrow (D-53).

Dispute resolution: FINANCE or SUPERADMIN splits the escrowed service fee between
the agent and the user; the platform fee is charged on the agent's share only,
and each leg sent loses the network fee N (both go to FEES with the fee
transfer). Zero legs are skipped.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.deps import ensure_role
from app.core.config import settings
from app.core.transitions import transition
from app.models.admin import AdminRole, AdminUser
from app.models.agents import Agent
from app.models.disputes import Dispute, DisputeOutcome, DisputeStatus
from app.models.invoices import Invoice, InvoiceItemKind, InvoiceStatus
from app.models.jobs import CancelOutcome, Job, JobStatus
from app.models.ledger import LedgerTxType
from app.models.payments import PlatformWalletPurpose
from app.models.transfers import (
    HOLD_PAYOUT_ADDRESS,
    OUTGOING_STATUSES,
    PAYOUT_KINDS,
    REFUND_KINDS,
    Transfer,
    TransferKind,
    TransferStatus,
)
from app.notifications.sender import NotificationSender, session_url
from app.payments import approvals
from app.payments.accounts import (
    NETWORK_FEE_SUB_REF,
    PLATFORM_FEE_SUB_REF,
    escrow_account,
    escrow_wallet_of,
    external_account,
    network_fee_due_account,
    placeholder_account,
    platform_account,
    platform_custody,
)
from app.payments.core.enums import Chain, ReadinessStatus
from app.payments.core.money import MoneyError, parse_amount
from app.payments.invoices import (
    INVOICE_MACHINE,
    InvoiceService,
    leg_network_fee_base,
    money,
    principal_base,
    principal_network_fee_base,
    service_fee_base,
    service_network_fee_base,
    service_platform_fee_base,
)
from app.payments.ledger import LedgerService, Posting, confirmed_balance, pending_out
from app.payments.payout import current_address, payout_address_for
from app.payments.refunds import RefundService
from app.payments.registry import get_gateway
from app.payments.transfer_engine import cancel, create_transfer, release_hold, retarget
from app.sessions.errors import InvalidPhaseError, NotFoundError, SessionError
from app.sessions.jobs import JobService
from app.sessions.outbound import Outbound

logger = logging.getLogger(__name__)

RELEASE_KINDS = frozenset({*PAYOUT_KINDS, TransferKind.PLATFORM_FEE})
PRINCIPAL_RELEASED = "PRINCIPAL_RELEASED"
FINISHED_INVOICE_STATUSES = frozenset(
    {
        InvoiceStatus.DISBURSED,
        InvoiceStatus.REFUNDED,
        InvoiceStatus.REFUND_UNCLAIMED,
        InvoiceStatus.EXPIRED,
        InvoiceStatus.CANCELLED,
    }
)


class ResolutionError(SessionError):
    """The resolution's amounts don't work; `code` says why."""

    http_status = 422

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def dashboard_url(agent_id: uuid.UUID) -> str:
    """The owner's payouts page of an agent."""
    return f"{settings.FRONTEND_URL.rstrip('/')}/agent-dashboard/agents/{agent_id}?tab=wallet"


def platform_fee_on(amount_base: int, bps: int) -> int:
    """`round(amount × bps)` in base units, halves up (D-53: the agent's share only)."""
    return (amount_base * bps + 5_000) // 10_000


class ReleaseService:
    """Payouts and their completion, in the caller's transaction."""

    def __init__(self, db: AsyncSession, out: Outbound | None = None) -> None:
        self.db = db
        self.out = out or Outbound(db)

    async def _lock(self, invoice_id: uuid.UUID) -> Invoice:
        invoice = await self.db.get(
            Invoice, invoice_id, with_for_update=True, populate_existing=True
        )
        assert invoice is not None
        return invoice

    async def _paid_invoices(self, job_id: uuid.UUID) -> list[Invoice]:
        ids = list(
            await self.db.scalars(
                select(Invoice.id)
                .where(Invoice.job_id == job_id, Invoice.status == InvoiceStatus.PAID)
                .order_by(Invoice.created_at)
            )
        )
        return [await self._lock(invoice_id) for invoice_id in ids]

    # ── Job outcomes ───────────────────────────────────────────────────────────

    async def release_job(self, job_id: uuid.UUID) -> int:
        """`job.accepted`: release every PAID invoice; settle a job with nothing to pay."""
        released = 0
        for invoice in await self._paid_invoices(job_id):
            if service_fee_base(invoice) > 0 and await self.release_invoice(invoice):
                released += 1
        await self.settle_job(job_id)
        return released

    async def refund_job(self, job_id: uuid.UUID, outcome: CancelOutcome | None) -> int:
        """`job.cancelled` (by its cancel outcome) and `job.failed` (outcome None: the
        service fee back). NO_REFUND pays the agent, who kept working.

        Principal the agent already has (a release in flight or confirmed) isn't
        refundable; a principal release still HELD for a payout address is cancelled,
        and principal never sent goes back to the user with the refund.
        """
        handled = 0
        for invoice in await self._paid_invoices(job_id):
            if outcome == CancelOutcome.NO_REFUND:
                await self.release_principal(invoice.id)
                if service_fee_base(invoice) > 0:
                    handled += int(await self.release_invoice(invoice))
                continue
            released = await self._principal_committed(invoice, cancel_held=True)
            unreleased = principal_base(invoice) - released
            received = int(invoice.received_base) - released
            if outcome == CancelOutcome.REFUND_ALL:
                amount = min(received, int(invoice.total_base) - released)
                reason = outcome.value
            else:
                amount = min(min(service_fee_base(invoice), received) + unreleased, received)
                reason = outcome.value if outcome else "JOB_FAILED"
            if amount <= 0 and service_fee_base(invoice) == 0:
                continue  # a top-up whose principal is the agent's: nothing to refund
            await RefundService(self.db).request(
                invoice, amount, reason, key=f"refund:{invoice.id}:{reason}"
            )
            handled += 1
        return handled

    async def _principal_transfer(self, invoice_id: uuid.UUID) -> Transfer | None:
        transfer: Transfer | None = await self.db.scalar(
            select(Transfer)
            .where(
                Transfer.invoice_id == invoice_id,
                Transfer.kind == TransferKind.PRINCIPAL_RELEASE,
                Transfer.status != TransferStatus.CANCELLED,
            )
            .with_for_update()
        )
        return transfer

    async def _principal_committed(self, invoice: Invoice, *, cancel_held: bool) -> int:
        """The principal that left (or is leaving) escrow for the agent, in base units.

        With `cancel_held`, a release still HELD (never sent) is cancelled first, so
        that principal is refunded instead.
        """
        transfer = await self._principal_transfer(invoice.id)
        if transfer is None:
            return 0
        if cancel_held and transfer.status == TransferStatus.HELD:
            await cancel(self.db, transfer.id, admin_id=None)
            logger.info("Cancelled the held principal release of invoice %s", invoice.id)
            return 0
        return principal_base(invoice)

    # ── Releasing an invoice ───────────────────────────────────────────────────

    async def release_invoice(self, invoice: Invoice) -> bool:
        """PAID → RELEASING with its payout and fee transfers (once)."""
        if not await transition(
            self.db,
            Invoice,
            invoice.id,
            InvoiceStatus.RELEASING,
            machine=INVOICE_MACHINE,
            from_states={InvoiceStatus.PAID},
        ):
            return False
        invoice = await self._lock(invoice.id)
        service = min(service_fee_base(invoice), int(invoice.received_base))
        platform_fee = service_platform_fee_base(invoice)
        network_fee = service_network_fee_base(invoice)
        payout = service - platform_fee - network_fee
        if payout <= 0:  # an underpaid invoice (dust) that no longer covers the fees
            payout = 0
            network_fee = min(network_fee, service)
            platform_fee = service - network_fee
        await self.payout_leg(
            invoice,
            kind=TransferKind.ESCROW_RELEASE,
            ledger_type=LedgerTxType.ESCROW_RELEASE,
            amount=payout,
            network_fee=network_fee,
            key=f"release:{invoice.id}",
        )
        await self.fee_leg(
            invoice, platform_fee=platform_fee, network_fee=network_fee, key=f"fee:{invoice.id}"
        )
        return True

    async def payout_leg(
        self,
        invoice: Invoice,
        *,
        kind: TransferKind,
        ledger_type: LedgerTxType,
        amount: int,
        network_fee: int,
        key: str,
    ) -> Transfer | None:
        """The agent's share to its current payout address, or HELD until it's READY."""
        if amount <= 0:
            return None
        payout = await current_address(self.db, invoice.agent_id, invoice.chain, invoice.token)
        ready = payout is not None and payout.readiness_status == ReadinessStatus.READY
        escrow = await escrow_account(self.db, invoice)
        if payout is not None and ready:
            to_account = await external_account(
                self.db, invoice.chain, invoice.token, payout.address, agent_id=invoice.agent_id
            )
        else:
            to_account = await placeholder_account(
                self.db, invoice.chain, invoice.token, "payout", invoice.agent_id
            )
        transfer = await create_transfer(
            self.db,
            kind=kind,
            source=await escrow_wallet_of(self.db, invoice),
            token=invoice.token,
            to_address=payout.address if payout is not None and ready else "",
            to_ref=None,
            amount_base=amount,
            idempotency_key=key,
            ledger_type=ledger_type,
            from_account=escrow,
            to_account=to_account,
            network_fee_base=network_fee,
            invoice_id=invoice.id,
            job_id=invoice.job_id,
            hold_reason=None if ready else HOLD_PAYOUT_ADDRESS,
            from_sub_ref=escrow.sub_ref,
        )
        if not ready:
            detail = (
                payout.readiness_detail
                if payout is not None
                else f"there is no {invoice.chain.value} {invoice.token} payout address."
            )
            await self.notify_payout(transfer, "payout_held", detail=detail)
        return transfer

    async def fee_leg(
        self, invoice: Invoice, *, platform_fee: int, network_fee: int, key: str
    ) -> Transfer | None:
        """P + N to FEES, credited to `platform_fee` and `network_fee`."""
        total = platform_fee + network_fee
        if total <= 0:
            return None
        escrow = await escrow_account(self.db, invoice)
        fees = await platform_custody(self.db, invoice.chain, PlatformWalletPurpose.FEES)
        postings = [Posting(escrow, -total)]
        for sub_ref, amount in (
            (PLATFORM_FEE_SUB_REF, platform_fee),
            (NETWORK_FEE_SUB_REF, network_fee),
        ):
            if amount > 0:
                target = await platform_account(
                    self.db, invoice.chain, invoice.token, PlatformWalletPurpose.FEES, sub_ref
                )
                postings.append(Posting(target, amount))
        return await create_transfer(
            self.db,
            kind=TransferKind.PLATFORM_FEE,
            source=await escrow_wallet_of(self.db, invoice),
            token=invoice.token,
            to_address=fees.address,
            to_ref=None,
            amount_base=total,
            idempotency_key=key,
            ledger_type=LedgerTxType.PLATFORM_FEE,
            postings=postings,
            network_fee_base=network_fee,
            invoice_id=invoice.id,
            job_id=invoice.job_id,
            from_sub_ref=escrow.sub_ref,
        )

    # ── Principal (funded services) ────────────────────────────────────────────

    async def release_principal(self, invoice_id: uuid.UUID) -> Transfer | None:
        """`invoice.paid`: the PRINCIPAL line, minus its N, to the agent now (D-17).

        Once per invoice. Skipped when the invoice is being refunded (the principal
        goes back with it). A principal-only invoice (a top-up) moves to RELEASING and
        is DISBURSED once the release confirms; a mixed one stays PAID, its service
        fee waiting for acceptance.
        """
        invoice = await self._lock(invoice_id)
        principal = principal_base(invoice)
        if principal <= 0 or invoice.status not in (InvoiceStatus.PAID, InvoiceStatus.RELEASING):
            return None
        existing = await self._principal_transfer(invoice.id)
        if existing is not None:
            return existing
        if service_fee_base(invoice) == 0 and invoice.status == InvoiceStatus.PAID:
            await transition(
                self.db,
                Invoice,
                invoice.id,
                InvoiceStatus.RELEASING,
                machine=INVOICE_MACHINE,
                from_states={InvoiceStatus.PAID},
            )
            invoice = await self._lock(invoice.id)
        network_fee = principal_network_fee_base(invoice)
        return await self.payout_leg(
            invoice,
            kind=TransferKind.PRINCIPAL_RELEASE,
            ledger_type=LedgerTxType.PRINCIPAL_RELEASE,
            amount=principal - network_fee,
            network_fee=network_fee,
            key=f"principal:{invoice.id}",
        )

    async def _principal_released(self, invoice: Invoice, transfer: Transfer) -> None:
        """The release confirmed: its N to `network_fee_due`, then tell everyone."""
        network_fee = int(transfer.network_fee_base)
        if network_fee > 0:
            escrow = await escrow_account(self.db, invoice)
            due = await network_fee_due_account(
                self.db, await escrow_wallet_of(self.db, invoice), invoice.token
            )
            await LedgerService(self.db).post(
                LedgerTxType.ADJUSTMENT,
                chain=invoice.chain,
                token=invoice.token,
                postings=[Posting(escrow, -network_fee), Posting(due, network_fee)],
                idempotency_key=f"principal-fee:{transfer.id}",
                invoice_id=invoice.id,
                job_id=invoice.job_id,
                metadata={"action": "network_fee_due", "reason": "PRINCIPAL_RELEASE"},
            )
        config = get_gateway(transfer.chain).config
        explorer = config.explorer_url(transfer.tx_hash) if transfer.tx_hash else ""
        data = {
            "invoice_id": str(invoice.id),
            "job_id": str(invoice.job_id),
            "chain": invoice.chain.value,
            "token": invoice.token,
            "amount": money(invoice, transfer.amount_base),
            "principal": money(invoice, int(transfer.amount_base) + network_fee),
            "network_fee": money(invoice, network_fee),
            "to_address": transfer.to_address,
            "tx_hash": transfer.tx_hash,
            "explorer_url": explorer,
        }
        message = {"type": PRINCIPAL_RELEASED, "data": data}
        await self.out.to_service(invoice.session_id, message, job_id=invoice.job_id)
        await self.out.to_user(invoice.session_id, PRINCIPAL_RELEASED, data, job_id=invoice.job_id)
        agent = await self.db.get(Agent, invoice.agent_id)
        job = await self.db.get(Job, invoice.job_id)
        NotificationSender(self.db).principal_released(
            invoice.user_id,
            invoice_id=invoice.id,
            job_id=invoice.job_id,
            session_id=invoice.session_id,
            seq=job.seq if job else 0,
            agent_name=agent.name if agent else "The agent",
            chain=data["chain"],
            token=data["token"],
            amount=data["amount"],
            principal=data["principal"],
            network_fee=data["network_fee"],
            explorer_url=explorer,
            session_url=session_url(invoice.session_id),
        )

    # ── Held payouts ───────────────────────────────────────────────────────────

    async def resume_payouts(self, agent_id: uuid.UUID, chain: Chain, token: str) -> int:
        """`payout_address.ready`: send payouts that waited for this address."""
        payout = await payout_address_for(self.db, agent_id, chain, token)
        if payout is None:
            return 0
        held = list(
            await self.db.scalars(
                select(Transfer)
                .join(Invoice, Invoice.id == Transfer.invoice_id)
                .where(
                    Invoice.agent_id == agent_id,
                    Transfer.chain == chain,
                    Transfer.token == token,
                    Transfer.kind.in_(PAYOUT_KINDS),
                    Transfer.status == TransferStatus.HELD,
                    Transfer.hold_reason == HOLD_PAYOUT_ADDRESS,
                )
                .with_for_update(of=Transfer)
            )
        )
        if not held:
            return 0
        to_account = await external_account(
            self.db, chain, token, payout.address, agent_id=agent_id
        )
        for transfer in held:
            await retarget(self.db, transfer, payout.address, to_account)
            await release_hold(self.db, transfer.id)
        logger.info("Resumed %d held payouts of agent %s on %s", len(held), agent_id, chain)
        return len(held)

    async def notify_payout(self, transfer: Transfer, event: str, *, detail: str = "") -> None:
        """`payout_sent` or `payout_held` to the agent's owner."""
        invoice = await self.db.get(Invoice, transfer.invoice_id) if transfer.invoice_id else None
        if invoice is None:
            return
        agent = await self.db.get(Agent, invoice.agent_id)
        job = await self.db.get(Job, invoice.job_id)
        if agent is None:
            return
        config = get_gateway(transfer.chain).config
        NotificationSender(self.db).payout_event(
            event,
            agent.owner_id,
            transfer_id=transfer.id,
            agent_id=agent.id,
            agent_name=agent.name,
            job_id=invoice.job_id,
            seq=job.seq if job else 0,
            chain=transfer.chain.value,
            token=transfer.token,
            amount=money(invoice, transfer.amount_base),
            to_address=transfer.to_address,
            explorer_url=config.explorer_url(transfer.tx_hash) if transfer.tx_hash else "",
            detail=detail,
            dashboard_url=dashboard_url(agent.id),
        )

    # ── As transfers confirm ───────────────────────────────────────────────────

    async def on_confirmed(self, transfer_id: uuid.UUID) -> None:
        """`transfer.confirmed`: notify, advance the invoice and job, free the escrow."""
        transfer = await self.db.get(Transfer, transfer_id, populate_existing=True)
        if transfer is None:
            return
        await approvals.on_transfer_confirmed(self.db, transfer)
        if transfer.invoice_id is None:
            return
        invoice = await self._lock(transfer.invoice_id)
        if transfer.kind == TransferKind.PRINCIPAL_RELEASE:
            await self._principal_released(invoice, transfer)
        if transfer.kind in PAYOUT_KINDS:
            await self.notify_payout(transfer, "payout_sent")
        elif transfer.kind in REFUND_KINDS or transfer.kind == TransferKind.REFUND_RESOLVED:
            await self._notify_refund(invoice, transfer)
        if transfer.kind == TransferKind.REFUND_RESOLVED:
            await transition(
                self.db,
                Invoice,
                invoice.id,
                InvoiceStatus.REFUNDED,
                machine=INVOICE_MACHINE,
                from_states={InvoiceStatus.REFUND_UNCLAIMED},
            )
        await self.settle_invoice(invoice.id)

    async def _notify_refund(self, invoice: Invoice, transfer: Transfer) -> None:
        refunds = RefundService(self.db)
        data = await refunds.notification_data(invoice, int(transfer.amount_base))
        config = get_gateway(transfer.chain).config
        NotificationSender(self.db).refund_event(
            "refund_issued",
            invoice.user_id,
            **data,
            to_address=transfer.to_address,
            explorer_url=config.explorer_url(transfer.tx_hash) if transfer.tx_hash else "",
        )

    async def settle_invoice(self, invoice_id: uuid.UUID) -> InvoiceStatus:
        """RELEASING → DISBURSED and REFUNDING → REFUNDED once nothing is left to send."""
        invoice = await self._lock(invoice_id)
        open_kinds = set(
            await self.db.scalars(
                select(Transfer.kind).where(
                    Transfer.invoice_id == invoice.id, Transfer.status.in_(OUTGOING_STATUSES)
                )
            )
        )
        if invoice.status == InvoiceStatus.RELEASING and not open_kinds & RELEASE_KINDS:
            await transition(
                self.db,
                Invoice,
                invoice.id,
                InvoiceStatus.DISBURSED,
                machine=INVOICE_MACHINE,
                from_states={InvoiceStatus.RELEASING},
            )
            await self.settle_job(invoice.job_id)
        elif invoice.status == InvoiceStatus.REFUNDING and not open_kinds & (
            REFUND_KINDS | {TransferKind.PLATFORM_FEE}
        ):
            await transition(
                self.db,
                Invoice,
                invoice.id,
                InvoiceStatus.REFUNDED,
                machine=INVOICE_MACHINE,
                from_states={InvoiceStatus.REFUNDING},
            )
        invoice = await self._lock(invoice.id)
        await self.free_escrow(invoice)
        return invoice.status

    async def settle_job(self, job_id: uuid.UUID) -> None:
        """An ACCEPTED job with no invoice left to pay out → SETTLED."""
        job = await self.db.get(Job, job_id, populate_existing=True)
        if job is None or job.status != JobStatus.ACCEPTED:
            return
        unsettled = await self.db.scalar(
            select(Invoice.id).where(
                Invoice.job_id == job_id,
                Invoice.status.in_((InvoiceStatus.PAID, InvoiceStatus.RELEASING)),
            )
        )
        if unsettled is None:
            await JobService(self.db, self.out).settle(job_id)

    async def free_escrow(self, invoice: Invoice) -> bool:
        """A finished invoice whose sub-account is empty gives its pooled address back."""
        if invoice.status not in FINISHED_INVOICE_STATUSES:
            return False
        escrow = await escrow_account(self.db, invoice)
        if await confirmed_balance(self.db, escrow.id) != 0:
            return False
        if await pending_out(self.db, escrow.id) != 0:
            return False
        await InvoiceService(self.db).release_target(invoice)
        return True


# ── Dispute resolution (D-53) ─────────────────────────────────────────────────


def _parse(amount: str, invoice: Invoice | None) -> int:
    if invoice is None:
        if amount.strip() not in ("0", "0.0", ""):
            raise ResolutionError("AMOUNTS_MISMATCH", "This job had no payment to split.")
        return 0
    token = get_gateway(invoice.chain).config.token(invoice.token)
    try:
        value = parse_amount(amount, token).amount_base
    except MoneyError as exc:
        raise ResolutionError("INVALID_AMOUNT", f"Invalid amount {amount!r}: {exc}") from exc
    if value < 0:
        raise ResolutionError("INVALID_AMOUNT", "Amounts can't be negative.")
    return value


@dataclass(frozen=True)
class ResolutionPlan:
    """What resolving a dispute with these amounts would move (base units)."""

    invoice: Invoice | None
    escrowed: int
    agent_base: int
    user_base: int
    platform_fee: int
    network_fee: int
    release: int  # what the agent receives
    refund: int  # what the user receives

    def serialize(self) -> dict[str, Any]:
        """The preview, in the invoice's token (display amounts) and base units."""
        invoice = self.invoice

        def shown(base: int) -> str:
            return money(invoice, base) if invoice is not None else "0"

        return {
            "token": invoice.token if invoice else None,
            "chain": invoice.chain.value if invoice else None,
            "escrowed": shown(self.escrowed),
            "agentShare": shown(self.agent_base),
            "userShare": shown(self.user_base),
            "platformFee": shown(self.platform_fee),
            "networkFeePerLeg": shown(self.network_fee),
            "agentReceives": shown(self.release),
            "userReceives": shown(self.refund),
            "escrowedBase": str(self.escrowed),
            "agentReceivesBase": str(self.release),
            "userReceivesBase": str(self.refund),
            "platformFeeBase": str(self.platform_fee),
        }


async def disputed_escrow(
    db: AsyncSession, out: Outbound, dispute: Dispute
) -> tuple[Invoice | None, int]:
    """The invoice whose service fee is disputed, and how much of it is in escrow.

    Only the escrowed service fee is disputed: released principal is the agent's, and
    a top-up (principal only) has no service fee (D-53)."""
    job = await db.get(Job, dispute.job_id, populate_existing=True)
    assert job is not None
    service = ReleaseService(db, out)
    invoices = [i for i in await service._paid_invoices(job.id) if service_fee_base(i) > 0]
    if len(invoices) > 1:
        raise ResolutionError(
            "MULTIPLE_INVOICES", "The job has several paid invoices; resolve them by hand."
        )
    invoice = invoices[0] if invoices else None
    escrowed = min(service_fee_base(invoice), int(invoice.received_base)) if invoice else 0
    return invoice, escrowed


async def plan_resolution(
    db: AsyncSession,
    out: Outbound,
    dispute: Dispute,
    *,
    outcome: DisputeOutcome,
    agent_amount: str,
    user_amount: str,
) -> ResolutionPlan:
    """Check the amounts against the escrowed service fee and work out each leg.

    Raises ResolutionError when they don't add up, don't match the outcome, or a share
    is smaller than the fees taken from it. Moves nothing."""
    invoice, escrowed = await disputed_escrow(db, out, dispute)
    agent_base = _parse(agent_amount, invoice)
    user_base = _parse(user_amount, invoice)
    if agent_base + user_base != escrowed:
        shown = money(invoice, escrowed) if invoice else "0"
        raise ResolutionError(
            "AMOUNTS_MISMATCH",
            f"The agent's and the user's amounts must add up to the escrowed {shown}.",
        )
    expected = {
        DisputeOutcome.FULL_TO_AGENT: user_base == 0,
        DisputeOutcome.FULL_TO_USER: agent_base == 0,
        DisputeOutcome.SPLIT: agent_base > 0 and user_base > 0,
    }
    if escrowed and not expected[outcome]:
        raise ResolutionError("OUTCOME_MISMATCH", f"The amounts don't match {outcome.value}.")
    platform_fee = network_fee = release = refund = 0
    if invoice is not None:
        bps = next(
            (i.fee_rate_bps for i in invoice.items if i.kind == InvoiceItemKind.SERVICE_FEE), 0
        )
        platform_fee = platform_fee_on(agent_base, bps)
        network_fee = leg_network_fee_base(invoice)
        release = agent_base - platform_fee - network_fee if agent_base else 0
        refund = user_base - network_fee if user_base else 0
        if (agent_base and release <= 0) or (user_base and refund <= 0):
            raise ResolutionError(
                "LEG_TOO_SMALL", "A share must be bigger than the fees taken from it."
            )
    return ResolutionPlan(
        invoice, escrowed, agent_base, user_base, platform_fee, network_fee, release, refund
    )


async def resolve_dispute(
    db: AsyncSession,
    out: Outbound,
    dispute_id: uuid.UUID,
    admin: AdminUser,
    *,
    outcome: DisputeOutcome,
    agent_amount: str,
    user_amount: str,
    note: str,
) -> Dispute:
    """Split the escrowed service fee and move the money (one transaction)."""
    ensure_role(admin, AdminRole.FINANCE, AdminRole.SUPERADMIN)
    dispute = await db.get(Dispute, dispute_id, with_for_update=True, populate_existing=True)
    if dispute is None:
        raise NotFoundError("Dispute not found.")
    if dispute.status != DisputeStatus.UNDER_REVIEW:
        raise InvalidPhaseError("Only a dispute under review can be resolved.")
    job = await db.get(Job, dispute.job_id, populate_existing=True)
    assert job is not None
    plan = await plan_resolution(
        db, out, dispute, outcome=outcome, agent_amount=agent_amount, user_amount=user_amount
    )
    invoice, agent_base, user_base = plan.invoice, plan.agent_base, plan.user_base
    platform_fee = plan.platform_fee
    if invoice is not None:
        await _resolve_money(
            db,
            ReleaseService(db, out),
            invoice,
            dispute,
            agent_base,
            user_base,
            plan.release,
            plan.refund,
            platform_fee,
        )

    dispute.status = DisputeStatus.RESOLVED
    dispute.outcome = outcome
    dispute.invoice_id = invoice.id if invoice else dispute.invoice_id
    dispute.agent_amount_base = agent_base
    dispute.user_amount_base = user_base
    dispute.platform_fee_base = platform_fee
    dispute.resolved_by_admin_id = admin.id
    dispute.resolution_note = note
    dispute.resolved_at = datetime.now(UTC)
    await db.flush()
    await JobService(db, out).mark_resolved(job.id)
    await _notify_resolved(db, job, dispute, invoice)
    return dispute


async def _resolve_money(
    db: AsyncSession,
    service: ReleaseService,
    invoice: Invoice,
    dispute: Dispute,
    agent_base: int,
    user_base: int,
    release: int,
    refund: int,
    platform_fee: int,
) -> None:
    network_fee = leg_network_fee_base(invoice)
    legs = int(agent_base > 0) + int(user_base > 0)
    target = InvoiceStatus.RELEASING if agent_base else InvoiceStatus.REFUNDING
    if not await transition(
        db,
        Invoice,
        invoice.id,
        target,
        machine=INVOICE_MACHINE,
        from_states={InvoiceStatus.PAID},
    ):
        raise InvalidPhaseError("The invoice changed state; try again.")
    invoice = await service._lock(invoice.id)
    if agent_base:
        await service.payout_leg(
            invoice,
            kind=TransferKind.DISPUTE_RELEASE,
            ledger_type=LedgerTxType.DISPUTE_RELEASE,
            amount=release,
            network_fee=network_fee,
            key=f"dispute-release:{dispute.id}",
        )
    if user_base:
        await RefundService(db).send(
            invoice,
            refund,
            kind=TransferKind.DISPUTE_REFUND,
            ledger_type=LedgerTxType.DISPUTE_REFUND,
            key=f"dispute-refund:{dispute.id}",
            whole=not agent_base,
            network_fee=network_fee,
        )
    await service.fee_leg(
        invoice,
        platform_fee=platform_fee,
        network_fee=network_fee * legs,
        key=f"dispute-fee:{dispute.id}",
    )


async def _notify_resolved(
    db: AsyncSession, job: Job, dispute: Dispute, invoice: Invoice | None
) -> None:
    agent = await db.get(Agent, job.agent_id)
    data: dict[str, Any] = {
        "dispute_id": dispute.id,
        "job_id": job.id,
        "seq": job.seq,
        "agent_name": agent.name if agent else "The agent",
        "outcome": dispute.outcome.value if dispute.outcome else "",
        "agent_amount": money(invoice, dispute.agent_amount_base or 0) if invoice else "0",
        "user_amount": money(invoice, dispute.user_amount_base or 0) if invoice else "0",
        "token": invoice.token if invoice else "USDC",
        "note": dispute.resolution_note or "",
    }
    sender = NotificationSender(db)
    sender.dispute_resolved(job.buyer_id, **data)
    if agent is not None:
        sender.dispute_resolved(agent.owner_id, **data)


__all__ = [
    "FINISHED_INVOICE_STATUSES",
    "PRINCIPAL_RELEASED",
    "RELEASE_KINDS",
    "ReleaseService",
    "ResolutionError",
    "ResolutionPlan",
    "disputed_escrow",
    "plan_resolution",
    "platform_fee_on",
    "resolve_dispute",
]
