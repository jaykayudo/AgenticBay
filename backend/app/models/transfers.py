"""Outgoing on-chain transfers: the settlement worker's queue (Phase 8).

A transfer row is created, with its PENDING ledger transaction, in the same
database transaction as the change that caused it (a payment, a withdrawal, a
release). The settlement worker sends it through the chain's gateway, confirms
it, and posts the ledger. Nothing else sends money.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.payments import AMOUNT, ChainType
from app.payments.core.enums import Chain


class TransferKind(enum.StrEnum):
    PAY_INVOICE = "PAY_INVOICE"
    WITHDRAWAL = "WITHDRAWAL"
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
    TRUSTLINE = "TRUSTLINE"


class TransferStatus(enum.StrEnum):
    """
    PENDING → SUBMITTING → SUBMITTED → CONFIRMED
       ↑          │            │
       └──────────┴── retry ───┘   (after N attempts: FAILED; admins retry or cancel)
    HELD → PENDING (an explicit event resumes it: a payout address turned READY,
    the user gave a refund address); a sent payout the chain rejected because the
    address can't receive goes SUBMITTED → HELD
    """

    PENDING = "PENDING"
    SUBMITTING = "SUBMITTING"
    SUBMITTED = "SUBMITTED"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"
    HELD = "HELD"
    CANCELLED = "CANCELLED"


# Money still leaving the source wallet: it isn't spendable.
OUTGOING_STATUSES = frozenset(
    {
        TransferStatus.PENDING,
        TransferStatus.SUBMITTING,
        TransferStatus.SUBMITTED,
        TransferStatus.HELD,
        TransferStatus.FAILED,  # waits for an admin: still reserved
    }
)
IN_FLIGHT_STATUSES = frozenset({TransferStatus.SUBMITTING, TransferStatus.SUBMITTED})

# Why a transfer is HELD
HOLD_PAYOUT_ADDRESS = "PAYOUT_ADDRESS_NOT_READY"
HOLD_REFUND_ADDRESS = "REFUND_ADDRESS_MISSING"

# Transfers to the agent's payout address (HELD while it can't receive)
PAYOUT_KINDS = frozenset(
    {TransferKind.ESCROW_RELEASE, TransferKind.DISPUTE_RELEASE, TransferKind.PRINCIPAL_RELEASE}
)
REFUND_KINDS = frozenset({TransferKind.REFUND, TransferKind.DISPUTE_REFUND})


class Transfer(Base):
    __tablename__ = "transfers"
    __table_args__ = (
        Index("ix_transfers_status_next_attempt", "status", "next_attempt_at"),
        Index("ix_transfers_source_status", "from_custody_wallet_id", "status"),
        Index("ix_transfers_to_address_chain", "to_address", "chain"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[TransferKind] = mapped_column(
        SAEnum(TransferKind, name="transfer_kind", create_type=True), nullable=False
    )
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    token: Mapped[str] = mapped_column(String(16), nullable=False)
    from_custody_wallet_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("custody_wallets.id", ondelete="RESTRICT"), nullable=False
    )
    from_sub_ref: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    # Who pays the gas when it isn't the source: escrow and FEES sends are fronted by
    # the chain's GAS wallet (fee payer, fee bump, paymaster) (Phase 9, D-41)
    gas_payer_custody_wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("custody_wallets.id", ondelete="RESTRICT"), nullable=True
    )
    to_address: Mapped[str] = mapped_column(String(128), nullable=False)
    to_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    amount_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False)
    # The network fee deducted from what was sent (releases, refunds)
    network_fee_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False, default=Decimal(0))
    # The gas the chain actually charged, in the native token (posted as GAS)
    gas_base: Mapped[Decimal | None] = mapped_column(AMOUNT, nullable=True)
    status: Mapped[TransferStatus] = mapped_column(
        SAEnum(TransferStatus, name="transfer_status", create_type=True),
        nullable=False,
        default=TransferStatus.PENDING,
        index=True,
    )
    hold_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Bumped when the chain rejected a sent transfer: the retry needs a new provider
    # key. Submission errors keep it, so the provider deduplicates.
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    provider_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    tx_hash: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    # The money's ledger transaction (none for a TRUSTLINE, which moves no tokens)
    ledger_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"), nullable=True
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )
    # Whose money it is (user platform wallets): limits and history
    # The external API key that asked for a PAY_INVOICE (its spend limits count it)
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True, index=True
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    requested_by_admin_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    approved_by_admin_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<Transfer {self.kind} {self.amount_base} {self.chain} {self.status}>"


__all__ = [
    "HOLD_PAYOUT_ADDRESS",
    "HOLD_REFUND_ADDRESS",
    "IN_FLIGHT_STATUSES",
    "OUTGOING_STATUSES",
    "PAYOUT_KINDS",
    "REFUND_KINDS",
    "Transfer",
    "TransferKind",
    "TransferStatus",
]
