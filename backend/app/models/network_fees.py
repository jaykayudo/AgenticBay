"""Network fees per chain and token (D-46): what an invoice reserves for gas.

The amount is snapshotted on each invoice item when the invoice is issued, so a
later change never affects existing invoices. FINANCE and SUPERADMIN edit it;
every change is kept in `network_fee_history`.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.payments import AMOUNT, ChainType
from app.payments.core.enums import Chain


class NetworkFee(Base):
    __tablename__ = "network_fees"
    __table_args__ = (UniqueConstraint("chain", "token", name="uq_network_fees_chain_token"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    token: Mapped[str] = mapped_column(String(16), nullable=False)
    amount_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class NetworkFeeHistory(Base):
    __tablename__ = "network_fee_history"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    network_fee_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("network_fees.id", ondelete="CASCADE"), nullable=False, index=True
    )
    old_amount_base: Mapped[Decimal | None] = mapped_column(AMOUNT, nullable=True)
    new_amount_base: Mapped[Decimal | None] = mapped_column(AMOUNT, nullable=True)
    changed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


__all__ = ["NetworkFee", "NetworkFeeHistory"]
