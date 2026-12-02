"""Outbox handlers for invoices, deposits, payouts and refunds (Phases 7 and 9).

- `deposit.observed` → the matcher, in the dispatcher's transaction; its protocol
  messages are delivered after that commits. It is idempotent, so a retry is safe.
- `invoice.paid` → the user's `invoice_paid` and the agent owner's
  `payment_received` notifications, and the PRINCIPAL line (funded services,
  Phase 10) released to the agent at once. PAYMENT_CONFIRMED itself goes to both
  agents through the session log in the matcher's transaction (GAP-ORC-11).
- `invoice.created` → nothing to do on the simulated chain; Phase 11 starts
  watching the address with the provider here.

Phase 9, each in the dispatcher's transaction (atomic with `processed_at`):
- `job.accepted` → release the job's PAID invoices (`ReleaseService.release_job`).
- `job.cancelled` → refund by the cancel outcome (NO_REFUND pays the agent).
- `job.failed` → refund the service fee.
- `refund.requested` (EXCESS, LATE, PARTIAL, JOB_ENDED) → `RefundService.request`.
- `transfer.confirmed` → notifications, DISBURSED / REFUNDED, SETTLED, escrow freed.
- `transfer.held` → the agent's owner hears their payout address can't receive.
- `payout_address.ready` → held payouts for that agent and chain resume.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.indexers.sink import DEPOSIT_OBSERVED
from app.models.agents import Agent
from app.models.invoices import Invoice
from app.models.jobs import CancelOutcome, Job
from app.models.outbox import OutboxEvent
from app.models.transfers import PAYOUT_KINDS, Transfer
from app.notifications.sender import NotificationSender, session_url
from app.outbox import outbox_handler
from app.payments.core.enums import Chain
from app.payments.invoices import INVOICE_CREATED, INVOICE_PAID, REFUND_REQUESTED, money
from app.payments.matcher import Matcher
from app.payments.payout import PAYOUT_ADDRESS_READY, check_readiness, current_address
from app.payments.refunds import RefundService
from app.payments.release import ReleaseService
from app.payments.transfer_engine import TRANSFER_CONFIRMED, TRANSFER_HELD
from app.sessions.jobs import JOB_ACCEPTED, JOB_CANCELLED, JOB_FAILED
from app.sessions.outbound import Outbound, deliver_after_commit

logger = logging.getLogger(__name__)


@outbox_handler(DEPOSIT_OBSERVED)
async def on_deposit_observed(db: AsyncSession, event: OutboxEvent) -> None:
    """Match the deposit in the dispatcher's transaction (atomic with `processed_at`);
    its protocol messages are delivered once that commits."""
    out = Outbound(db)
    await Matcher(db, out).match(uuid.UUID(event.payload["deposit_id"]))
    deliver_after_commit(db, out)


@outbox_handler(INVOICE_CREATED)
async def on_invoice_created(db: AsyncSession, event: OutboxEvent) -> None:
    """Nothing to subscribe to yet: indexers watch every escrow address (Phase 11: providers)."""
    del db
    logger.debug(
        "Invoice %s created on %s", event.payload.get("invoice_id"), event.payload.get("chain")
    )


@outbox_handler(INVOICE_PAID)
async def on_invoice_paid(db: AsyncSession, event: OutboxEvent) -> None:
    """Tell the user their payment arrived and the agent's owner they were paid;
    send a funded job's principal to the agent now (D-17)."""
    invoice = await db.get(Invoice, uuid.UUID(event.payload["invoice_id"]))
    if invoice is None:
        return
    out = Outbound(db)
    await ReleaseService(db, out).release_principal(invoice.id)
    deliver_after_commit(db, out)
    job = await db.get(Job, invoice.job_id)
    agent = await db.get(Agent, invoice.agent_id)
    if job is None or agent is None:
        return
    data = {
        "invoice_id": invoice.id,
        "job_id": job.id,
        "session_id": job.session_id,
        "seq": job.seq,
        "agent_name": agent.name,
        "chain": invoice.chain.value,
        "token": invoice.token,
        "total": money(invoice, invoice.total_base),
        "received": money(invoice, invoice.received_base),
        "remaining": "0",
        "expires_at": invoice.expires_at.strftime("%Y-%m-%d %H:%M UTC"),
        "session_url": session_url(job.session_id),
    }
    sender = NotificationSender(db)
    sender.invoice_event("invoice_paid", invoice.user_id, **data)
    sender.payment_received(agent.owner_id, **data)


