from __future__ import annotations

import enum
import hashlib
import secrets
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
    event,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.crypto import decrypt, encrypt
from app.models.base import BaseModel

if TYPE_CHECKING:
    from app.models.users import User


ORCHESTRATOR_KEY_CONTEXT = "agent.orchestrator_key"


def new_orchestrator_key() -> str:
    """A fresh random orchestrator key."""
    return secrets.token_urlsafe(32)


def hash_orchestrator_key(key: str) -> str:
    """SHA-256 of a key (uniqueness without storing it in clear)."""
    return hashlib.sha256(key.encode()).hexdigest()


class AgentHostingType(enum.StrEnum):
    EXTERNALLY_HOSTED = "EXTERNALLY_HOSTED"


class AgentStatus(enum.StrEnum):
    DRAFT = "DRAFT"  # registered; waiting for the owner to configure the key and verify
    PENDING = "PENDING"  # verified; waiting for admin review
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    SUSPENDED = "SUSPENDED"
    REJECTED = "REJECTED"


class AgentTier(enum.StrEnum):
    """Trust tier (D-47). LEVEL_1 can't offer funded services; LEVEL_2 and above can,
    with a principal cap that grows with the tier. Only FINANCE or SUPERADMIN change
    it. Open-ended: adding a level is an enum migration, and the cap formula covers it."""

    LEVEL_1 = "LEVEL_1"
    LEVEL_2 = "LEVEL_2"
    LEVEL_3 = "LEVEL_3"
    LEVEL_4 = "LEVEL_4"
    LEVEL_5 = "LEVEL_5"

    @property
    def level(self) -> int:
        """The tier's number (LEVEL_3 → 3)."""
        return int(self.value.rsplit("_", 1)[1])


class Agent(BaseModel):
    __tablename__ = "agents"

    # Ownership
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Identity
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    profile_image_url: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Hosting — always EXTERNALLY_HOSTED; kept as enum for future extensibility
    hosting_type: Mapped[AgentHostingType] = mapped_column(
        SAEnum(AgentHostingType, name="agent_hosting_type", create_type=True),
        default=AgentHostingType.EXTERNALLY_HOSTED,
        nullable=False,
    )
    base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    source_code_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # Lifecycle
    status: Mapped[AgentStatus] = mapped_column(
        SAEnum(AgentStatus, name="agent_status", create_type=True),
        default=AgentStatus.PENDING,
        nullable=False,
        index=True,
    )
    review_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Soft delete (Phase 16): hidden from the owner and search, history kept
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Funded services and the principal cap follow the tier (D-47, Phase 10)
    tier: Mapped[AgentTier] = mapped_column(
        SAEnum(AgentTier, name="agent_tier", create_type=True),
        default=AgentTier.LEVEL_1,
        server_default=AgentTier.LEVEL_1.value,
        nullable=False,
    )

    # Categorisation
    categories: Mapped[list[Any]] = mapped_column(
        JSONB, default=list, server_default="[]", nullable=False
    )
    tags: Mapped[list[Any]] = mapped_column(
        JSONB, default=list, server_default="[]", nullable=False
    )

    # Payouts go to external addresses: `agent_payout_addresses` (D-36).

    # Issued at listing time; sent as X-Orchestrator-Key on every HTTP call and used to
    # sign POST /connect. Stored encrypted (C-4); the hash keeps keys unique per agent.
    # Read and set it through `orchestrator_api_key`.
    orchestrator_key_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    orchestrator_key_hash: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )

    # Vector search — reference ID in the agent_embeddings table
    embedding_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Cached capability document fetched from /capabilities; refreshed on each CONNECT
    capabilities_cache: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    # Pricing as supplied in the listing form (range or fixed; shape is agent-defined)
    pricing_summary: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}", nullable=False
    )

    # Health tracking — updated by background health check task
    last_health_check_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_health_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    consecutive_health_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    agent_version: Mapped[str | None] = mapped_column(String(50), nullable=True)

    # Denormalized stats — updated by background jobs, not on every request
    total_jobs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    success_rate: Mapped[Decimal] = mapped_column(
        Numeric(precision=5, scale=2), default=Decimal("0.00"), nullable=False
    )
    avg_rating: Mapped[Decimal] = mapped_column(
        Numeric(precision=3, scale=2), default=Decimal("0.00"), nullable=False
    )
    total_earned: Mapped[Decimal] = mapped_column(
        Numeric(precision=20, scale=6), default=Decimal("0"), nullable=False
    )
    avg_duration_sec: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=10, scale=2), nullable=True
    )

    # Relationships
    owner: Mapped[User] = relationship("User", foreign_keys=[owner_id])
    actions: Mapped[list[AgentAction]] = relationship(
        "AgentAction", back_populates="agent", cascade="all, delete-orphan"
    )

    @property
    def orchestrator_api_key(self) -> str:
        """The agent's orchestrator key, decrypted."""
        return decrypt(self.orchestrator_key_encrypted, context=ORCHESTRATOR_KEY_CONTEXT).decode()

    @orchestrator_api_key.setter
    def orchestrator_api_key(self, value: str) -> None:
        self.orchestrator_key_encrypted = encrypt(value.encode(), context=ORCHESTRATOR_KEY_CONTEXT)
        self.orchestrator_key_hash = hash_orchestrator_key(value)

    def __repr__(self) -> str:
        return f"<Agent id={self.id} name={self.name} status={self.status}>"


