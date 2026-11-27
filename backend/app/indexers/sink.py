"""DepositSink: every observed transfer lands in `chain_deposits` exactly once (D-50).

`put()` inserts with `ON CONFLICT (chain, tx_hash, event_index) DO NOTHING`, so a
webhook, a stream and a sweep reporting the same transfer store one row. A
transfer first seen as SEEN is upgraded to FINAL in place. Each new row and each
upgrade writes `deposit.observed` to the outbox, in the same transaction, for the
matcher.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.sql import insert_ignore
from app.models.deposits import (
    ChainDeposit,
    CircleDepositDetail,
    DepositConfirmation,
    DepositMatchStatus,
    DepositSource,
    SimulatedDepositDetail,
    StellarDepositDetail,
)
from app.models.payments import CustodyWallet
from app.outbox import OutboxWriter
from app.payments.core.enums import Chain

DEPOSIT_OBSERVED = "deposit.observed"


@dataclass(frozen=True)
class ObservedDeposit:
    """A transfer into a watched address, as an indexer saw it."""

    chain: Chain
    token: str
    tx_hash: str
    event_index: int
    to_address: str
    to_ref: str | None
    from_address: str
    amount_base: int
    block_time: datetime
    source: DepositSource
    confirmation: DepositConfirmation
    # What only the source knows: the simulated chain's sim_transfer_id, created_by
    # and scenario; or {"stellar": {...}} / {"circle": {...}} for their detail rows
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SinkResult:
    """What `put` did: a new row, an upgrade to FINAL, or nothing (already known)."""

    deposit_id: uuid.UUID
    inserted: bool
    finalized: bool

    @property
    def changed(self) -> bool:
        """Whether the matcher needs to look at it again."""
        return self.inserted or self.finalized


async def _custody_wallet_id(db: AsyncSession, chain: Chain, address: str) -> uuid.UUID | None:
    found: uuid.UUID | None = await db.scalar(
        select(CustodyWallet.id).where(
            CustodyWallet.chain == chain, CustodyWallet.address == address
        )
    )
    return found


async def put(db: AsyncSession, observed: ObservedDeposit) -> SinkResult:
    """Store the deposit once (in the caller's transaction) and tell the matcher."""
    key = (
        ChainDeposit.chain == observed.chain,
        ChainDeposit.tx_hash == observed.tx_hash,
        ChainDeposit.event_index == observed.event_index,
    )
    inserted = await insert_ignore(
        db,
        ChainDeposit,
        {
            "id": uuid.uuid4(),
            "chain": observed.chain,
            "token": observed.token,
            "tx_hash": observed.tx_hash,
            "event_index": observed.event_index,
            "to_address": observed.to_address,
            "to_ref": observed.to_ref or None,
            "from_address": observed.from_address,
            "amount_base": Decimal(observed.amount_base),
            "block_time": observed.block_time,
            "source": observed.source,
            "confirmation": observed.confirmation,
            "custody_wallet_id": await _custody_wallet_id(db, observed.chain, observed.to_address),
            "match_status": DepositMatchStatus.UNMATCHED,
        },
        conflict=["chain", "tx_hash", "event_index"],
    )
    deposit_id = await db.scalar(select(ChainDeposit.id).where(*key))
    assert deposit_id is not None
    finalized = False
    if inserted:
        if observed.source == DepositSource.SIMULATED:
            db.add(
                SimulatedDepositDetail(
                    deposit_id=deposit_id,
                    sim_transfer_id=observed.detail.get("sim_transfer_id"),
                    created_by=observed.detail.get("created_by"),
                    scenario=observed.detail.get("scenario"),
                )
            )
        elif "stellar" in observed.detail:
            db.add(StellarDepositDetail(deposit_id=deposit_id, **observed.detail["stellar"]))
        elif "circle" in observed.detail:
            db.add(CircleDepositDetail(deposit_id=deposit_id, **observed.detail["circle"]))
    elif observed.confirmation == DepositConfirmation.FINAL:
        result = await db.execute(
            update(ChainDeposit)
            .where(*key, ChainDeposit.confirmation == DepositConfirmation.SEEN)
            .values(confirmation=DepositConfirmation.FINAL)
            .execution_options(synchronize_session=False)
        )
        finalized = bool(getattr(result, "rowcount", 0))
        if finalized and "circle" in observed.detail:
            await db.execute(
                update(CircleDepositDetail)
                .where(CircleDepositDetail.deposit_id == deposit_id)
                .values(state=observed.detail["circle"]["state"])
                .execution_options(synchronize_session=False)
            )
    if inserted or finalized:
        OutboxWriter.add(
            db,
            DEPOSIT_OBSERVED,
            aggregate_type="deposit",
            aggregate_id=deposit_id,
            payload={
                "deposit_id": str(deposit_id),
                "confirmation": DepositConfirmation.FINAL.value
                if finalized
                else observed.confirmation.value,
            },
        )
    await db.flush()
    return SinkResult(deposit_id, inserted, finalized)


__all__ = ["DEPOSIT_OBSERVED", "ObservedDeposit", "SinkResult", "put"]
