"""Disputes on delivered jobs (D-53, C-5): opened by the user, resolved by an admin."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Text, func, text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModel


class DisputeReason(enum.StrEnum):
    NOT_DELIVERED = "NOT_DELIVERED"
    WRONG_RESULT = "WRONG_RESULT"
    POOR_QUALITY = "POOR_QUALITY"
    OTHER = "OTHER"


class DisputeStatus(enum.StrEnum):
    OPEN = "OPEN"
    UNDER_REVIEW = "UNDER_REVIEW"
    RESOLVED = "RESOLVED"
    WITHDRAWN = "WITHDRAWN"


class DisputeOutcome(enum.StrEnum):
    FULL_TO_AGENT = "FULL_TO_AGENT"
    FULL_TO_USER = "FULL_TO_USER"
    SPLIT = "SPLIT"


ACTIVE_DISPUTE_STATUSES = (DisputeStatus.OPEN, DisputeStatus.UNDER_REVIEW)


class Dispute(BaseModel):
    """One dispute; at most one active (OPEN or UNDER_REVIEW) per job."""

    __tablename__ = "disputes"
    __table_args__ = (
        Index(
            "uq_disputes_active_job",
            "job_id",
            unique=True,
            postgresql_where=text("status IN ('OPEN', 'UNDER_REVIEW')"),
            sqlite_where=text("status IN ('OPEN', 'UNDER_REVIEW')"),
        ),
        Index("ix_disputes_status_opened_at", "status", "opened_at"),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("invoices.id", ondelete="SET NULL", name="fk_disputes_invoice_id"),
        nullable=True,
    )
    opened_by_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    reason: Mapped[DisputeReason] = mapped_column(
        SAEnum(DisputeReason, name="dispute_reason", create_type=True), nullable=False
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    # Message seqs, attachment refs and links the user points to
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}", nullable=False
    )
    agent_response: Mapped[str | None] = mapped_column(Text, nullable=True)
    agent_responded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[DisputeStatus] = mapped_column(
        SAEnum(DisputeStatus, name="dispute_status", create_type=True),
        default=DisputeStatus.OPEN,
        nullable=False,
    )
    # Resolution (Phase 9): agent + user amounts = the escrowed service fee
    outcome: Mapped[DisputeOutcome | None] = mapped_column(
        SAEnum(DisputeOutcome, name="dispute_outcome", create_type=True), nullable=True
    )
    agent_amount_base: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    user_amount_base: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    platform_fee_base: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    resolved_by_admin_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("admin_users.id", name="fk_disputes_resolved_by_admin_users"),
        nullable=True,
    )
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    review_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_reminded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class DisputeNote(Base):
    """An internal admin note on a dispute (any admin role)."""

    __tablename__ = "dispute_notes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dispute_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("disputes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    admin_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("admin_users.id", name="fk_dispute_notes_admin_users"),
        nullable=False,
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


__all__ = [
    "ACTIVE_DISPUTE_STATUSES",
    "Dispute",
    "DisputeNote",
    "DisputeOutcome",
    "DisputeReason",
    "DisputeStatus",
]
