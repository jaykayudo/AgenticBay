"""The simulated chain's indexer (LOCAL and DEMO): `sim_transfers` → `chain_deposits`.

The stream polls new transfers into watched addresses (escrow and user platform wallets) (PENDING ones are
stored as SEEN, CONFIRMED ones as FINAL); its cursor is the last transfer's
`(created_at, id)`. The sweep settles matured simulated transfers, then stores
every CONFIRMED transfer into a watched address that isn't FINAL yet, so a
transfer seen while PENDING becomes FINAL once it confirms.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.indexers import cursors
from app.indexers.base import Beat, ChainIndexer, DepositWriter
from app.indexers.sink import ObservedDeposit
from app.indexers.watchlist import watched_addresses
from app.models.deposits import ChainDeposit, DepositConfirmation, DepositSource
from app.models.payments import SimTransfer
from app.payments.core.enums import Chain, TransferState
from app.payments.providers.simulated.state import confirm_due
from app.payments.registry import chain_config

_BATCH = 500


def _observed(transfer: SimTransfer, confirmation: DepositConfirmation) -> ObservedDeposit:
    return ObservedDeposit(
        chain=transfer.chain,
        token=transfer.token,
        tx_hash=transfer.tx_hash,
        event_index=0,
        to_address=transfer.to_address,
        to_ref=transfer.to_ref or None,
        from_address=transfer.from_address,
        amount_base=int(transfer.amount_base),
        block_time=transfer.created_at,
        source=DepositSource.SIMULATED,
        confirmation=confirmation,
        detail={
            "sim_transfer_id": transfer.id,
            "created_by": transfer.created_by,
            "scenario": transfer.scenario,
        },
    )


class SimulatedIndexer(ChainIndexer):
    """Deposits on one simulated chain."""

    def __init__(self, chain: Chain, factory: async_sessionmaker[AsyncSession]) -> None:
        super().__init__(factory)
        self.chain = chain
        self.name = f"simulated-{chain.value.lower()}"
        self.poll_interval = settings.INDEXER_SIM_POLL_SECONDS
        self.sweep_interval = settings.INDEXER_SIM_SWEEP_SECONDS
        self.stale_after_seconds = settings.INDEXER_STALE_SECONDS
        self.token = chain_config(chain).usdc.symbol.value

    async def stream(self, writer: DepositWriter, beat: Beat) -> None:
        """Poll for new transfers until cancelled."""
        while True:
            await self.poll(writer)
            await beat()
            await asyncio.sleep(self.poll_interval)

    async def poll(self, writer: DepositWriter) -> int:
        """Store transfers after the cursor; returns how many were stored or finalized."""
        async with self.factory() as db:
            watched = await watched_addresses(db, self.chain)
            if not watched:
                return 0
            stmt = select(SimTransfer).where(
                SimTransfer.chain == self.chain,
                SimTransfer.token == self.token,
                SimTransfer.to_address.in_(watched),
            )
            cursor = await cursors.read(db, self.name, self.chain.value)
            if cursor:
                at_text, last_id = cursor.split("|")
                at = datetime.fromisoformat(at_text)
                stmt = stmt.where(
                    or_(
                        SimTransfer.created_at > at,
                        and_(SimTransfer.created_at == at, SimTransfer.id > uuid.UUID(last_id)),
                    )
                )
            transfers = list(
                await db.scalars(
                    stmt.order_by(SimTransfer.created_at, SimTransfer.id).limit(_BATCH)
                )
            )
        changed = 0
        for transfer in transfers:
            if transfer.status == TransferState.FAILED:
                continue
            confirmation = (
                DepositConfirmation.FINAL
                if transfer.status == TransferState.CONFIRMED
                else DepositConfirmation.SEEN
            )
            changed += int((await writer.write(_observed(transfer, confirmation))).changed)
        if transfers:
            last = transfers[-1]
            async with self.factory() as db:
                await cursors.write(
                    db, self.name, self.chain.value, f"{last.created_at.isoformat()}|{last.id}"
                )
                await db.commit()
        return changed

    async def sweep(self, writer: DepositWriter) -> int:
        """Settle matured transfers, then finalize confirmed ones not FINAL yet."""
        async with self.factory() as db:
            await confirm_due(db)
            await db.commit()
        async with self.factory() as db:
            watched = await watched_addresses(db, self.chain)
            if not watched:
                return 0
            final = select(ChainDeposit.tx_hash).where(
                ChainDeposit.chain == self.chain,
                ChainDeposit.confirmation == DepositConfirmation.FINAL,
            )
            transfers = list(
                await db.scalars(
                    select(SimTransfer)
                    .where(
                        SimTransfer.chain == self.chain,
                        SimTransfer.token == self.token,
                        SimTransfer.to_address.in_(watched),
                        SimTransfer.status == TransferState.CONFIRMED,
                        SimTransfer.tx_hash.not_in(final),
                    )
                    .order_by(SimTransfer.created_at)
                    .limit(_BATCH)
                )
            )
        changed = 0
        for transfer in transfers:
            result = await writer.write(_observed(transfer, DepositConfirmation.FINAL))
            changed += int(result.changed)
        return changed
