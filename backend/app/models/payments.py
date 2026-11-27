"""Chain-layer tables (Phase 6): keys, custody wallets, platform wallets, payout
addresses and the simulated chain's state. Amounts are NUMERIC(78,0) base units (D-07)."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.payments.core.enums import Chain, ProviderKind, ReadinessStatus, TransferState

AMOUNT = Numeric(precision=78, scale=0)

ChainType = SAEnum(Chain, name="chain", create_type=True)
ProviderType = SAEnum(ProviderKind, name="provider_kind", create_type=True)


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class KeyAlgorithm(enum.StrEnum):
    ED25519 = "ED25519"
    SECP256K1 = "SECP256K1"


class ManagedKey(Base):
    """A private key we hold, encrypted under KEY_MASTER_KEY (D-58)."""

    __tablename__ = "managed_keys"

    id: Mapped[uuid.UUID] = _uuid_pk()
    purpose: Mapped[str] = mapped_column(String(64), nullable=False)
    algorithm: Mapped[KeyAlgorithm] = mapped_column(
        SAEnum(KeyAlgorithm, name="key_algorithm", create_type=True), nullable=False
    )
    public_key: Mapped[str] = mapped_column(Text, nullable=False)  # hex
    encrypted_secret: Mapped[str] = mapped_column(Text, nullable=False)
    key_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = _created()
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CustodyWalletStatus(enum.StrEnum):
    ACTIVE = "ACTIVE"
    FROZEN = "FROZEN"
    RETIRED = "RETIRED"


class CustodyWallet(Base):
    """A wallet we control, on one chain, through one provider (D-42)."""

    __tablename__ = "custody_wallets"
    __table_args__ = (
        UniqueConstraint("chain", "address", name="uq_custody_wallets_chain_address"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    provider: Mapped[ProviderKind] = mapped_column(ProviderType, nullable=False)
    address: Mapped[str] = mapped_column(String(128), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    status: Mapped[CustodyWalletStatus] = mapped_column(
        SAEnum(CustodyWalletStatus, name="custody_wallet_status", create_type=True),
        nullable=False,
        default=CustodyWalletStatus.ACTIVE,
    )
    created_at: Mapped[datetime] = _created()


class CircleCustodyWallet(Base):
    """Circle's ids for a custody wallet (D-09, D-61)."""

    __tablename__ = "circle_custody_wallets"

    custody_wallet_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("custody_wallets.id", ondelete="CASCADE"), primary_key=True
    )
    circle_wallet_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    circle_wallet_set_id: Mapped[str] = mapped_column(String(255), nullable=False)


class StellarCustodyWallet(Base):
    """Our key and trustlines for a Stellar custody wallet (Phase 11)."""

    __tablename__ = "stellar_custody_wallets"

    custody_wallet_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("custody_wallets.id", ondelete="CASCADE"), primary_key=True
    )
    key_ref: Mapped[uuid.UUID] = mapped_column(ForeignKey("managed_keys.id"), nullable=False)
    trustlines: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )


class StellarTxStatus(enum.StrEnum):
    SIGNED = "SIGNED"  # stored, maybe submitted: look it up before sending it again
    APPLIED = "APPLIED"  # in a closed ledger and successful
    FAILED = "FAILED"  # in a closed ledger but its operation failed (fee and sequence used)
    DEAD = "DEAD"  # rejected before a ledger (bad sequence, expired): can never apply


class StellarTransaction(Base):
    """A signed Stellar envelope, stored before it is submitted (Phase 11).

    One row per provider idempotency key. A retry looks the hash up on Horizon and
    resubmits the same envelope only if it isn't there; its fixed sequence number
    means it can't apply twice. Only a DEAD envelope is replaced by a new one.
    """

    __tablename__ = "stellar_transactions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    source_address: Mapped[str] = mapped_column(String(128), nullable=False)
    fee_source_address: Mapped[str | None] = mapped_column(String(128), nullable=True)
    envelope_xdr: Mapped[str] = mapped_column(Text, nullable=False)
    # The hash Horizon knows it by: the fee bump's when there is one
    tx_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    inner_tx_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[StellarTxStatus] = mapped_column(
        SAEnum(StellarTxStatus, name="stellar_tx_status", create_type=True),
        nullable=False,
        default=StellarTxStatus.SIGNED,
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    ledger: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fee_charged: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # stroops
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _created()
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SimulatedCustodyWallet(Base):
    """The managed key behind a simulated custody wallet (D-59)."""

    __tablename__ = "simulated_custody_wallets"

    custody_wallet_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("custody_wallets.id", ondelete="CASCADE"), primary_key=True
    )
    key_ref: Mapped[uuid.UUID] = mapped_column(ForeignKey("managed_keys.id"), nullable=False)


