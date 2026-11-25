"""Custody wallet balances polled from the chain (D-54, GAP-PAY-13).

Every custody wallet (user platform, escrow, platform) keeps a row per token in
`custody_wallet_balances`. They are refreshed by `wallets.sync_balances` (all
wallets, bounded concurrency per chain), after a transfer confirms or a deposit
arrives (one wallet), and on request (rate-limited).

Spendable = the polled balance − money still leaving the wallet (transfers not
yet confirmed or cancelled). `reconcile` compares each custodial address's ledger
balance with its polled balance and alerts FINANCE and SUPERADMIN on drift.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.admin.notifier import MONEY_ROLES, AdminNotifier
from app.core.database import AsyncSessionLocal
from app.core.redis import get_redis
from app.core.sql import insert_for
from app.models.ledger import LedgerAccount, LedgerAccountKind
from app.models.payments import CustodyWallet
from app.models.transfers import OUTGOING_STATUSES, Transfer
from app.models.user_wallets import CustodyWalletBalance
from app.payments.registry import enabled_chains, get_gateway

logger = logging.getLogger(__name__)

Factory = async_sessionmaker[AsyncSession]
PER_CHAIN_CONCURRENCY = 5


async def refresh_wallet(db: AsyncSession, custody_wallet_id: uuid.UUID) -> dict[str, int]:
    """Poll one wallet's balances (every token the chain knows) into the table."""
    wallet = await db.get(CustodyWallet, custody_wallet_id)
    if wallet is None:
        return {}
    gateway = get_gateway(wallet.chain)
    balances = {symbol: 0 for symbol in gateway.config.tokens_by_symbol}
    for money in await gateway.wallets.get_balances(db, wallet.address):
        balances[money.token.symbol.value] = money.amount_base
    now = datetime.now(UTC)
    for token, amount in balances.items():
        await db.execute(
            insert_for(db, CustodyWalletBalance)
            .values(
                custody_wallet_id=custody_wallet_id,
                token=token,
                balance_base=Decimal(amount),
                polled_at=now,
            )
            .on_conflict_do_update(
                index_elements=["custody_wallet_id", "token"],
                set_={"balance_base": Decimal(amount), "polled_at": now},
            )
        )
    return balances


async def polled(db: AsyncSession, custody_wallet_id: uuid.UUID, token: str) -> int:
    """The last polled balance (0 before the first poll)."""
    value = await db.scalar(
        select(CustodyWalletBalance.balance_base).where(
            CustodyWalletBalance.custody_wallet_id == custody_wallet_id,
            CustodyWalletBalance.token == token,
        )
    )
    return int(value or 0)


async def outgoing(db: AsyncSession, custody_wallet_id: uuid.UUID, token: str) -> int:
    """Money on its way out of the wallet (not spendable any more)."""
    value = await db.scalar(
        select(func.coalesce(func.sum(Transfer.amount_base), 0)).where(
            Transfer.from_custody_wallet_id == custody_wallet_id,
            Transfer.token == token,
            Transfer.status.in_(OUTGOING_STATUSES),
        )
    )
    return int(value or 0)


async def spendable(db: AsyncSession, custody_wallet_id: uuid.UUID, token: str) -> int:
    """Polled balance minus outgoing holds."""
    return await polled(db, custody_wallet_id, token) - await outgoing(db, custody_wallet_id, token)


async def sync_all(*, factory: Factory = AsyncSessionLocal) -> int:
    """Poll every custody wallet on the enabled chains; returns how many were polled."""
    chains = enabled_chains()
    async with factory() as db:
        rows = (
            await db.execute(
                select(CustodyWallet.id, CustodyWallet.chain).where(CustodyWallet.chain.in_(chains))
            )
        ).all()
    limits = {chain: asyncio.Semaphore(PER_CHAIN_CONCURRENCY) for chain in chains}

    async def one(wallet_id: uuid.UUID, chain: object) -> bool:
        async with limits[chain]:  # type: ignore[index]
            try:
                async with factory() as db:
                    await refresh_wallet(db, wallet_id)
                    await db.commit()
                return True
            except Exception:
                logger.exception("Balance poll failed for custody wallet %s", wallet_id)
                return False

    results = await asyncio.gather(*(one(wallet_id, chain) for wallet_id, chain in rows))
    return sum(results)


@dataclass(frozen=True)
class Drift:
    """A custodial address whose ledger balance differs from the chain's."""

    custody_wallet_id: uuid.UUID
    chain: str
    token: str
    address: str
    ledger: int
    polled: int

    @property
    def difference(self) -> int:
        """Polled minus ledger."""
        return self.polled - self.ledger


async def find_drift(db: AsyncSession) -> list[Drift]:
    """Ledger vs polled balance of the payment token, per custodial address.

    The native token isn't compared until the indexers also watch native inflows
    (Phase 11): faucet XLM or SOL never shows up in the ledger.
    """
    ledger: dict[tuple[str, str, str], int] = defaultdict(int)
    rows = (
        await db.execute(
            select(
                LedgerAccount.chain,
                LedgerAccount.token,
                LedgerAccount.address,
                func.sum(LedgerAccount.balance_base),
            )
            .where(LedgerAccount.kind == LedgerAccountKind.CUSTODIAL)
            .group_by(LedgerAccount.chain, LedgerAccount.token, LedgerAccount.address)
        )
    ).all()
    for chain, token, address, total in rows:
        ledger[(str(chain.value if hasattr(chain, "value") else chain), token, address)] = int(
            total or 0
        )
    drifts = []
    chains = enabled_chains()
    wallets = await db.scalars(select(CustodyWallet).where(CustodyWallet.chain.in_(chains)))
    for wallet in wallets:
        token = get_gateway(wallet.chain).config.usdc.symbol.value
        balance = await db.get(CustodyWalletBalance, (wallet.id, token))
        if balance is None:
            continue
        booked = ledger.get((wallet.chain.value, token, wallet.address), 0)
        if int(balance.balance_base) != booked:
            drifts.append(
                Drift(
                    wallet.id,
                    wallet.chain.value,
                    token,
                    wallet.address,
                    booked,
                    int(balance.balance_base),
                )
            )
    return drifts


async def reconcile(db: AsyncSession) -> list[Drift]:
    """Find drift and alert FINANCE and SUPERADMIN once per (wallet, difference)."""
    drifts = await find_drift(db)
    redis = await get_redis()
    for drift in drifts:
        key = f"ledger:drift:{drift.custody_wallet_id}:{drift.token}:{drift.difference}"
        try:
            fresh = await redis.set(key, "1", nx=True, ex=7 * 24 * 3600)
        except RedisError:
            fresh = True
        if not fresh:
            continue
        AdminNotifier.notify(
            db,
            "admin_ledger_drift",
            MONEY_ROLES,
            {
                "chain": drift.chain,
                "token": drift.token,
                "address": drift.address,
                "ledger_base": str(drift.ledger),
                "polled_base": str(drift.polled),
                "difference_base": str(drift.difference),
            },
            about=drift.custody_wallet_id,
        )
        logger.error("Ledger drift on %s %s: %s", drift.chain, drift.address, drift)
    return drifts


__all__ = [
    "Drift",
    "find_drift",
    "outgoing",
    "polled",
    "reconcile",
    "refresh_wallet",
    "spendable",
    "sync_all",
]