class AgentAction(BaseModel):
    """A single callable action exposed by a service agent."""

    __tablename__ = "agent_actions"

    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Matches the command name used in {"command": "<name>", "arguments": {}}
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)

    # JSON Schema objects describing expected inputs and outputs
    input_schema: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}", nullable=False
    )
    output_schema: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}", nullable=False
    )

    # Per-action price in USDC for display and search; None means QUOTED or free
    price: Mapped[Decimal | None] = mapped_column(Numeric(precision=20, scale=6), nullable=True)
    # From capabilities v2 (D-20, D-48): {"model": "FIXED"|"QUOTED", "amount"?, "token"}.
    # FIXED amounts are enforced on PAYMENT (PRICE_MISMATCH otherwise).
    pricing: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # [{"chain", "token"}] the action accepts; a subset of the payout-address chains
    accepted_payment: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]", nullable=False
    )

    # How long a paid job of this action may take before it is cancelled;
    # None → the platform setting jobs.default_max_duration_minutes.
    max_duration_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # The capabilities `funding` block (Phase 10): {"required", "max_principal",
    # "purpose"}; None = the action takes no principal. Re-checked against the
    # agent's tier cap on every invoice.
    funding: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Relationships
    agent: Mapped[Agent] = relationship("Agent", back_populates="actions")

    def __repr__(self) -> str:
        return f"<AgentAction id={self.id} name={self.name} agent_id={self.agent_id}>"


@event.listens_for(Agent, "before_insert")
def _issue_orchestrator_key(mapper: Any, connection: Any, agent: Agent) -> None:
    """Every agent gets a key; callers may set one first (for example to show it)."""
    if not agent.orchestrator_key_encrypted:
        agent.orchestrator_api_key = new_orchestrator_key()


class TierReviewStatus(enum.StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"


class AgentTierReview(BaseModel):
    """An owner's request to move their agent up a tier (D-64), decided by FINANCE or
    SUPERADMIN. At most one PENDING per agent (a partial unique index)."""

    __tablename__ = "agent_tier_reviews"
    __table_args__ = (
        Index(
            "uq_agent_tier_reviews_pending",
            "agent_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
            sqlite_where=text("status = 'PENDING'"),
        ),
    )

    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    requested_tier: Mapped[AgentTier] = mapped_column(
        SAEnum(AgentTier, name="agent_tier", create_type=False), nullable=False
    )
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    links: Mapped[list[Any]] = mapped_column(
        JSONB, default=list, server_default="[]", nullable=False
    )
    status: Mapped[TierReviewStatus] = mapped_column(
        SAEnum(TierReviewStatus, name="tier_review_status", create_type=True),
        default=TierReviewStatus.PENDING,
        nullable=False,
        index=True,
    )
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)


__all__ = [
    "Agent",
    "AgentAction",
    "AgentHostingType",
    "AgentStatus",
    "AgentTier",
    "AgentTierReview",
    "TierReviewStatus",
]
