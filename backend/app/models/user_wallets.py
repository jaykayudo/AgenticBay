"""User wallets (Phase 8): platform wallets we hold keys for (D-38), polled balances
of every custody wallet (D-54), and external addresses users proved they own (D-39)."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.payments import AMOUNT, ChainType, CustodyWallet
from app.payments.core.enums import Chain


class ActivationStatus(enum.StrEnum):
    AWAITING_FUNDING = "AWAITING_FUNDING"  # needs native gas (and, on Solana, a USDC account)
    ACTIVATING = "ACTIVATING"  # Stellar: the USDC trustline is being opened
    ACTIVE = "ACTIVE"
    FROZEN = "FROZEN"


class UserPlatformWallet(Base):
    """A user's custodial wallet on one chain; activating it is the user's job."""

    __tablename__ = "user_platform_wallets"
    __table_args__ = (UniqueConstraint("user_id", "chain", name="uq_user_platform_wallets_chain"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    custody_wallet_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("custody_wallets.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    activation_status: Mapped[ActivationStatus] = mapped_column(
        SAEnum(ActivationStatus, name="activation_status", create_type=True),
        nullable=False,
        default=ActivationStatus.AWAITING_FUNDING,
    )
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    custody_wallet: Mapped[CustodyWallet] = relationship(CustodyWallet, lazy="joined")


class CustodyWalletBalance(Base):
    """A custody wallet's balance of one token, as last polled from the chain."""

    __tablename__ = "custody_wallet_balances"

    custody_wallet_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("custody_wallets.id", ondelete="CASCADE"), primary_key=True
    )
    token: Mapped[str] = mapped_column(String(16), primary_key=True)
    balance_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False)
    polled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    block_ref: Mapped[str | None] = mapped_column(String(120), nullable=True)


class UserConnectedAddress(Base):
    """An external address the user signed a challenge with (wallet connect)."""

    __tablename__ = "user_connected_addresses"
    __table_args__ = (
        UniqueConstraint("user_id", "chain", "address", name="uq_user_connected_addresses"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    address: Mapped[str] = mapped_column(String(128), nullable=False)
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


__all__ = [
    "ActivationStatus",
    "CustodyWalletBalance",
    "UserConnectedAddress",
    "UserPlatformWallet",
]
