"""Escrow strategies: where an invoice's payer sends money (D-12, D-13).

- POOLED_ADDRESS (Arc, Solana): an invoice locks one address from the chain's
  pool (`FOR UPDATE SKIP LOCKED`). On release it rests in COOLDOWN for
  `escrow.cooldown_days` before it's AVAILABLE again, so a late payment to it still
  maps to the invoice that used it (`locked_invoice_id` is kept until then). An
  empty pool grows by one wallet.
- SHARED_ACCOUNT (Stellar): one escrow account per chain; each invoice gets the
  next muxed id as `to_ref`. Nothing is locked or reused.
"""

from __future__ import annotations

import abc
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.platform_settings import ESCROW_COOLDOWN_DAYS, platform_settings
from app.models.payments import CustodyWallet
from app.models.wallets import EscrowWallet, EscrowWalletStatus
from app.payments.core.enums import Chain, EscrowKind
from app.payments.core.types import DepositTarget
from app.payments.core.wallets import WalletProvider

logger = logging.getLogger(__name__)


class EscrowError(RuntimeError):
    """No deposit target could be allocated."""


class EscrowStrategy(abc.ABC):
    """Hands out and takes back deposit targets on one chain."""

    kind: EscrowKind

    def __init__(self, chain: Chain, wallets: WalletProvider) -> None:
        self.chain = chain
        self.wallets = wallets

    @abc.abstractmethod
    async def allocate(self, db: AsyncSession, invoice_id: uuid.UUID) -> DepositTarget:
        """A deposit target for the invoice (in the caller's transaction)."""

    @abc.abstractmethod
    async def release(self, db: AsyncSession, target: DepositTarget) -> None:
        """The invoice is done with its target."""

    @abc.abstractmethod
    async def bootstrap(self, db: AsyncSession, count: int) -> list[EscrowWallet]:
        """Create escrow wallets (a pool of `count`, or the shared account)."""

    async def _provision(
        self, db: AsyncSession, *, status: EscrowWalletStatus, label: str
    ) -> EscrowWallet:
        ref = await self.wallets.create_wallet(db, label=label)
        escrow = EscrowWallet(
            custody_wallet_id=ref.id,
            escrow_kind=self.kind,
            status=status,
            next_muxed_id=1 if self.kind == EscrowKind.SHARED_ACCOUNT else None,
        )
        db.add(escrow)
        await db.flush()
        return escrow

    def _chain_wallets(self) -> object:
        return (
            select(EscrowWallet)
            .join(CustodyWallet, CustodyWallet.id == EscrowWallet.custody_wallet_id)
            .where(CustodyWallet.chain == self.chain, EscrowWallet.escrow_kind == self.kind)
        )


class PooledAddressEscrow(EscrowStrategy):
    """One pooled address per open invoice, with a cooldown before reuse."""

    kind = EscrowKind.POOLED_ADDRESS

    async def allocate(self, db: AsyncSession, invoice_id: uuid.UUID) -> DepositTarget:
        """Lock the least-used AVAILABLE address, or grow the pool by one."""
        now = datetime.now(UTC)
        escrow = await db.scalar(
            self._chain_wallets()  # type: ignore[attr-defined]
            .where(EscrowWallet.status == EscrowWalletStatus.AVAILABLE)
            .order_by(EscrowWallet.times_used, EscrowWallet.created_at)
            .limit(1)
            .with_for_update(skip_locked=True, of=EscrowWallet)
        )
        if escrow is None:
            logger.warning("Escrow pool for %s is empty; adding a wallet", self.chain)
            escrow = await self._provision(
                db, status=EscrowWalletStatus.AVAILABLE, label=f"{self.chain} escrow"
            )
        escrow.status = EscrowWalletStatus.LOCKED
        escrow.locked_invoice_id = invoice_id
        escrow.locked_at = now
        escrow.cooldown_until = None
        escrow.times_used += 1
        await db.flush()
        wallet = await db.get(CustodyWallet, escrow.custody_wallet_id)
        assert wallet is not None
        return DepositTarget(self.chain, wallet.address, "", escrow.id)

    async def release(self, db: AsyncSession, target: DepositTarget) -> None:
        """LOCKED → COOLDOWN for `escrow.cooldown_days`."""
        days = await platform_settings.get(db, ESCROW_COOLDOWN_DAYS)
        await db.execute(
            update(EscrowWallet)
            .where(
                EscrowWallet.id == target.escrow_wallet_id,
                EscrowWallet.status == EscrowWalletStatus.LOCKED,
            )
            .values(
                status=EscrowWalletStatus.COOLDOWN,
                cooldown_until=datetime.now(UTC) + timedelta(days=days),
            )
            .execution_options(synchronize_session=False)
        )

    async def bootstrap(self, db: AsyncSession, count: int) -> list[EscrowWallet]:
        """`count` new AVAILABLE pooled addresses."""
        return [
            await self._provision(
                db, status=EscrowWalletStatus.AVAILABLE, label=f"{self.chain} escrow"
            )
            for _ in range(count)
        ]


