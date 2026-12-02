"""The double-entry ledger over addresses (D-15, D-43).

An account is an address on one chain and token, optionally split by `sub_ref`
(`''` is the address itself; `invoice:<id>` is an invoice's escrow sub-account;
`platform_fee`, `network_fee` … on the FEES wallet). A transaction's entries sum
to zero and all have its chain and token; Postgres triggers enforce both (and
that an invoice's transactions use the invoice's chain and token). Only
`LedgerService` writes these tables.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.payments import AMOUNT, ChainType
from app.payments.core.enums import Chain


class LedgerAccountKind(enum.StrEnum):
    CUSTODIAL = "CUSTODIAL"  # we hold the keys: the balance means something
    EXTERNAL = "EXTERNAL"  # someone else's address: only transfers involving us
    NETWORK = "NETWORK"  # "paid as gas"


class LedgerTxStatus(enum.StrEnum):
    PENDING = "PENDING"
    SUBMITTED = "SUBMITTED"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"
    REVERSED = "REVERSED"


class LedgerDirection(enum.StrEnum):
    INBOUND = "INBOUND"
    OUTBOUND = "OUTBOUND"
    INTERNAL = "INTERNAL"


class LedgerTxType(enum.StrEnum):
    """The posting rules (Phase 7 plan, section 1); each phase implements its rows."""

    INVOICE_PAYMENT = "INVOICE_PAYMENT"
    UNMATCHED_DEPOSIT = "UNMATCHED_DEPOSIT"  # an orphan deposit, until an admin attaches it
    DEPOSIT = "DEPOSIT"
    WITHDRAWAL = "WITHDRAWAL"
    GAS = "GAS"
    ESCROW_RELEASE = "ESCROW_RELEASE"
    PLATFORM_FEE = "PLATFORM_FEE"
    REFUND = "REFUND"
    NETWORK_FEE_SWEEP = "NETWORK_FEE_SWEEP"
    REFUND_UNCLAIMED = "REFUND_UNCLAIMED"
    REFUND_RESOLVED = "REFUND_RESOLVED"
    DISPUTE_RELEASE = "DISPUTE_RELEASE"
    DISPUTE_REFUND = "DISPUTE_REFUND"
    FEE_WITHDRAWAL = "FEE_WITHDRAWAL"
    GAS_FUNDING = "GAS_FUNDING"
    PRINCIPAL_RELEASE = "PRINCIPAL_RELEASE"
    ADJUSTMENT = "ADJUSTMENT"


class LedgerAccount(Base):
    __tablename__ = "ledger_accounts"
    __table_args__ = (
        UniqueConstraint("chain", "token", "address", "sub_ref", name="uq_ledger_accounts_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    token: Mapped[str] = mapped_column(String(16), nullable=False)
    address: Mapped[str] = mapped_column(String(128), nullable=False)
    sub_ref: Mapped[str] = mapped_column(String(80), nullable=False, default="", server_default="")
    kind: Mapped[LedgerAccountKind] = mapped_column(
        SAEnum(LedgerAccountKind, name="ledger_account_kind", create_type=True), nullable=False
    )
    custody_wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("custody_wallets.id", ondelete="RESTRICT"), nullable=True
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    # Cached sum of CONFIRMED entries; `ledger.recompute_balances` checks it nightly
    balance_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False, default=Decimal(0))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<LedgerAccount {self.chain}:{self.token}:{self.address}/{self.sub_ref}>"


class LedgerTransaction(Base):
    __tablename__ = "ledger_transactions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    type: Mapped[LedgerTxType] = mapped_column(
        SAEnum(LedgerTxType, name="ledger_tx_type", create_type=True), nullable=False, index=True
    )
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    token: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[LedgerTxStatus] = mapped_column(
        SAEnum(LedgerTxStatus, name="ledger_tx_status", create_type=True),
        nullable=False,
        index=True,
    )
    direction_hint: Mapped[LedgerDirection] = mapped_column(
        SAEnum(LedgerDirection, name="ledger_direction", create_type=True), nullable=False
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )
    transfer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "transfers.id",
            ondelete="RESTRICT",
            use_alter=True,
            name="fk_ledger_transactions_transfer_id",
        ),
        nullable=True,
        index=True,
    )
    deposit_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("chain_deposits.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    provider_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    tx_hash: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    event_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    explorer_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    tx_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict, server_default="{}"
    )

    entries: Mapped[list[LedgerEntry]] = relationship(
        "LedgerEntry", back_populates="transaction", lazy="selectin"
    )


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    transaction_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ledger_accounts.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    amount_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False)  # signed

    transaction: Mapped[LedgerTransaction] = relationship(
        "LedgerTransaction", back_populates="entries"
    )
    account: Mapped[LedgerAccount] = relationship("LedgerAccount", lazy="joined")


__all__ = [
    "LedgerAccount",
    "LedgerAccountKind",
    "LedgerDirection",
    "LedgerEntry",
    "LedgerTransaction",
    "LedgerTxStatus",
    "LedgerTxType",
]
