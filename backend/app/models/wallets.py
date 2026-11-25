from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel
from app.payments.core.enums import EscrowKind

if TYPE_CHECKING:
    from app.models.payments import CustodyWallet


class EscrowWalletStatus(enum.StrEnum):
    AVAILABLE = "AVAILABLE"  # ready to be assigned
    LOCKED = "LOCKED"  # assigned to an open invoice
    COOLDOWN = "COOLDOWN"  # released; rests escrow.cooldown_days so late payments still map
    MAINTENANCE = "MAINTENANCE"  # taken out of the pool by hand
    RETIRED = "RETIRED"


class EscrowWallet(BaseModel):
    """An escrow deposit target on the custody layer (D-12, D-13).

    POOLED_ADDRESS: one address per open invoice, locked while it's open, then a
    cooldown before reuse. SHARED_ACCOUNT: one account per chain; each invoice gets
    the next muxed id (`next_muxed_id`), so no lock and no reuse.
    """

    __tablename__ = "escrow_wallets"

    custody_wallet_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("custody_wallets.id"), nullable=False, unique=True
    )
    escrow_kind: Mapped[EscrowKind] = mapped_column(
        SAEnum(EscrowKind, name="escrow_kind", create_type=True), nullable=False
    )
    status: Mapped[EscrowWalletStatus] = mapped_column(
        SAEnum(EscrowWalletStatus, name="escrow_wallet_status", create_type=True),
        default=EscrowWalletStatus.AVAILABLE,
        nullable=False,
        index=True,
    )
    # The invoice holding a pooled address (kept through the cooldown, so a late
    # payment still maps to it)
    locked_invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("invoices.id", ondelete="SET NULL", name="fk_escrow_wallets_locked_invoice_id"),
        nullable=True,
        index=True,
    )
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    times_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # SHARED_ACCOUNT only: the next muxed id to hand out
    next_muxed_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    custody_wallet: Mapped[CustodyWallet] = relationship("CustodyWallet", lazy="joined")

    def __repr__(self) -> str:
        return f"<EscrowWallet id={self.id} kind={self.escrow_kind} status={self.status}>"


__all__ = ["EscrowWallet", "EscrowWalletStatus"]
