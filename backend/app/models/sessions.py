"""Chat sessions (D-25) and their persisted message log (C-9).

A session is a database row and the source of truth: it exists before any
socket connects, has at most one service agent, and runs jobs one after
another. Redis only caches it (`app.sessions.cache`).
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel

if TYPE_CHECKING:
    from app.models.agents import Agent
    from app.models.jobs import Job
    from app.models.users import User


class SessionPhase(enum.StrEnum):
    """Where a session is (D-25); each phase allows a fixed set of commands."""

    STARTED = "STARTED"  # no agent yet: search and connect
    CONNECTED = "CONNECTED"  # one agent, no open job: start a job or close
    IN_JOB = "IN_JOB"  # a job is open: job commands only
    CLOSED = "CLOSED"


class SessionOrigin(enum.StrEnum):
    """Who drives the session: the web app's user agent, or an external API client."""

    WEB = "WEB"
    EXTERNAL_API = "EXTERNAL_API"


class ConnectionType(enum.StrEnum):
    WEBSOCKET = "WEBSOCKET"
    WEBHOOK = "WEBHOOK"


class CloseReason(enum.StrEnum):
    """Why a session closed."""

    USER = "USER"
    INACTIVITY = "INACTIVITY"
    ADMIN = "ADMIN"


class Session(BaseModel):
    __tablename__ = "sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Set once by CONNECT_AGENT; a different agent needs a new session.
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agents.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    phase: Mapped[SessionPhase] = mapped_column(
        SAEnum(SessionPhase, name="session_phase", create_type=True),
        default=SessionPhase.STARTED,
        nullable=False,
        index=True,
    )
    created_via: Mapped[SessionOrigin] = mapped_column(
        SAEnum(SessionOrigin, name="session_origin", create_type=True),
        default=SessionOrigin.WEB,
        nullable=False,
    )

    # How the user agent is connected to receive orchestrator messages
    connection_type: Mapped[ConnectionType] = mapped_column(
        SAEnum(ConnectionType, name="connection_type", create_type=True),
        default=ConnectionType.WEBSOCKET,
        nullable=False,
    )

    # Set when the session was created by new-session routing; the user agent starts with it.
    initial_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The chain this session pays on (C-1); set in Phase 7.
    payment_chain: Mapped[str | None] = mapped_column(String(32), nullable=True)

    last_user_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Counters bumped with a row-locking UPDATE, so concurrent writers never collide.
    last_message_seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    job_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    close_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # Relationships
    user: Mapped[User] = relationship("User", foreign_keys=[user_id])
    agent: Mapped[Agent | None] = relationship("Agent", foreign_keys=[agent_id])
    jobs: Mapped[list[Job]] = relationship(
        "Job", back_populates="session", cascade="all, delete-orphan", order_by="Job.seq"
    )

    def __repr__(self) -> str:
        return f"<Session id={self.id} phase={self.phase} user_id={self.user_id}>"


class MessageDirection(enum.StrEnum):
    """Who sent a session message to whom."""

    USER_TO_UA = "USER_TO_UA"
    UA_TO_USER = "UA_TO_USER"
    UA_TO_ORC = "UA_TO_ORC"
    ORC_TO_UA = "ORC_TO_UA"
    ORC_TO_SA = "ORC_TO_SA"
    SA_TO_ORC = "SA_TO_ORC"


class MessageKind(enum.StrEnum):
    """Chat text between the user and their agent, or protocol traffic."""

    CHAT = "CHAT"
    PROTOCOL = "PROTOCOL"


class SessionMessage(BaseModel):
    """One persisted chat or protocol message (C-9).

    The transcript admins read in disputes (D-53), and the queue replayed to a
    peer that was offline (`delivered_at IS NULL`, in `seq` order).
    """

    __tablename__ = "session_messages"
    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_session_messages_session_seq"),
        Index(
            "ix_session_messages_undelivered",
            "session_id",
            "direction",
            "seq",
            postgresql_where="delivered_at IS NULL",
        ),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    direction: Mapped[MessageDirection] = mapped_column(
        SAEnum(MessageDirection, name="message_direction", create_type=True), nullable=False
    )
    kind: Mapped[MessageKind] = mapped_column(
        SAEnum(MessageKind, name="message_kind", create_type=True), nullable=False
    )
    type: Mapped[str] = mapped_column(String(50), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<SessionMessage session={self.session_id} seq={self.seq} type={self.type}>"


__all__ = [
    "CloseReason",
    "ConnectionType",
    "MessageDirection",
    "MessageKind",
    "Session",
    "SessionMessage",
    "SessionOrigin",
    "SessionPhase",
]


class InputRequestStatus(enum.StrEnum):
    """An agent's mid-job question (FE-06): open until answered or the job ends."""

    OPEN = "OPEN"
    ANSWERED = "ANSWERED"
    CANCELLED = "CANCELLED"


class InputAnsweredBy(enum.StrEnum):
    """Who sent the answer: the user agent on its own, or the user."""

    AGENT = "AGENT"
    USER = "USER"


class SessionInputRequest(BaseModel):
    """A service agent's `INPUT_REQUIRED` (protocol v2.1): the form, what the user agent
    prefilled, and the answer with secrets redacted. The real values only ever go to
    the service agent (`INPUT_PROVIDED`)."""

    __tablename__ = "session_input_requests"
    __table_args__ = (
        UniqueConstraint("session_id", "request_id", name="uq_session_input_request"),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # The agent's id for the request (unique per session)
    request_id: Mapped[str] = mapped_column(String(100), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    schema: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[InputRequestStatus] = mapped_column(
        SAEnum(InputRequestStatus, name="input_request_status", create_type=True),
        nullable=False,
        default=InputRequestStatus.OPEN,
    )
    # Non-secret values the user agent filled in (shown to the user to check)
    prefill: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # The answer, with secret fields replaced by "••••"
    values_redacted: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    answered_by: Mapped[InputAnsweredBy | None] = mapped_column(
        SAEnum(InputAnsweredBy, name="input_answered_by", create_type=True), nullable=True
    )
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
