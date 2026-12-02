"""Phase 9 acceptance on real Postgres and Redis.

- Accept: the agent gets S − P − N at its payout address, FEES gets P + N on its
  sub-accounts, the escrow sub-account ends at 0, the invoice is DISBURSED and the
  job SETTLED; every ledger transaction balances and the chain reconciles.
- Two workers releasing the same job at once create one release.
- The four-eyes rule holds in the database itself.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.admin import accounts
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import SIM_CONFIRM_DELAY_SECONDS, platform_settings
from app.indexers.base import DepositWriter
from app.indexers.simulated import SimulatedIndexer
from app.models.admin import AdminRole, AdminUser
from app.models.agents import Agent, AgentAction, AgentStatus
from app.models.approvals import ApprovalKind, ApprovalRequest, ApprovalStatus
from app.models.invoices import Invoice, InvoiceItemKind, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.ledger import LedgerAccount, LedgerEntry
from app.models.payments import AgentPayoutAddress, CustodyWallet, PlatformWalletPurpose, SimBalance
from app.models.sessions import Session, SessionPhase
from app.models.transfers import Transfer, TransferKind
from app.models.users import User, UserRole, UserStatus
from app.outbox.dispatcher import dispatch_pending
from app.payments.balances import find_drift, sync_all
from app.payments.core.enums import Chain, ReadinessStatus, TransferState
from app.payments.custody.service import bootstrap_platform
from app.payments.invoices import InvoiceService, ItemRequest
from app.payments.network_fees import invalidate, set_network_fee
from app.payments.providers.simulated import state
from app.payments.release import ReleaseService
from app.payments.transfer_engine import run_settlement
from app.sessions.jobs import JobService
from tests_integration.test_chain_core import wipe_payments

AGENT_ADDRESS = "0x52908400098527886E0F7030069857D2E4169EE7"
PAYER = "0x" + "11" * 20
S, P, N = 10_000_000, 500_000, 10_000


@pytest.fixture
async def world() -> AsyncIterator[dict[str, Any]]:
    """A buyer, an agent payable on Arc, a job, and Arc's FEES and GAS wallets."""
    await wipe_payments()
    async with AsyncSessionLocal() as db:
        await platform_settings.set(db, SIM_CONFIRM_DELAY_SECONDS, 0, reason="integration")
        buyer = User(
            email=f"{uuid.uuid4().hex[:8]}@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE
        )
        owner = User(
            email=f"{uuid.uuid4().hex[:8]}@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE
        )
        db.add_all([buyer, owner])
        await db.flush()
        agent = Agent(
            owner_id=owner.id,
            name="Payee",
            slug=f"payee-{uuid.uuid4().hex[:8]}",
            description="d",
            base_url=f"https://{uuid.uuid4().hex[:8]}.example.com",
            status=AgentStatus.ACTIVE,
            categories=[],
            tags=[],
            pricing_summary={},
        )
        db.add(agent)
        await db.flush()
        db.add_all(
            [
                AgentAction(
                    agent_id=agent.id,
                    name="summarize",
                    description="d",
                    pricing={"model": "FIXED", "amount": "10", "token": "USDC"},
                    accepted_payment=[{"chain": "ARC", "token": "USDC"}],
                ),
                AgentPayoutAddress(
                    agent_id=agent.id,
                    chain=Chain.ARC,
                    token="USDC",
                    address=AGENT_ADDRESS,
                    readiness_status=ReadinessStatus.READY,
                ),
            ]
        )
        session = Session(
            user_id=buyer.id, agent_id=agent.id, phase=SessionPhase.IN_JOB, payment_chain="ARC"
        )
        db.add(session)
        await db.flush()
        job = Job(
            session_id=session.id,
            seq=1,
            buyer_id=buyer.id,
            agent_id=agent.id,
            action="summarize",
            arguments={},
            status=JobStatus.CREATED,
        )
        db.add(job)
        wallets = await bootstrap_platform(db, Chain.ARC)
        gas = next(w for w in wallets if w.purpose == PlatformWalletPurpose.GAS)
        gas_custody = await db.get(CustodyWallet, gas.custody_wallet_id)
        assert gas_custody is not None
        await state.fund(db, Chain.ARC, gas_custody.address, "USDC", 50_000_000)
        await set_network_fee(db, chain=Chain.ARC, token="USDC", amount_base=N, by=None, reason="t")
        await db.commit()
    await invalidate(Chain.ARC, "USDC")
    yield {"buyer": buyer, "owner": owner, "agent": agent, "session": session, "job": job}
    await wipe_payments()
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Session).where(Session.id == session.id))
        await db.execute(delete(Agent).where(Agent.id == agent.id))
        await db.execute(delete(User).where(User.id.in_([buyer.id, owner.id])))
        await db.commit()


