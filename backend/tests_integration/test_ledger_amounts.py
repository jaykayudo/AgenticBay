"""Ledger balances hold 18-decimal native amounts (Arc gas is USDC with 18 decimals).

A bare Python int in the balance update bound as BIGINT and overflowed at about
9.2 native USDC; the bootstrap's 1000-USDC GAS funding (10**21 base units) failed.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ledger import LedgerAccount, LedgerAccountKind, LedgerTxType
from app.payments.core.enums import Chain
from app.payments.ledger import LedgerService, Posting, account

THOUSAND_NATIVE_USDC = 1000 * 10**18


async def test_balances_take_amounts_beyond_bigint(db: AsyncSession) -> None:
    gas = await account(
        db, chain=Chain.ARC, token="USDC", address="0xgas", kind=LedgerAccountKind.CUSTODIAL
    )
    faucet = await account(
        db, chain=Chain.ARC, token="USDC", address="0xfaucet", kind=LedgerAccountKind.EXTERNAL
    )

    await LedgerService(db).post(
        LedgerTxType.DEPOSIT,
        chain=Chain.ARC,
        token="USDC",
        postings=[Posting(gas, THOUSAND_NATIVE_USDC), Posting(faucet, -THOUSAND_NATIVE_USDC)],
        idempotency_key="test:arc-gas-funding",
    )

    balances = {
        row.address: int(row.balance_base)
        for row in await db.scalars(
            select(LedgerAccount)
            .where(LedgerAccount.address.in_(["0xgas", "0xfaucet"]))
            .execution_options(populate_existing=True)
        )
    }
    assert balances == {"0xgas": THOUSAND_NATIVE_USDC, "0xfaucet": -THOUSAND_NATIVE_USDC}
