"""Per-chain configuration for each network mode (D-61)."""

from __future__ import annotations

from app.payments.chains.arc.config import arc_configs
from app.payments.chains.solana.config import solana_configs
from app.payments.chains.stellar.config import stellar_configs
from app.payments.core.config import ChainConfig
from app.payments.core.enums import Chain, NetworkMode


def all_configs() -> dict[Chain, dict[NetworkMode, ChainConfig]]:
    """Every chain's config in every mode (built from current settings)."""
    return {
        Chain.ARC: arc_configs(),
        Chain.SOLANA: solana_configs(),
        Chain.STELLAR: stellar_configs(),
    }
