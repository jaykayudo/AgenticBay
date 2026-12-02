"""Jobs: one paid (or free) unit of work in a session, run one after another (D-25)."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel

if TYPE_CHECKING:
    from app.models.agents import Agent, AgentAction
    from app.models.invoices import Invoice
    from app.models.sessions import Session
    from app.models.users import User


class JobStatus(enum.StrEnum):
    """
    CREATED → AWAITING_PAYMENT → IN_PROGRESS → DELIVERED → ACCEPTED → SETTLED
                   │                  │            │
                   ├─ EXPIRED         ├─ FAILED    └─ DISPUTED → RESOLVED
                   └─ CANCELLED       └─ CANCELLED
    """

    CREATED = "CREATED"
    AWAITING_PAYMENT = "AWAITING_PAYMENT"
    IN_PROGRESS = "IN_PROGRESS"
    DELIVERED = "DELIVERED"
    ACCEPTED = "ACCEPTED"
    SETTLED = "SETTLED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    DISPUTED = "DISPUTED"
    RESOLVED = "RESOLVED"


class CancelOutcome(enum.StrEnum):
    """What a cancelled job's money does (the cancel policy); acted on in Phase 9."""

    REFUND_ALL = "REFUND_ALL"
    REFUND_SERVICE_FEE = "REFUND_SERVICE_FEE"
    NO_REFUND = "NO_REFUND"


class CancelReason(enum.StrEnum):
    """Who or what cancelled a job."""

    USER = "USER"
    DEADLINE = "DEADLINE"
    SESSION_CLOSED = "SESSION_CLOSED"
    ADMIN = "ADMIN"


class Job(BaseModel):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_jobs_session_seq"),
        Index("ix_jobs_status_accept_deadline", "status", "accept_deadline"),
        Index("ix_jobs_status_deliver_deadline", "status", "deliver_deadline"),
        Index("ix_jobs_buyer_created", "buyer_id", "created_at"),
        Index("ix_jobs_agent_created", "agent_id", "created_at"),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 1, 2, 3 … within the session
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    buyer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agents.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    # The listed action, when the command matches one
    action_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agent_actions.id", ondelete="SET NULL"),
        nullable=True,
    )
    # The command sent to the agent and its arguments
    action: Mapped[str | None] = mapped_column(String(100), nullable=True)
    arguments: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}", nullable=False
    )

    status: Mapped[JobStatus] = mapped_column(
        SAEnum(JobStatus, name="job_status", create_type=True),
        default=JobStatus.CREATED,
        nullable=False,
        index=True,
    )

    raw_user_request: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The JOB_DONE payload: the deliverable the user accepts or disputes
    service_response: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # What a funded service spent (Phase 10)
    spend_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    # Post-completion quality score (0.00–5.00)
    quality_score: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=3, scale=2), nullable=True
    )

    # Lifecycle timestamps
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The agent must send JOB_DONE (or FAILED) before this, or the job is cancelled.
    deliver_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Auto-accepted at this time unless accepted or disputed first (D-23).
    accept_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accept_reminded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_automatically: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    # Set when the user cancels an IN_PROGRESS job; the agent has jobs.cancel_ack_seconds
    # to answer CANCEL_ACK.
    cancel_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # The person's own words when they cancel (FE-09); sent to the agent with CANCEL
    cancel_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Relationships
    session: Mapped[Session] = relationship("Session", back_populates="jobs")
    buyer: Mapped[User] = relationship("User", foreign_keys=[buyer_id])
    agent: Mapped[Agent] = relationship("Agent", foreign_keys=[agent_id])
    action_ref: Mapped[AgentAction | None] = relationship("AgentAction", foreign_keys=[action_id])
    # Several per job: a replaced invoice, or a follow-up one (GAP-DATA-02)
    invoices: Mapped[list[Invoice]] = relationship(
        "Invoice", back_populates="job", order_by="Invoice.created_at"
    )

    def __repr__(self) -> str:
        return f"<Job id={self.id} seq={self.seq} status={self.status} agent_id={self.agent_id}>"


__all__ = ["CancelOutcome", "CancelReason", "Job", "JobStatus"]
