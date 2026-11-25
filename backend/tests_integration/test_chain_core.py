"""The chain core on Postgres: concurrent escrow allocation never shares a target (D-12, D-13)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator

import pytest
from sqlalchemy import text

from app.core.database import AsyncSessionLocal
from app.payments.core.enums import Chain
from app.payments.core.types import DepositTarget
from app.payments.custody.service import bootstrap_escrow, bootstrap_platform
from app.payments.registry import get_gateway

CHAIN_TABLES = (
    "escrow_wallets",
    "platform_wallets",
    "simulated_custody_wallets",
    "custody_wallets",
    "managed_keys",
    "sim_balances",
    "sim_transfers",
)


async def _wipe() -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(text("UPDATE invoices SET escrow_wallet_id = NULL"))
        for table in CHAIN_TABLES:
            await db.execute(text(f"DELETE FROM {table}"))  # noqa: S608 - fixed names
        await db.commit()


@pytest.fixture(autouse=True)
async def clean_chain() -> AsyncGenerator[None, None]:
    await _wipe()
    yield
    await _wipe()


async def _allocate(chain: Chain, hold: float) -> DepositTarget:
    async with AsyncSessionLocal() as db:
        target = await get_gateway(chain).escrow.allocate(db, uuid.uuid4())
        await asyncio.sleep(hold)  # keep the row lock while the others try
        await db.commit()
        return target


async def test_concurrent_pooled_allocations_get_distinct_addresses() -> None:
    async with AsyncSessionLocal() as db:
        await bootstrap_escrow(db, Chain.ARC, 3)
        await db.commit()

    targets = await asyncio.gather(*(_allocate(Chain.ARC, 0.3) for _ in range(5)))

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
