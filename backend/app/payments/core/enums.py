"""Chain-layer enums."""

from __future__ import annotations

import enum

from app.core.modes import NetworkMode

__all__ = [
    "Chain",
    "EscrowKind",
    "NetworkMode",
    "ProviderKind",
    "ReadinessStatus",
    "TokenSymbol",
    "TransferState",
]


class Chain(enum.StrEnum):
    """The chains users can pay on (D-01)."""

    ARC = "ARC"
    SOLANA = "SOLANA"
    STELLAR = "STELLAR"


class TokenSymbol(enum.StrEnum):
    """Tokens we know: USDC for payments (D-05), native tokens for gas."""

    USDC = "USDC"
    SOL = "SOL"
    XLM = "XLM"


class ProviderKind(enum.StrEnum):
    """Who runs a chain's wallets and transfers in a mode."""

    CIRCLE = "CIRCLE"
    STELLAR_LOCAL = "STELLAR_LOCAL"  # our own keys + Horizon (Phase 11)
    SIMULATED = "SIMULATED"  # LOCAL and DEMO only (D-59)


class EscrowKind(enum.StrEnum):
    """How invoices get a deposit target (D-12, D-13)."""

    POOLED_ADDRESS = "POOLED_ADDRESS"  # one pooled address per open invoice (Arc, Solana)
    SHARED_ACCOUNT = "SHARED_ACCOUNT"  # one account, a memo/muxed id per invoice (Stellar)


class ReadinessStatus(enum.StrEnum):
    """Whether an address can receive a token now."""

    READY = "READY"
    NOT_READY = "NOT_READY"


class TransferState(enum.StrEnum):
    """Where an outgoing transfer is."""

    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"
