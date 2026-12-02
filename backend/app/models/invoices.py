"""Invoices with line items on one chain (D-16, Phase 7).

An invoice belongs to a job (a job may have several: a replaced or follow-up
invoice), is payable on the session's payment chain, and has one deposit target:
the escrow address (and, on a shared account, the `to_ref`) the payer sends to.
Amounts are NUMERIC(78,0) base units of the invoice's token (D-07).
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel
from app.models.payments import AMOUNT, ChainType
from app.payments.core.enums import Chain

if TYPE_CHECKING:
    from app.models.jobs import Job


class InvoiceStatus(enum.StrEnum):
    """
    PENDING → PARTIALLY_PAID → PAID → RELEASING → DISBURSED
       │            │            └─ REFUNDING → REFUNDED (REFUND_HELD, REFUND_UNCLAIMED)
       ├─ EXPIRED   └─ EXPIRED (the partial payment is refunded: → REFUNDING …)
       └─ CANCELLED (replaced by a new PAYMENT before anything arrived)

    Only refunds of the whole invoice move its status (a cancelled or failed job, an
    expired partial payment, a dispute won by the user). An excess or late deposit
    is refunded by its own transfer and the invoice keeps its status.
    """

    PENDING = "PENDING"
    PARTIALLY_PAID = "PARTIALLY_PAID"
    PAID = "PAID"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    RELEASING = "RELEASING"
    DISBURSED = "DISBURSED"
    REFUNDING = "REFUNDING"
    REFUND_HELD = "REFUND_HELD"
    REFUND_UNCLAIMED = "REFUND_UNCLAIMED"
    REFUNDED = "REFUNDED"


# Invoices that can still receive the payment they ask for.
OPEN_INVOICE_STATUSES = frozenset({InvoiceStatus.PENDING, InvoiceStatus.PARTIALLY_PAID})


class InvoiceItemKind(enum.StrEnum):
    SERVICE_FEE = "SERVICE_FEE"
    PRINCIPAL = "PRINCIPAL"  # funded services (Phase 10); rejected until then


class ReleasePolicy(enum.StrEnum):
    ON_ACCEPTANCE = "ON_ACCEPTANCE"  # service fees: after the user accepts (D-23)
    ON_DEPOSIT = "ON_DEPOSIT"  # principal: as soon as it arrives (Phase 10)


class RefundAddressSource(enum.StrEnum):
    PLATFORM_WALLET = "PLATFORM_WALLET"
    CONNECTED = "CONNECTED"
    CONFIRMED = "CONFIRMED"


class PayerKind(enum.StrEnum):
    PLATFORM_WALLET = "PLATFORM_WALLET"
    CONNECTED = "CONNECTED"
    MANUAL = "MANUAL"


class Invoice(BaseModel):
    __tablename__ = "invoices"
    __table_args__ = (
        Index("ix_invoices_status_expires_at", "status", "expires_at"),
        Index("ix_invoices_user_created", "user_id", "created_at"),
        Index("ix_invoices_agent_created", "agent_id", "created_at"),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    token: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[InvoiceStatus] = mapped_column(
        SAEnum(InvoiceStatus, name="invoice_status", create_type=True),
        default=InvoiceStatus.PENDING,
        nullable=False,
        index=True,
    )
    # The listed action the invoice is for, and the agent's text about it
    action: Mapped[str | None] = mapped_column(String(100), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A QUOTED action's optional breakdown, shown to the user (D-48)
    breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    total_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False)
    # FINAL deposits matched to the invoice, summed (the matcher keeps it current)
    received_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False, default=Decimal(0))

    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # A deposit was seen but isn't final yet ("detected, confirming")
    detected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The invoice that replaced this one (a new PAYMENT before anything arrived)
    replaced_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True
    )

    # Where refunds go (filled in Phase 8, used in Phase 9, D-44)
    refund_address: Mapped[str | None] = mapped_column(String(128), nullable=True)
    refund_address_source: Mapped[RefundAddressSource | None] = mapped_column(
        SAEnum(RefundAddressSource, name="refund_address_source", create_type=True),
        nullable=True,
    )
    payer_kind: Mapped[PayerKind | None] = mapped_column(
        SAEnum(PayerKind, name="payer_kind", create_type=True), nullable=True
    )
    # A refund with nowhere to go waits until then, then becomes unclaimed (Phase 9, D-44)
    refund_hold_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    refund_hold_reminded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    items: Mapped[list[InvoiceItem]] = relationship(
        "InvoiceItem", back_populates="invoice", cascade="all, delete-orphan", lazy="selectin"
    )
    deposit_target: Mapped[InvoiceDepositTarget | None] = relationship(
        "InvoiceDepositTarget",
        back_populates="invoice",
        cascade="all, delete-orphan",
        uselist=False,
        lazy="selectin",
    )
    job: Mapped[Job] = relationship("Job", back_populates="invoices")

    @property
    def network_fee_base(self) -> int:
        """The network fee snapshotted on the items."""
        return sum(int(item.network_fee_base) for item in self.items)

    @property
    def platform_fee_base(self) -> int:
        """The platform fee snapshotted on the items."""
        return sum(int(item.platform_fee_base) for item in self.items)

    def __repr__(self) -> str:
        return f"<Invoice id={self.id} status={self.status} total={self.total_base} {self.chain}>"


class InvoiceItem(BaseModel):
    """One line: its amount and the fees snapshotted when the invoice was issued (D-41)."""

    __tablename__ = "invoice_items"

    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[InvoiceItemKind] = mapped_column(
        SAEnum(InvoiceItemKind, name="invoice_item_kind", create_type=True), nullable=False
    )
    amount_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False)
    fee_rate_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    platform_fee_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False)
    network_fee_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False)
    release_policy: Mapped[ReleasePolicy] = mapped_column(
        SAEnum(ReleasePolicy, name="release_policy", create_type=True), nullable=False
    )

    invoice: Mapped[Invoice] = relationship("Invoice", back_populates="items")


class InvoiceDepositTarget(BaseModel):
    """Where the invoice is paid: an escrow address, plus a muxed id on shared accounts."""

    __tablename__ = "invoice_deposit_targets"
    __table_args__ = (Index("ix_invoice_deposit_targets_address", "address", "to_ref"),)

    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    escrow_wallet_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("escrow_wallets.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    address: Mapped[str] = mapped_column(String(128), nullable=False)
    to_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)

    invoice: Mapped[Invoice] = relationship("Invoice", back_populates="deposit_target")


__all__ = [
    "OPEN_INVOICE_STATUSES",
    "Invoice",
    "InvoiceDepositTarget",
    "InvoiceItem",
    "InvoiceItemKind",
    "InvoiceStatus",
    "PayerKind",
    "RefundAddressSource",
    "ReleasePolicy",
]
