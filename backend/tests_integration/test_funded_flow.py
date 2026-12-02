"""Phase 10 acceptance on real Postgres and Redis (funded services).

- Tier gate: a LEVEL_1 agent can't declare `funding`.
- Promotion: LEVEL_2 with base 500 allows 500; LEVEL_3 with step 50 % allows 750;
  an override for LEVEL_4 wins over the formula.
- Release: a funded job's principal reaches the payout address (minus N) right
  after PAID, with no platform fee; PRINCIPAL_RELEASED reaches the agent; the
  service fee still waits for acceptance.
- Top-up: accepted under the cap, refused over it, including the per-user daily cap.
- Disputes: a dispute on a funded job only splits the service fee.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import delete, func, select, text

from app.admin import accounts
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import (
    PRINCIPAL_CAP_PER_USER_PER_DAY,
    TIER_CAP_BASE,
    TIER_CAP_OVERRIDES,
    TIER_CAP_STEP_PCT,
    platform_settings,
)
from app.models.admin import AdminRole, AdminUser
from app.models.agents import Agent, AgentAction, AgentTier
from app.models.disputes import Dispute, DisputeOutcome, DisputeReason
from app.models.invoices import Invoice, InvoiceItemKind, InvoiceStatus, RefundAddressSource
from app.models.jobs import Job, JobStatus
from app.models.ledger import LedgerEntry
from app.models.payments import SimBalance
from app.models.sessions import MessageDirection, SessionMessage
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.payments.balances import find_drift, sync_all
from app.payments.core.enums import Chain, TransferState
from app.payments.invoices import (
    PRINCIPAL_CAP_EXCEEDED,
    CreatedInvoice,
    InvoiceError,
    InvoiceService,
    ItemRequest,
)
from app.payments.providers.simulated import state
from app.payments.release import resolve_dispute
from app.payments.tiers import TierPolicy, change_tier
from app.services.agent_service import AgentService
from app.services.agent_validator import AgentValidationError
from app.sessions.disputes import DisputeService
from app.sessions.jobs import JobService
from app.sessions.outbound import Outbound
from tests_integration.test_payout_flow import AGENT_ADDRESS, PAYER, drain, world

__all__ = ["world"]  # the fixture: a buyer, an agent payable on Arc, a job, FEES and GAS

S, P, N = 10_000_000, 500_000, 10_000
PR = 100_000_000
REFUND_ADDRESS = "0x" + "77" * 20
SETTINGS = (TIER_CAP_BASE, TIER_CAP_STEP_PCT, TIER_CAP_OVERRIDES, PRINCIPAL_CAP_PER_USER_PER_DAY)


def capabilities(max_principal: str) -> dict[str, Any]:
    return {
        "schema_version": 2,
        "message": "I buy things for you",
        "actions": [
            {
                "command": "summarize",
                "description": "Buys what you ask for",
                "pricing": {"model": "FIXED", "amount": "10", "token": "USDC"},
                "accepted_payment": [{"chain": "ARC", "token": "USDC"}],
                "funding": {
                    "required": True,
                    "max_principal": max_principal,
                    "purpose": "purchase",
                },
            }
        ],
    }


@pytest.fixture
async def finance() -> AsyncIterator[AdminUser]:
    """A FINANCE admin, and the tier settings back to their defaults afterwards."""
    async with AsyncSessionLocal() as db:
        admin = await accounts.create_admin(
            db,
            email=f"fin-{uuid.uuid4().hex[:6]}@ops.io",
            password="admin password 123",
            role=AdminRole.FINANCE,
            actor_id=None,
            via="cli",
        )
        await db.commit()
    yield admin
    async with AsyncSessionLocal() as db:
        keys = ", ".join(f"'{s.key}'" for s in SETTINGS)
        await db.execute(text(f"DELETE FROM platform_settings WHERE key IN ({keys})"))  # noqa: S608
        found = await db.get(AdminUser, admin.id)
        if found is not None:
            found.is_active = False
            found.deleted_at = datetime.now(UTC)
        await db.commit()
    for setting in SETTINGS:
        await platform_settings.invalidate(setting)


async def promote(agent_id: uuid.UUID, tier: AgentTier, admin: AdminUser) -> None:
    async with AsyncSessionLocal() as db:
        who = await db.get(AdminUser, admin.id)
        assert who is not None
        await change_tier(db, agent_id, tier, who, reason="reviewed")
        await db.commit()


async def apply(agent_id: uuid.UUID, max_principal: str) -> None:
    async with AsyncSessionLocal() as db:
        agent = await db.get(Agent, agent_id)
        assert agent is not None
        await AgentService(db).apply_capabilities(agent, capabilities(max_principal))
        await db.commit()


async def invoice(
    job: Job, *, fee: str | None = "10", principal: str | None = "100"
) -> CreatedInvoice:
    items = []
    if fee:
        items.append(ItemRequest(InvoiceItemKind.SERVICE_FEE, fee, "USDC"))
    if principal:
        items.append(ItemRequest(InvoiceItemKind.PRINCIPAL, principal, "USDC"))
    async with AsyncSessionLocal() as db:
        row = await db.get(Job, job.id)
        assert row is not None
        created = await InvoiceService(db).create(
            row, chain=Chain.ARC, items=items, action="summarize", description=None
        )
        if row.status == JobStatus.CREATED:
            row.status = JobStatus.AWAITING_PAYMENT
        created.invoice.refund_address = REFUND_ADDRESS
        created.invoice.refund_address_source = RefundAddressSource.CONFIRMED
        await db.commit()
        return created


async def pay(created: CreatedInvoice, amount: int) -> None:
    async with AsyncSessionLocal() as db:
        sent = await state.record_transfer(
            db,
            chain=Chain.ARC,
            from_address=PAYER,
            to_address=created.target.address,
            to_ref="",
            token="USDC",
            amount=amount,
            external=True,
        )
        await state.credit(db, Chain.ARC, created.target.address, "USDC", amount)
        sent.status = TransferState.CONFIRMED
        sent.confirmed_at = datetime.now(UTC)
        await db.commit()
    await drain()


async def balance(address: str) -> int:
    async with AsyncSessionLocal() as db:
        row = await db.get(SimBalance, (Chain.ARC, address, "USDC"))
        return int(row.balance_base) if row else 0


async def test_tiers_gate_funding_and_set_the_cap(
    world: dict[str, Any], finance: AdminUser
) -> None:
    agent_id = world["agent"].id
    with pytest.raises(AgentValidationError, match="LEVEL_2 or above"):
        await apply(agent_id, "100")

    async with AsyncSessionLocal() as db:
        await platform_settings.set(db, TIER_CAP_BASE, "500", reason="integration")
        await platform_settings.set(db, TIER_CAP_STEP_PCT, "50", reason="integration")
        await platform_settings.set(db, TIER_CAP_OVERRIDES, {"LEVEL_4": "2000"}, reason="t")
        await db.commit()

    await promote(agent_id, AgentTier.LEVEL_2, finance)
    await apply(agent_id, "500")
    with pytest.raises(AgentValidationError, match="cap of 500"):
        await apply(agent_id, "750")
    await promote(agent_id, AgentTier.LEVEL_3, finance)
    await apply(agent_id, "750")
    async with AsyncSessionLocal() as db:
        policy = TierPolicy(db)
        assert await policy.principal_cap(AgentTier.LEVEL_4) == Decimal(2000)
        action = await db.scalar(select(AgentAction).where(AgentAction.agent_id == agent_id))
    assert action is not None and action.funding == {
        "required": True,
        "max_principal": "750",
        "purpose": "purchase",
    }


async def test_a_funded_job_end_to_end(world: dict[str, Any], finance: AdminUser) -> None:
    job, agent_id = world["job"], world["agent"].id
    await promote(agent_id, AgentTier.LEVEL_2, finance)
    await apply(agent_id, "500")

    # Release: principal at once (no platform fee), the service fee waits
    first = await invoice(job)
    await pay(first, S + PR)
    async with AsyncSessionLocal() as db:
        paid = await db.get(Invoice, first.invoice.id)
        (release,) = list(
            await db.scalars(
                select(Transfer).where(Transfer.kind == TransferKind.PRINCIPAL_RELEASE)
            )
        )
        to_agent = list(
            await db.scalars(
                select(SessionMessage.payload).where(
                    SessionMessage.session_id == job.session_id,
                    SessionMessage.direction == MessageDirection.ORC_TO_SA,
                )
            )
        )
    assert paid is not None and paid.status == InvoiceStatus.PAID
    assert (release.status, int(release.amount_base)) == (TransferStatus.CONFIRMED, PR - N)
    assert await balance(AGENT_ADDRESS) == PR - N
    assert any(m.get("type") == "PRINCIPAL_RELEASED" for m in to_agent)

    # Top-ups: under the job cap; over it; over the user's daily cap
    top_up = await invoice(job, fee=None, principal="300")
    await pay(top_up, 300_000_000)
    with pytest.raises(InvoiceError) as over_job:
        await invoice(job, fee=None, principal="100.01")
    assert over_job.value.code == PRINCIPAL_CAP_EXCEEDED
    async with AsyncSessionLocal() as db:
        await platform_settings.set(db, PRINCIPAL_CAP_PER_USER_PER_DAY, "450", reason="t")
        await db.commit()
    with pytest.raises(InvoiceError) as over_day:
        await invoice(job, fee=None, principal="50.01")
    assert "daily limit" in over_day.value.message
    assert await balance(AGENT_ADDRESS) == PR - N + 300_000_000 - N

    # Dispute: only the escrowed service fee is split
    async with AsyncSessionLocal() as db:
        await JobService(db).deliver(job.id, {"message": "bought"})
        disputes = DisputeService(db)
        dispute = await disputes.open(
            job.id, job.buyer_id, reason=DisputeReason.POOR_QUALITY, description="meh"
        )
        await disputes.start_review(dispute.id)
        await db.commit()
    async with AsyncSessionLocal() as db:
        who = await db.get(AdminUser, finance.id)
        assert who is not None
        await resolve_dispute(
            db,
            Outbound(db),
            dispute.id,
            who,
            outcome=DisputeOutcome.FULL_TO_USER,
            agent_amount="0",
            user_amount="10",
            note="refund the fee",
        )
        await db.commit()
    await drain()

    assert await balance(REFUND_ADDRESS) == S - N
    assert await balance(AGENT_ADDRESS) == PR - N + 300_000_000 - N, "principal stays"
    async with AsyncSessionLocal() as db:
        unbalanced = (
            await db.execute(
                select(LedgerEntry.transaction_id)
                .group_by(LedgerEntry.transaction_id)
                .having(func.sum(LedgerEntry.amount_base) != 0)
            )
        ).all()
        await db.execute(delete(Dispute).where(Dispute.job_id == job.id))
        await db.commit()
    assert unbalanced == []
    await sync_all()
    async with AsyncSessionLocal() as db:
        assert await find_drift(db) == []
