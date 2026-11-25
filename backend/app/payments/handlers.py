"""Outbox handlers for invoices and deposits (Phase 7).

- `deposit.observed` → the matcher, in the dispatcher's transaction; its protocol
  messages are delivered after that commits. It is idempotent, so a retry is safe.
- `invoice.paid` → the user's `invoice_paid` and the agent owner's
  `payment_received` notifications. PAYMENT_CONFIRMED itself goes to both agents
  through the session log in the matcher's transaction (GAP-ORC-11).
- `invoice.created` → nothing to do on the simulated chain; Phase 11 starts
  watching the address with the provider here.

`refund.requested` has no handler until Phase 9, so those events wait, pending.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.indexers.sink import DEPOSIT_OBSERVED
from app.models.agents import Agent
from app.models.invoices import Invoice
from app.models.jobs import Job
from app.models.outbox import OutboxEvent
from app.notifications.sender import NotificationSender, session_url
from app.outbox import outbox_handler
from app.payments.invoices import INVOICE_CREATED, INVOICE_PAID, money
from app.payments.matcher import Matcher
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
    """Tell the user their payment arrived and the agent's owner they were paid."""
    invoice = await db.get(Invoice, uuid.UUID(event.payload["invoice_id"]))
    if invoice is None:
        return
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
