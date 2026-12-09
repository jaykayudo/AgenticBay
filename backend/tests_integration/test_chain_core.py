"""The chain core on Postgres: concurrent escrow allocation never shares a target (D-12, D-13)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import delete, text

from app.core.database import AsyncSessionLocal
from app.models.agents import Agent
from app.models.invoices import Invoice
from app.models.jobs import Job
from app.models.sessions import Session
from app.models.users import User, UserRole, UserStatus
from app.payments.core.enums import Chain
from app.payments.core.types import DepositTarget
from app.payments.custody.service import bootstrap_escrow, bootstrap_platform
from app.payments.registry import get_gateway
from tests_integration.conftest import open_payments

CHAIN_TABLES = (
    "ledger_entries",
    "ledger_transactions",
    "ledger_accounts",
    "simulated_deposit_details",
    "stellar_deposit_details",
    "circle_deposit_details",
    "chain_deposits",
    "invoice_deposit_targets",
    "invoice_items",
    "network_fee_history",
    "network_fees",
    "indexer_cursors",
    "escrow_wallets",
    "platform_wallets",
    "simulated_custody_wallets",
    "stellar_custody_wallets",
    "circle_custody_wallets",
    "custody_wallets",
    "managed_keys",
    "sim_balances",
    "sim_transfers",
    "stellar_transactions",
)


async def wipe_payments() -> None:
    """Every chain, ledger and invoice row (the test database is dedicated); payments
    stay open (zero network fees)."""
    async with AsyncSessionLocal() as db:
        await db.execute(text("UPDATE escrow_wallets SET locked_invoice_id = NULL"))
        await db.execute(text("UPDATE disputes SET invoice_id = NULL"))
        await db.execute(text("UPDATE ledger_transactions SET transfer_id = NULL"))
        for table in (
            "approval_requests",
            "treasury_addresses",
            "transfers",
            "user_platform_wallets",
            "custody_wallet_balances",
            "user_connected_addresses",
        ):
            await db.execute(text(f"DELETE FROM {table}"))  # noqa: S608 - fixed names
        for table in CHAIN_TABLES[:11]:
            await db.execute(text(f"DELETE FROM {table}"))  # noqa: S608 - fixed names
        await db.execute(text("DELETE FROM invoices"))
        for table in CHAIN_TABLES[11:]:
            await db.execute(text(f"DELETE FROM {table}"))  # noqa: S608 - fixed names
        await db.commit()
    await open_payments()  # the network fees just went too


@pytest.fixture(autouse=True)
async def clean_chain() -> AsyncGenerator[None, None]:
    await wipe_payments()
    yield
    await wipe_payments()


@pytest.fixture
async def invoice_ids() -> AsyncGenerator[list[uuid.UUID], None]:
    """Five real invoices (a pooled address records the invoice holding it)."""
    async with AsyncSessionLocal() as db:
        user = User(
            email=f"{uuid.uuid4().hex[:8]}@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE
        )
        db.add(user)
        await db.flush()
        agent = Agent(
            owner_id=user.id,
            name="Pool",
            slug=f"pool-{uuid.uuid4().hex[:8]}",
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
        ids = []
        for _ in range(5):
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
            ids.append(invoice.id)
        await db.commit()
        user_id, agent_id = user.id, agent.id
    yield ids
    await wipe_payments()
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Session).where(Session.user_id == user_id))
        await db.execute(delete(Agent).where(Agent.id == agent_id))
        await db.execute(delete(User).where(User.id == user_id))
        await db.commit()


async def _allocate(
    chain: Chain, hold: float, invoice_id: uuid.UUID | None = None
) -> DepositTarget:
    async with AsyncSessionLocal() as db:
        target = await get_gateway(chain).escrow.allocate(db, invoice_id or uuid.uuid4())
        await asyncio.sleep(hold)  # keep the row lock while the others try
        await db.commit()
        return target


async def test_concurrent_pooled_allocations_get_distinct_addresses(
    invoice_ids: list[uuid.UUID],
) -> None:
    async with AsyncSessionLocal() as db:
        await bootstrap_escrow(db, Chain.ARC, 3)
        await db.commit()

    targets = await asyncio.gather(*(_allocate(Chain.ARC, 0.3, i) for i in invoice_ids))

    assert len({t.escrow_wallet_id for t in targets}) == 5
    assert len({t.address for t in targets}) == 5, "two from a grown pool"
    async with AsyncSessionLocal() as db:
        locked = await db.scalar(
            text("SELECT count(*) FROM escrow_wallets WHERE status = 'LOCKED'")
        )
    assert locked == 5


async def test_concurrent_shared_account_allocations_get_distinct_muxed_ids() -> None:
    async with AsyncSessionLocal() as db:
        await bootstrap_escrow(db, Chain.STELLAR, 1)
        await db.commit()

    targets = await asyncio.gather(*(_allocate(Chain.STELLAR, 0.1) for _ in range(5)))

    assert sorted(int(t.to_ref) for t in targets) == [1, 2, 3, 4, 5]
    assert len({t.address for t in targets}) == 1


async def test_platform_bootstrap_is_idempotent_on_postgres() -> None:
    for _ in range(2):
        async with AsyncSessionLocal() as db:
            for chain in Chain:
                await bootstrap_platform(db, chain)
            await db.commit()

    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT c.chain, count(*) FROM platform_wallets p "
                    "JOIN custody_wallets c ON c.id = p.custody_wallet_id GROUP BY c.chain"
                )
            )
        ).all()
    assert sorted((str(chain), n) for chain, n in rows) == [
        ("ARC", 2),
        ("SOLANA", 2),
        ("STELLAR", 2),
    ]
