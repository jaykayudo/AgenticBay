"""Phase 7 acceptance on real Postgres and Redis.

- The payment flow: the agent sends PAYMENT; an invoice and deposit target exist;
  `/dev/simulate/deposit` pays it; the indexer stores the deposit; the outbox runs
  the matcher, which marks it PAID; the ledger balances; both agents receive
  PAYMENT_CONFIRMED; the job is IN_PROGRESS.
- The ledger triggers reject an unbalanced transaction, an entry on another chain,
  and a transaction on a different chain than its invoice.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator.agent import OrchestratorAgent
from app.api.dependencies.caller import get_caller_user
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import SIM_CONFIRM_DELAY_SECONDS, platform_settings
from app.indexers.base import DepositWriter
from app.indexers.simulated import SimulatedIndexer
from app.main import app
from app.models.agents import Agent
from app.models.invoices import Invoice, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.ledger import LedgerAccountKind, LedgerEntry, LedgerTransaction
from app.models.sessions import Session, SessionPhase
from app.models.users import User, UserRole, UserStatus
from app.outbox.dispatcher import dispatch_pending
from app.payments.core.enums import Chain
from app.sessions.relay import session_relay
from tests_integration.test_chain_core import wipe_payments
from tests_integration.test_session_flow import Health, agent_http, people, until

__all__ = ["people"]  # the fixture, shared with the Phase 5 flow


@pytest.fixture
async def clean_payments() -> AsyncIterator[None]:
    """Requested after `people`, so payment rows go before the agent and users do."""
    await wipe_payments()
    yield
    await wipe_payments()


async def test_payment_from_request_to_paid(people: dict[str, Any], clean_payments: None) -> None:
    del clean_payments
    async with AsyncSessionLocal() as db:
        await platform_settings.set(db, SIM_CONFIRM_DELAY_SECONDS, 0, reason="integration")
        session = Session(user_id=people["buyer"].id, phase=SessionPhase.STARTED)
        db.add(session)
        await db.commit()
        session_id = session.id
    orch = OrchestratorAgent(health_client=Health(), http_client=agent_http())  # type: ignore[arg-type]
    to_ua: list[dict[str, Any]] = []
    to_sa: list[dict[str, Any]] = []

    async def ua(payload: dict[str, Any]) -> None:
        to_ua.append(payload)

    async def sa(payload: dict[str, Any]) -> None:
        to_sa.append(payload)

    await session_relay.attach(session_id, "user", ua)
    await session_relay.attach(session_id, "service", sa)
    try:
        await orch.handle_user_message(
            session_id,
            json.dumps({"type": "CONNECT_AGENT", "data": {"agent_id": str(people["agent"].id)}}),
        )
        await until(lambda: any(m["type"] == "CONNECT" for m in to_ua))
        await orch.handle_user_message(
            session_id,
            json.dumps(
                {
                    "type": "SERVICE_AGENT",
                    "data": {"command": "summarize", "arguments": {"document": "x"}},
                }
            ),
        )
        await until(lambda: any(m.get("command") == "summarize" for m in to_sa))
        items = [{"kind": "SERVICE_FEE", "amount": "0.5", "token": "USDC"}]
        await orch.handle_service_message(
            session_id, json.dumps({"type": "PAYMENT", "data": {"items": items}})
        )
        await until(lambda: any(m["type"] == "PAYMENT_REQUIRED" for m in to_ua))
        required = next(m for m in to_ua if m["type"] == "PAYMENT_REQUIRED")["data"]
        assert (required["total"], required["chain"]) == ("0.5", "ARC")

        app.dependency_overrides[get_caller_user] = lambda: people["buyer"]
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as http:
                paid = await http.post(
                    "/api/dev/simulate/deposit",
                    json={
                        "chain": "ARC",
                        "to_address": required["deposit_target"]["address"],
                        "amount": "0.5",
                        "scenario": "integration",
                    },
                )
        finally:
            app.dependency_overrides.clear()
        assert paid.status_code == 200, paid.text

        indexer = SimulatedIndexer(Chain.ARC, AsyncSessionLocal)
        assert await indexer.sweep(DepositWriter(AsyncSessionLocal)) == 1
        await dispatch_pending()  # deposit.observed → matcher
        await dispatch_pending()  # invoice.paid → notifications

        await until(lambda: any(m["type"] == "PAYMENT_CONFIRMED" for m in to_ua))
        await until(lambda: any(m.get("type") == "PAYMENT_CONFIRMED" for m in to_sa))
        async with AsyncSessionLocal() as db:
            invoice = await db.get(Invoice, uuid.UUID(required["invoice_id"]))
            job = await db.get(Job, uuid.UUID(required["job_id"]))
            sums = (
                await db.execute(
                    select(LedgerEntry.transaction_id, func.sum(LedgerEntry.amount_base))
                    .join(LedgerTransaction, LedgerTransaction.id == LedgerEntry.transaction_id)
                    .where(LedgerTransaction.invoice_id == invoice.id)
                    .group_by(LedgerEntry.transaction_id)
                )
            ).all()
        assert invoice is not None and invoice.status == InvoiceStatus.PAID
        assert job is not None and job.status == JobStatus.IN_PROGRESS
        assert len(sums) == 1 and int(sums[0][1]) == 0
    finally:
        await session_relay.detach(session_id, "user")
        await session_relay.detach(session_id, "service")
        async with AsyncSessionLocal() as db:
            await wipe_payments()
            await db.execute(text("DELETE FROM sessions WHERE id = :id"), {"id": session_id})
            await db.commit()


# ── Ledger triggers ───────────────────────────────────────────────────────────


async def _account(db: AsyncSession, chain: str, address: str) -> uuid.UUID:
    account_id = uuid.uuid4()
    await db.execute(
        text(
            "INSERT INTO ledger_accounts (id, chain, token, address, sub_ref, kind, balance_base) "
            "VALUES (:id, CAST(:chain AS chain), 'USDC', :address, '', "
            "CAST(:kind AS ledger_account_kind), 0)"
        ),
        {
            "id": account_id,
            "chain": chain,
            "address": address,
            "kind": LedgerAccountKind.CUSTODIAL.value,
        },
    )
    return account_id


async def _transaction(
    db: AsyncSession, chain: str, invoice_id: uuid.UUID | None = None
) -> uuid.UUID:
    tx_id = uuid.uuid4()
    await db.execute(
        text(
            "INSERT INTO ledger_transactions (id, type, chain, token, status, direction_hint, "
            "invoice_id, idempotency_key) VALUES (:id, 'ADJUSTMENT', CAST(:chain AS chain), "
            "'USDC', 'CONFIRMED', 'INTERNAL', :invoice_id, :key)"
        ),
        {"id": tx_id, "chain": chain, "invoice_id": invoice_id, "key": str(tx_id)},
    )
    return tx_id


async def _entry(db: AsyncSession, tx_id: uuid.UUID, account_id: uuid.UUID, amount: int) -> None:
    await db.execute(
        text(
            "INSERT INTO ledger_entries (id, transaction_id, account_id, amount_base) "
            "VALUES (:id, :tx, :account, :amount)"
        ),
        {"id": uuid.uuid4(), "tx": tx_id, "account": account_id, "amount": Decimal(amount)},
    )


async def test_an_unbalanced_transaction_is_rejected(db: AsyncSession) -> None:
    await db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    a, b = await _account(db, "ARC", "A"), await _account(db, "ARC", "B")
    tx = await _transaction(db, "ARC")
    with pytest.raises(DBAPIError, match="unbalanced"):
        await _entry(db, tx, a, -5)  # checked as soon as the statement ends
    del b


async def test_a_balanced_transaction_commits(db: AsyncSession) -> None:
    a, b = await _account(db, "ARC", "A"), await _account(db, "ARC", "B")
    tx = await _transaction(db, "ARC")
    await _entry(db, tx, a, -5)
    await _entry(db, tx, b, 5)
    await db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))  # runs the deferred check now


async def test_an_entry_on_another_chain_is_rejected(db: AsyncSession) -> None:
    solana = await _account(db, "SOLANA", "S")
    tx = await _transaction(db, "ARC")
    with pytest.raises(DBAPIError, match="SOLANA/USDC in a ARC/USDC transaction"):
        await _entry(db, tx, solana, 5)


async def test_a_transaction_must_use_its_invoices_chain(db: AsyncSession) -> None:
    user = User(
        email=f"{uuid.uuid4().hex[:8]}@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE
    )
    db.add(user)
    await db.flush()
    agent = Agent(
        owner_id=user.id,
        name="A",
        slug=f"a-{uuid.uuid4().hex[:8]}",
        description="d",
        base_url=f"https://{uuid.uuid4().hex[:8]}.example.com",
        categories=[],
        tags=[],
        pricing_summary={},
    )
    db.add(agent)
    await db.flush()
    session = Session(user_id=user.id, agent_id=agent.id)
    db.add(session)
    await db.flush()
    job = Job(session_id=session.id, seq=1, buyer_id=user.id, agent_id=agent.id, arguments={})
    db.add(job)
    await db.flush()
    invoice = Invoice(
        job_id=job.id,
        session_id=session.id,
        user_id=user.id,
        agent_id=agent.id,
        chain=Chain.ARC,
        token="USDC",
        total_base=Decimal(1),
        received_base=Decimal(0),
        expires_at=datetime.now(UTC),
    )
    db.add(invoice)
    await db.flush()

    with pytest.raises(DBAPIError, match="for an invoice on ARC/USDC"):
        await _transaction(db, "SOLANA", invoice.id)
