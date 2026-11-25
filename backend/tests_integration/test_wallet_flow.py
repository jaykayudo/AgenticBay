"""Phase 8 acceptance on real Postgres and Redis.

- DEMO flow: a user creates a platform wallet, funds it with /dev/simulate/fund, sees
  the balance after the poll, pays an invoice with pay_invoice; the PAY_INVOICE
  transfer confirms and the matcher marks it PAID; ledger, transfer and invoice agree.
- Concurrency: two pay_invoice calls, or two withdrawals, at the same time can't
  spend the same money.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, func, select

from app.api.dependencies.caller import get_caller_user
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import SIM_CONFIRM_DELAY_SECONDS, platform_settings
from app.indexers.base import DepositWriter
from app.indexers.simulated import SimulatedIndexer
from app.main import app
from app.models.agents import Agent, AgentAction, AgentStatus
from app.models.invoices import Invoice, InvoiceItemKind, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.ledger import LedgerEntry, LedgerTransaction, LedgerTxStatus
from app.models.payments import AgentPayoutAddress
from app.models.sessions import Session, SessionPhase
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.models.users import User, UserRole, UserStatus
from app.outbox.dispatcher import dispatch_pending
from app.payments.balances import find_drift, sync_all
from app.payments.core.enums import Chain, ReadinessStatus
from app.payments.invoices import InvoiceService, ItemRequest
from app.payments.pay import PaymentActor, PaymentAuthorizationService
from app.payments.platform_wallets import WalletError, withdraw
from app.payments.transfer_engine import run_settlement
from tests_integration.test_chain_core import wipe_payments

OUTSIDE = "0x" + "66" * 20


@pytest.fixture
async def world() -> AsyncIterator[dict[str, Any]]:
    """A buyer, an agent payable on Arc with a FIXED action, and two jobs to invoice."""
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
                    pricing={"model": "FIXED", "amount": "6", "token": "USDC"},
                    accepted_payment=[{"chain": "ARC", "token": "USDC"}],
                ),
                AgentPayoutAddress(
                    agent_id=agent.id,
                    chain=Chain.ARC,
                    token="USDC",
                    address="0x52908400098527886E0F7030069857D2E4169EE7",
                    readiness_status=ReadinessStatus.READY,
                ),
            ]
        )
        session = Session(
            user_id=buyer.id, agent_id=agent.id, phase=SessionPhase.IN_JOB, payment_chain="ARC"
        )
        db.add(session)
        await db.flush()
        jobs = []
        for seq in (1, 2):
            job = Job(
                session_id=session.id,
                seq=seq,
                buyer_id=buyer.id,
                agent_id=agent.id,
                action="summarize",
                arguments={},
                status=JobStatus.CREATED,
            )
            db.add(job)
            jobs.append(job)
        await db.commit()
        ids = {"buyer": buyer, "owner": owner, "agent": agent, "session": session, "jobs": jobs}
    yield ids
    await wipe_payments()
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Session).where(Session.id == session.id))
        await db.execute(delete(Agent).where(Agent.id == agent.id))
        await db.execute(delete(User).where(User.id.in_([buyer.id, owner.id])))
        await db.commit()


async def _invoice(job: Job, amount: str = "6") -> Invoice:
    async with AsyncSessionLocal() as db:
        row = await db.get(Job, job.id)
        assert row is not None
        created = await InvoiceService(db).create(
            row,
            chain=Chain.ARC,
            items=[ItemRequest(InvoiceItemKind.SERVICE_FEE, amount, "USDC")],
            action="summarize",
            description=None,
        )
        row.status = JobStatus.AWAITING_PAYMENT
        await db.commit()
        return created.invoice


async def _wallet(buyer: User, amount: str = "10") -> dict[str, Any]:
    """Create and fund a platform wallet through the API, then poll balances."""
    app.dependency_overrides[get_caller_user] = lambda: buyer
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as http:
            created = await http.post("/api/wallets/platform", json={"chain": "ARC"})
            assert created.status_code == 201, created.text
            wallet = created.json()
            funded = await http.post(
                "/api/dev/simulate/fund",
                json={
                    "chain": "ARC",
                    "address": wallet["address"],
                    "token": "USDC",
                    "amount": amount,
                },
            )
            assert funded.status_code == 200, funded.text
            await SimulatedIndexer(Chain.ARC, AsyncSessionLocal).sweep(
                DepositWriter(AsyncSessionLocal)
            )
            await dispatch_pending()  # the faucet deposit → TOPUP
            assert await sync_all() >= 1
            listed = await http.get("/api/wallets")
    finally:
        app.dependency_overrides.clear()
    (row,) = listed.json()["platform"]
    return row


async def test_a_platform_wallet_pays_an_invoice(world: dict[str, Any]) -> None:
    wallet = await _wallet(world["buyer"])
    assert (wallet["activationStatus"], wallet["spendable"]) == ("ACTIVE", "10")
    invoice = await _invoice(world["jobs"][0])

    async with AsyncSessionLocal() as db:
        result = await PaymentAuthorizationService(db).pay_invoice(
            world["buyer"], invoice.id, PaymentActor.USER_UI
        )
        await db.commit()
    await run_settlement()
    await SimulatedIndexer(Chain.ARC, AsyncSessionLocal).sweep(DepositWriter(AsyncSessionLocal))
    await dispatch_pending()  # deposit.observed → matcher (confirms the transfer, PAID)
    await dispatch_pending()

    async with AsyncSessionLocal() as db:
        paid = await db.get(Invoice, invoice.id)
        transfer = await db.get(Transfer, result.transfer_id)
        booking = await db.get(LedgerTransaction, transfer.ledger_transaction_id)
        unbalanced = (
            await db.execute(
                select(LedgerEntry.transaction_id)
                .group_by(LedgerEntry.transaction_id)
                .having(func.sum(LedgerEntry.amount_base) != 0)
            )
        ).all()
        job = await db.get(Job, world["jobs"][0].id)
        drift = await find_drift(db)
    assert paid.status == InvoiceStatus.PAID and job.status == JobStatus.IN_PROGRESS
    assert (
        transfer.status == TransferStatus.CONFIRMED and booking.status == LedgerTxStatus.CONFIRMED
    )
    assert int(paid.received_base) == int(transfer.amount_base) == 6_000_000
    assert unbalanced == [] and drift == []


async def test_concurrent_payments_cannot_overspend(world: dict[str, Any]) -> None:
    await _wallet(world["buyer"])
    first, second = [await _invoice(job) for job in world["jobs"]]

    async def attempt(invoice: Invoice) -> str:
        async with AsyncSessionLocal() as db:
            try:
                result = await PaymentAuthorizationService(db).pay_invoice(
                    world["buyer"], invoice.id, PaymentActor.USER_UI
                )
            except WalletError as exc:
                return exc.code
            await asyncio.sleep(0.2)  # hold the wallet lock while the other one waits
            await db.commit()
            return result.status.value

    outcomes = sorted(await asyncio.gather(attempt(first), attempt(second)))

    assert outcomes == ["INSUFFICIENT_FUNDS", "SUBMITTED"], "6 + 6 > 10"
    async with AsyncSessionLocal() as db:
        count = await db.scalar(
            select(func.count())
            .select_from(Transfer)
            .where(Transfer.kind == TransferKind.PAY_INVOICE)
        )
    assert count == 1


async def test_concurrent_withdrawals_cannot_overspend(world: dict[str, Any]) -> None:
    wallet = await _wallet(world["buyer"])

    async def attempt() -> str:
        async with AsyncSessionLocal() as db:
            try:
                await withdraw(
                    db, world["buyer"], uuid.UUID(wallet["id"]), to_address=OUTSIDE, amount="7"
                )
            except WalletError as exc:
                return exc.code
            await asyncio.sleep(0.2)
            await db.commit()
            return "OK"

    outcomes = sorted(await asyncio.gather(attempt(), attempt()))

    assert outcomes == ["INSUFFICIENT_FUNDS", "OK"]
