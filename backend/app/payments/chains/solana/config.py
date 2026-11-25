"""Solana: USDC is an SPL token; a payout address needs its USDC token account."""

from __future__ import annotations

from app.core.config import settings
from app.payments.chains.simulated_explorer import simulated_explorer
from app.payments.core.config import ChainConfig, Endpoints, FinalityRule
from app.payments.core.enums import Chain, EscrowKind, NetworkMode, ProviderKind, TokenSymbol
from app.payments.core.tokens import TokenRef

DEVNET_USDC_MINT = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
MAINNET_USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def solana_configs() -> dict[NetworkMode, ChainConfig]:
    """Solana in every mode."""
    native = TokenRef(Chain.SOLANA, TokenSymbol.SOL, 9, native=True)

    def config(
        mode: NetworkMode, provider: ProviderKind, network: str, mint: str, explorer: str
    ) -> ChainConfig:
        live = provider != ProviderKind.SIMULATED
        return ChainConfig(
            chain=Chain.SOLANA,
            mode=mode,
            provider=provider,
            network_id=network,
            display_name="Solana",
            native_token=native,
            payment_tokens=(TokenRef(Chain.SOLANA, TokenSymbol.USDC, 6, mint),),
            escrow_kind=EscrowKind.POOLED_ADDRESS,
            finality=FinalityRule(commitment="finalized"),
            explorer_tx_url=explorer,
            endpoints=Endpoints(
                rpc_url=settings.SOLANA_RPC_URL if live else "",
                circle_base_url=settings.CIRCLE_BASE_URL if live else "",
            ),
        )

    sim = simulated_explorer()
    return {
        NetworkMode.LOCAL: config(
            NetworkMode.LOCAL, ProviderKind.SIMULATED, "SIMULATED", DEVNET_USDC_MINT, sim
        ),
        NetworkMode.DEMO: config(
            NetworkMode.DEMO, ProviderKind.SIMULATED, "SIMULATED", DEVNET_USDC_MINT, sim
        ),
        NetworkMode.TESTNET: config(
            NetworkMode.TESTNET,
            ProviderKind.CIRCLE,
            "SOL-DEVNET",
            DEVNET_USDC_MINT,
            "https://explorer.solana.com/tx/{tx_hash}?cluster=devnet",
        ),
        NetworkMode.MAINNET: config(
            NetworkMode.MAINNET,
            ProviderKind.CIRCLE,
            "SOL",
            MAINNET_USDC_MINT,
            "https://explorer.solana.com/tx/{tx_hash}",
        ),
    }
