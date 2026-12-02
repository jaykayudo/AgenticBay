"""Values the chain layer passes around."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from app.payments.core.enums import Chain, ProviderKind, ReadinessStatus, TransferState
from app.payments.core.money import Money


@dataclass(frozen=True)
class CustodyWalletRef:
    """A wallet we hold keys for (through a provider)."""

    id: uuid.UUID
    chain: Chain
    provider: ProviderKind
    address: str


@dataclass(frozen=True)
class DepositTarget:
    """Where a payer sends money for one invoice.

    `to_ref` is '' for a pooled address, or the muxed id/memo on a shared account.
    """

    chain: Chain
    address: str
    to_ref: str
    escrow_wallet_id: uuid.UUID


@dataclass(frozen=True)
class TransferRef:
    """A transfer the provider accepted."""

    chain: Chain
    id: str
    tx_hash: str | None = None


@dataclass(frozen=True)
class TransferStatus:
    """A transfer's current state."""

    ref: TransferRef
    state: TransferState
    tx_hash: str | None = None
    error: str | None = None
    # The gas the sender paid, in the chain's native token (known once confirmed)
    fee: Money | None = None


@dataclass(frozen=True)
class Readiness:
    """Whether an address can receive a token, and what to fix if not."""

    status: ReadinessStatus
    detail: str = ""

    @property
    def ready(self) -> bool:
        """True when the address can receive now."""
        return self.status == ReadinessStatus.READY


@dataclass(frozen=True)
class PaymentRequest:
    """What a wallet needs to pay: a URI, and the parts for manual entry."""

    chain: Chain
    uri: str
    address: str
    to_ref: str
    amount: str
    token: str
    extra: dict[str, str] = field(default_factory=dict)


def ready(detail: str = "") -> Readiness:
    """A READY result."""
    return Readiness(ReadinessStatus.READY, detail)


def not_ready(detail: str) -> Readiness:
    """A NOT_READY result saying what to fix."""
    return Readiness(ReadinessStatus.NOT_READY, detail)


__all__ = [
    "CustodyWalletRef",
    "DepositTarget",
    "Money",
    "PaymentRequest",
    "Readiness",
    "TransferRef",
    "TransferStatus",
    "not_ready",
    "ready",
]