class PlatformWalletPurpose(enum.StrEnum):
    FEES = "FEES"
    GAS = "GAS"


class PlatformWallet(Base):
    """The platform's own wallets: fees collected and gas (D-14)."""

    __tablename__ = "platform_wallets"
    __table_args__ = (
        UniqueConstraint("purpose", "chain", name="uq_platform_wallets_purpose_chain"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    custody_wallet_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("custody_wallets.id"), nullable=False, unique=True
    )
    purpose: Mapped[PlatformWalletPurpose] = mapped_column(
        SAEnum(PlatformWalletPurpose, name="platform_wallet_purpose", create_type=True),
        nullable=False,
    )
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    created_at: Mapped[datetime] = _created()

    custody_wallet: Mapped[CustodyWallet] = relationship(CustodyWallet, lazy="joined")


class AgentPayoutAddress(Base):
    """An agent's external payout address on one chain and token (D-36, C-2).

    Replacing keeps the old row (`replaced_at` set); one active row per agent,
    chain and token. We hold no key for it; the owner answers for it.
    """

    __tablename__ = "agent_payout_addresses"
    __table_args__ = (
        Index(
            "uq_agent_payout_addresses_active",
            "agent_id",
            "chain",
            "token",
            unique=True,
            postgresql_where=text("replaced_at IS NULL"),
            sqlite_where=text("replaced_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    token: Mapped[str] = mapped_column(String(16), nullable=False)
    address: Mapped[str] = mapped_column(String(128), nullable=False)
    readiness_status: Mapped[ReadinessStatus] = mapped_column(
        SAEnum(ReadinessStatus, name="readiness_status", create_type=True),
        nullable=False,
        default=ReadinessStatus.NOT_READY,
    )
    readiness_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    readiness_detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    generated_in_browser: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _created()
    replaced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PayoutReadinessCheck(Base):
    """One readiness check of a payout address (the history admins read)."""

    __tablename__ = "payout_readiness_checks"

    id: Mapped[uuid.UUID] = _uuid_pk()
    payout_address_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_payout_addresses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[ReadinessStatus] = mapped_column(
        SAEnum(ReadinessStatus, name="readiness_status", create_type=False), nullable=False
    )
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    checked_at: Mapped[datetime] = _created()


class SimBalance(Base):
    """A balance on the simulated chain. A row means the token account exists."""

    __tablename__ = "sim_balances"

    chain: Mapped[Chain] = mapped_column(ChainType, primary_key=True)
    address: Mapped[str] = mapped_column(String(128), primary_key=True)
    token: Mapped[str] = mapped_column(String(16), primary_key=True)
    balance_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False, default=Decimal(0))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class SimTransfer(Base):
    """A transfer on the simulated chain; confirms after `sim.confirm_delay_seconds`."""

    __tablename__ = "sim_transfers"
    __table_args__ = (Index("ix_sim_transfers_status_created", "status", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    chain: Mapped[Chain] = mapped_column(ChainType, nullable=False)
    from_address: Mapped[str] = mapped_column(String(128), nullable=False)
    to_address: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    to_ref: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    token: Mapped[str] = mapped_column(String(16), nullable=False)
    amount_base: Mapped[Decimal] = mapped_column(AMOUNT, nullable=False)
    status: Mapped[TransferState] = mapped_column(
        SAEnum(TransferState, name="transfer_state", create_type=True),
        nullable=False,
        default=TransferState.PENDING,
    )
    tx_hash: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    # True for a deposit from outside (no sender balance moved)
    external: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True, unique=True)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Gas the sender paid, in the chain's native token (Arc: USDC); refunded on failure
    fee_base: Mapped[Decimal | None] = mapped_column(AMOUNT, nullable=True)
    fee_token: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Who paid that gas when it wasn't the sender (the GAS wallet fronting escrow sends)
    fee_payer_address: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Dev deposits: who made it and the test scenario (shown on the admin deposit page)
    created_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    scenario: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = _created()
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


__all__ = [
    "AMOUNT",
    "AgentPayoutAddress",
    "CircleCustodyWallet",
    "CustodyWallet",
    "CustodyWalletStatus",
    "KeyAlgorithm",
    "ManagedKey",
    "PayoutReadinessCheck",
    "PlatformWallet",
    "PlatformWalletPurpose",
    "SimBalance",
    "SimTransfer",
    "SimulatedCustodyWallet",
    "StellarCustodyWallet",
]