class SharedAccountEscrow(EscrowStrategy):
    """One account per chain; each invoice gets the next muxed id."""

    kind = EscrowKind.SHARED_ACCOUNT

    async def _account(self, db: AsyncSession) -> EscrowWallet | None:
        escrow: EscrowWallet | None = await db.scalar(
            self._chain_wallets()  # type: ignore[attr-defined]
            .where(EscrowWallet.status == EscrowWalletStatus.AVAILABLE)
            .limit(1)
        )
        return escrow

    async def allocate(self, db: AsyncSession, invoice_id: uuid.UUID) -> DepositTarget:
        """The shared account with a fresh muxed id (the counter's row lock serialises)."""
        escrow = await self._account(db) or await self._provision(
            db, status=EscrowWalletStatus.AVAILABLE, label=f"{self.chain} shared escrow"
        )
        next_id = (
            await db.execute(
                update(EscrowWallet)
                .where(EscrowWallet.id == escrow.id)
                .values(
                    next_muxed_id=EscrowWallet.next_muxed_id + 1,
                    times_used=EscrowWallet.times_used + 1,
                )
                .returning(EscrowWallet.next_muxed_id)
                .execution_options(synchronize_session=False)
            )
        ).scalar_one()
        assert next_id is not None
        wallet = await db.get(CustodyWallet, escrow.custody_wallet_id)
        assert wallet is not None
        return DepositTarget(self.chain, wallet.address, str(int(next_id) - 1), escrow.id)

    async def release(self, db: AsyncSession, target: DepositTarget) -> None:
        """Nothing to give back: muxed ids are never reused."""

    async def bootstrap(self, db: AsyncSession, count: int) -> list[EscrowWallet]:
        """The shared account (created once; `count` is ignored)."""
        existing = await self._account(db)
        if existing is not None:
            return [existing]
        return [
            await self._provision(
                db, status=EscrowWalletStatus.AVAILABLE, label=f"{self.chain} shared escrow"
            )
        ]


async def release_cooldowns(db: AsyncSession, *, now: datetime | None = None) -> int:
    """COOLDOWN addresses whose time is up → AVAILABLE (beat: escrow.cooldown_release)."""
    result = await db.execute(
        update(EscrowWallet)
        .where(
            EscrowWallet.status == EscrowWalletStatus.COOLDOWN,
            EscrowWallet.cooldown_until <= (now or datetime.now(UTC)),
        )
        .values(
            status=EscrowWalletStatus.AVAILABLE,
            locked_invoice_id=None,
            locked_at=None,
            cooldown_until=None,
        )
        .execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0)


def strategy_for(kind: EscrowKind, chain: Chain, wallets: WalletProvider) -> EscrowStrategy:
    """The strategy for a chain's escrow kind."""
    if kind == EscrowKind.SHARED_ACCOUNT:
        return SharedAccountEscrow(chain, wallets)
    return PooledAddressEscrow(chain, wallets)