async def drain(rounds: int = 8) -> None:
    for _ in range(rounds):
        await run_settlement()
        await SimulatedIndexer(Chain.ARC, AsyncSessionLocal).sweep(DepositWriter(AsyncSessionLocal))
        await dispatch_pending()


async def pay_and_deliver(job: Job) -> Invoice:
    """Invoice, an outside payment, delivery: the job waits for acceptance."""
    async with AsyncSessionLocal() as db:
        row = await db.get(Job, job.id)
        assert row is not None
        created = await InvoiceService(db).create(
            row,
            chain=Chain.ARC,
            items=[ItemRequest(InvoiceItemKind.SERVICE_FEE, "10", "USDC")],
            action="summarize",
            description=None,
        )
        row.status = JobStatus.AWAITING_PAYMENT
        sent = await state.record_transfer(
            db,
            chain=Chain.ARC,
            from_address=PAYER,
            to_address=created.target.address,
            to_ref="",
            token="USDC",
            amount=S,
            external=True,
        )
        await state.credit(db, Chain.ARC, created.target.address, "USDC", S)
        sent.status = TransferState.CONFIRMED
        sent.confirmed_at = datetime.now(UTC)
        await db.commit()
    await drain(rounds=2)
    async with AsyncSessionLocal() as db:
        await JobService(db).deliver(job.id, {"message": "done"})
        await db.commit()
    return created.invoice


async def test_acceptance_releases_and_reconciles(world: dict[str, Any]) -> None:
    invoice = await pay_and_deliver(world["job"])
    async with AsyncSessionLocal() as db:
        await JobService(db).accept(world["job"].id)
        await db.commit()
    await drain()

    async with AsyncSessionLocal() as db:
        paid = await db.get(Invoice, invoice.id)
        job = await db.get(Job, world["job"].id)
        agent_balance = await db.get(SimBalance, (Chain.ARC, AGENT_ADDRESS, "USDC"))
        sub_accounts = {
            row.sub_ref: int(row.balance_base)
            for row in await db.scalars(
                select(LedgerAccount).where(
                    LedgerAccount.sub_ref.in_(
                        ["platform_fee", "network_fee", f"invoice:{invoice.id}"]
                    )
                )
            )
        }
        unbalanced = (
            await db.execute(
                select(LedgerEntry.transaction_id)
                .group_by(LedgerEntry.transaction_id)
                .having(func.sum(LedgerEntry.amount_base) != 0)
            )
        ).all()
    assert paid is not None and job is not None and agent_balance is not None
    assert (paid.status, job.status) == (InvoiceStatus.DISBURSED, JobStatus.SETTLED)
    assert int(agent_balance.balance_base) == S - P - N
    assert sub_accounts == {"platform_fee": P, "network_fee": N, f"invoice:{invoice.id}": 0}
    assert unbalanced == []
    await sync_all()
    async with AsyncSessionLocal() as db:
        assert await find_drift(db) == []


async def test_two_workers_release_a_job_once(world: dict[str, Any]) -> None:
    await pay_and_deliver(world["job"])
    async with AsyncSessionLocal() as db:
        await JobService(db).accept(world["job"].id)
        await db.commit()

    async def release() -> int:
        async with AsyncSessionLocal() as db:
            released = await ReleaseService(db).release_job(world["job"].id)
            await asyncio.sleep(0.1)
            await db.commit()
            return released

    results = sorted(await asyncio.gather(release(), release()))

    assert results == [0, 1]
    async with AsyncSessionLocal() as db:
        count = await db.scalar(
            select(func.count())
            .select_from(Transfer)
            .where(Transfer.kind == TransferKind.ESCROW_RELEASE)
        )
    assert count == 1


async def test_an_admin_cannot_approve_their_own_request() -> None:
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
    try:
        async with AsyncSessionLocal() as db:
            db.add(
                ApprovalRequest(
                    kind=ApprovalKind.LEDGER_ADJUSTMENT,
                    payload={},
                    status=ApprovalStatus.APPROVED,
                    requested_by=admin.id,
                    approved_by=admin.id,
                )
            )
            with pytest.raises(IntegrityError):
                await db.commit()
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(
                delete(ApprovalRequest).where(ApprovalRequest.requested_by == admin.id)
            )
            found = await db.get(AdminUser, admin.id)
            if found is not None:
                found.is_active = False
                found.deleted_at = datetime.now(UTC)
            await db.commit()