# ── Phase 9: payouts and refunds ──────────────────────────────────────────────


@outbox_handler(JOB_ACCEPTED)
async def on_job_accepted(db: AsyncSession, event: OutboxEvent) -> None:
    """Release the job's escrow to the agent and the platform (D-23)."""
    out = Outbound(db)
    await ReleaseService(db, out).release_job(uuid.UUID(event.payload["job_id"]))
    deliver_after_commit(db, out)


@outbox_handler(JOB_CANCELLED)
async def on_job_cancelled(db: AsyncSession, event: OutboxEvent) -> None:
    """Refund by the cancel outcome (REFUND_ALL, REFUND_SERVICE_FEE), or pay the agent
    (NO_REFUND)."""
    out = Outbound(db)
    outcome = CancelOutcome(event.payload["outcome"])
    await ReleaseService(db, out).refund_job(uuid.UUID(event.payload["job_id"]), outcome)
    deliver_after_commit(db, out)


@outbox_handler(JOB_FAILED)
async def on_job_failed(db: AsyncSession, event: OutboxEvent) -> None:
    """The agent failed the job: the service fee goes back."""
    out = Outbound(db)
    await ReleaseService(db, out).refund_job(uuid.UUID(event.payload["job_id"]), None)
    deliver_after_commit(db, out)


@outbox_handler(REFUND_REQUESTED)
async def on_refund_requested(db: AsyncSession, event: OutboxEvent) -> None:
    """An excess, late or partial deposit, or a payment for a job that ended."""
    invoice = await db.get(
        Invoice,
        uuid.UUID(event.payload["invoice_id"]),
        with_for_update=True,
        populate_existing=True,
    )
    if invoice is None:
        return
    await RefundService(db).request(
        invoice,
        int(event.payload["amount_base"]),
        str(event.payload["reason"]),
        key=f"refund:{event.id}",
    )


@outbox_handler(TRANSFER_CONFIRMED)
async def on_transfer_confirmed(db: AsyncSession, event: OutboxEvent) -> None:
    """Advance whatever the transfer was part of."""
    out = Outbound(db)
    await ReleaseService(db, out).on_confirmed(uuid.UUID(event.payload["transfer_id"]))
    deliver_after_commit(db, out)


@outbox_handler(TRANSFER_HELD)
async def on_transfer_held(db: AsyncSession, event: OutboxEvent) -> None:
    """A sent payout bounced off an address that can't receive: mark the address
    NOT_READY (so the owner's recheck to READY resumes it) and tell the owner."""
    transfer = await db.get(Transfer, uuid.UUID(event.payload["transfer_id"]))
    if transfer is None or transfer.kind not in PAYOUT_KINDS or transfer.invoice_id is None:
        return
    invoice = await db.get(Invoice, transfer.invoice_id)
    if invoice is not None:
        payout = await current_address(db, invoice.agent_id, transfer.chain, transfer.token)
        if payout is not None and payout.address == transfer.to_address:
            await check_readiness(db, payout)
    await ReleaseService(db).notify_payout(
        transfer, "payout_held", detail=str(event.payload.get("detail") or "")
    )


@outbox_handler(PAYOUT_ADDRESS_READY)
async def on_payout_address_ready(db: AsyncSession, event: OutboxEvent) -> None:
    """Send the payouts that waited for this agent's address."""
    await ReleaseService(db).resume_payouts(
        uuid.UUID(event.payload["agent_id"]),
        Chain(event.payload["chain"]),
        str(event.payload["token"]),
    )
