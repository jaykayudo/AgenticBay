"""Four-eyes approvals for money leaving the platform's own wallets (D-60, Phase 9).

FINANCE or SUPERADMIN asks; a different SUPERADMIN approves with a fresh TOTP
step-up. One table for the three flows that share that shape (the research's
`fee_withdrawals`, generalised): fee withdrawals to an allowlisted treasury
address, paying out an unclaimed refund, and book-only ledger adjustments.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.payments import ChainType
from app.payments.core.enums import Chain


class ApprovalKind(enum.StrEnum):
    FEE_WITHDRAWAL = "FEE_WITHDRAWAL"  # FEES → an active treasury address
    REFUND_RESOLVED = "REFUND_RESOLVED"  # FEES unclaimed_refund:<invoice> → the user's address
    LEDGER_ADJUSTMENT = "LEDGER_ADJUSTMENT"  # book-only balanced entries


class ApprovalStatus(enum.StrEnum):
    """
    PENDING_APPROVAL → APPROVED → EXECUTING → EXECUTED
           │                         └─ FAILED (its transfer was cancelled)
           └─ REJECTED
    """

    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXECUTING = "EXECUTING"
    EXECUTED = "EXECUTED"
    FAILED = "FAILED"


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"
    __table_args__ = (
        CheckConstraint(
            "approved_by IS NULL OR approved_by <> requested_by",
            name="ck_approval_requests_four_eyes",
        ),
        Index("ix_approval_requests_status_requested_at", "status", "requested_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[ApprovalKind] = mapped_column(
        SAEnum(ApprovalKind, name="approval_kind", create_type=True), nullable=False
    )
    # The normalised request: amounts in base units as strings, addresses validated
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[ApprovalStatus] = mapped_column(
        SAEnum(ApprovalStatus, name="approval_status", create_type=True),
        nullable=False,
        default=ApprovalStatus.PENDING_APPROVAL,
    )
    requested_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=False
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=True
    )
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    transfer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transfers.id", ondelete="RESTRICT"), nullable=True
    )
    ledger_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"), nullable=True
    )
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class TreasuryAddress(Base):
    """Where fee withdrawals may go (SUPERADMIN keeps the list)."""

    __tablename__ = "treasury_addresses"
    __table_args__ = (
        Index(
            "uq_treasury_addresses_active",
            "chain",
            "token",
            "address",
            unique=True,
            postgresql_where=sql_text("is_active"),
            sqlite_where=sql_text("is_active"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    token: Mapped[str] = mapped_column(String(16), nullable=False)
    address: Mapped[str] = mapped_column(String(128), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    added_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=False
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    deactivated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=True
    )
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


__all__ = ["ApprovalKind", "ApprovalRequest", "ApprovalStatus", "TreasuryAddress"]
