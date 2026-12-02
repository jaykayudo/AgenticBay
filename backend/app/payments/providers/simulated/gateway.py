"""Assemble a PaymentGateway on the simulated provider."""

from __future__ import annotations

from app.payments.core.config import ChainConfig
from app.payments.core.escrow import strategy_for
from app.payments.core.gateway import PaymentGateway
from app.payments.keys.base import KeyManager
from app.payments.providers.simulated.provider import (
    SimulatedAddresses,
    SimulatedTransfers,
    SimulatedWallets,
)


def build_gateway(config: ChainConfig, keys: KeyManager) -> PaymentGateway:
    """The chain's gateway on simulated state (escrow kind as on the real chain)."""
    wallets = SimulatedWallets(config, keys)
    return PaymentGateway(
        config=config,
        wallets=wallets,
        transfers=SimulatedTransfers(config, keys),
        addresses=SimulatedAddresses(config.chain),
        escrow=strategy_for(config.escrow_kind, config.chain, wallets),
    )
