"""Observed transfers into addresses we watch (D-50), and indexer cursors (D-51).

Every transfer is stored once (`UNIQUE(chain, tx_hash, event_index)`), whichever
indexer path saw it first. The matcher reads only `chain_deposits`; per-source
detail tables (`simulated_deposit_details`, `stellar_deposit_details`,
`circle_deposit_details`) keep what only that source knows.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.payments import AMOUNT, ChainType
from app.payments.core.enums import Chain


class DepositSource(enum.StrEnum):
    WEBHOOK = "WEBHOOK"
    STREAM = "STREAM"
    SWEEP = "SWEEP"
    SIMULATED = "SIMULATED"


class DepositConfirmation(enum.StrEnum):
    SEEN = "SEEN"  # in a block or pending, not final yet
    FINAL = "FINAL"  # final by the chain's finality rule; only these are matched


class DepositMatchStatus(enum.StrEnum):
    UNMATCHED = "UNMATCHED"  # not looked at yet (or not final)
    MATCHED = "MATCHED"  # counted towards an open invoice
    LATE = "LATE"  # arrived after the invoice expired or was cancelled: refunded
    EXCESS = "EXCESS"  # arrived after the invoice was already paid in full: refunded
    ORPHAN = "ORPHAN"  # no invoice matches: the admin deposits queue
    TOPUP = "TOPUP"  # into a user platform wallet (Phase 8)


class ChainDeposit(Base):
    __tablename__ = "chain_deposits"
    __table_args__ = (
        UniqueConstraint("chain", "tx_hash", "event_index", name="uq_chain_deposits_event"),
        Index("ix_chain_deposits_target", "chain", "to_address", "to_ref"),
        Index("ix_chain_deposits_match", "match_status", "confirmation"),
        Index("ix_chain_deposits_wallet_time", "custody_wallet_id", "block_time"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    token: Mapped[str] = mapped_column(String(16), nullable=False)
    tx_hash: Mapped[str] = mapped_column(String(200), nullable=False)
    event_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    to_address: Mapped[str] = mapped_column(String(128), nullable=False)
    to_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    from_address: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False)
    block_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    source: Mapped[DepositSource] = mapped_column(
        SAEnum(DepositSource, name="deposit_source", create_type=True), nullable=False
    )
    confirmation: Mapped[DepositConfirmation] = mapped_column(
        SAEnum(DepositConfirmation, name="deposit_confirmation", create_type=True),
        nullable=False,
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    custody_wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("custody_wallets.id", ondelete="RESTRICT"), nullable=True
    )
    match_status: Mapped[DepositMatchStatus] = mapped_column(
        SAEnum(DepositMatchStatus, name="deposit_match_status", create_type=True),
        nullable=False,
        default=DepositMatchStatus.UNMATCHED,
    )
    matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The admin deposits queue (orphan and late deposits)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    def __repr__(self) -> str:
        return (
            f"<ChainDeposit {self.chain} {self.tx_hash}#{self.event_index} "
            f"{self.amount_base} {self.confirmation} {self.match_status}>"
        )


class SimulatedDepositDetail(Base):
    """What the simulated chain knows about a deposit: who made it, and the scenario."""

    __tablename__ = "simulated_deposit_details"

    deposit_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chain_deposits.id", ondelete="CASCADE"), primary_key=True
    )
    sim_transfer_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    scenario: Mapped[str | None] = mapped_column(String(64), nullable=True)


class StellarDepositDetail(Base):
    """What Horizon told us about a deposit: how it was addressed, and where it is."""

    __tablename__ = "stellar_deposit_details"

    deposit_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chain_deposits.id", ondelete="CASCADE"), primary_key=True
    )
    muxed_account: Mapped[str | None] = mapped_column(String(80), nullable=True)
    muxed_id: Mapped[str | None] = mapped_column(String(24), nullable=True)
    memo: Mapped[str | None] = mapped_column(String(64), nullable=True)
    memo_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    paging_token: Mapped[str] = mapped_column(String(64), nullable=False)
    ledger_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    operation_id: Mapped[str] = mapped_column(String(32), nullable=False)


class CircleDepositDetail(Base):
    """What Circle told us about a deposit (webhook or list-transactions)."""

    __tablename__ = "circle_deposit_details"

    deposit_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chain_deposits.id", ondelete="CASCADE"), primary_key=True
    )
    circle_transaction_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    circle_wallet_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class IndexerCursor(Base):
    """How far an indexer's stream got (the meaning of `cursor` is the indexer's)."""

    __tablename__ = "indexer_cursors"

    indexer: Mapped[str] = mapped_column(String(64), primary_key=True)
    stream_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    cursor: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


__all__ = [
    "ChainDeposit",
    "CircleDepositDetail",
    "DepositConfirmation",
    "DepositMatchStatus",
    "DepositSource",
    "IndexerCursor",
    "SimulatedDepositDetail",
    "StellarDepositDetail",
]
