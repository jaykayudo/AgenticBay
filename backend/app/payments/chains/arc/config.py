"""Arc (EVM, by Circle): USDC is the gas token; payments use its ERC-20 interface.

Explorer URLs and the USDC address are checked against the live networks in Phase 11.
"""

from __future__ import annotations

from app.core.config import settings
from app.payments.chains.simulated_explorer import simulated_explorer
from app.payments.core.config import ChainConfig, Endpoints, FinalityRule
from app.payments.core.enums import Chain, EscrowKind, NetworkMode, ProviderKind, TokenSymbol
from app.payments.core.tokens import TokenRef

ARC_TESTNET_CHAIN_ID = 5042002  # Arc public testnet (ArcScan, Circle's network details)


def arc_configs() -> dict[NetworkMode, ChainConfig]:
    """Arc in every mode."""
    native = TokenRef(Chain.ARC, TokenSymbol.USDC, 18, native=True)
    usdc = TokenRef(Chain.ARC, TokenSymbol.USDC, 6, settings.ARC_USDC_ADDRESS)

    def config(
        mode: NetworkMode,
        provider: ProviderKind,
        network: str,
        explorer: str,
        evm_chain_id: int | None = None,
    ) -> ChainConfig:
        live = provider != ProviderKind.SIMULATED
        return ChainConfig(
            chain=Chain.ARC,
            mode=mode,
            provider=provider,
            network_id=network,
            display_name="Arc",
            native_token=native,
            payment_tokens=(usdc,),
            escrow_kind=EscrowKind.POOLED_ADDRESS,
            finality=FinalityRule(confirmations=1),
            explorer_tx_url=explorer,
            evm_chain_id=evm_chain_id,
            endpoints=Endpoints(
                rpc_url=settings.ARC_RPC_URL if live else "",
                circle_base_url=settings.CIRCLE_BASE_URL if live else "",
            ),
        )

    sim = simulated_explorer()
    return {
        NetworkMode.LOCAL: config(NetworkMode.LOCAL, ProviderKind.SIMULATED, "SIMULATED", sim),
        NetworkMode.DEMO: config(NetworkMode.DEMO, ProviderKind.SIMULATED, "SIMULATED", sim),
        NetworkMode.TESTNET: config(
            NetworkMode.TESTNET,
            ProviderKind.CIRCLE,
            "ARC-TESTNET",
            "https://testnet.arcscan.app/tx/{tx_hash}",
            evm_chain_id=ARC_TESTNET_CHAIN_ID,
        ),
        NetworkMode.MAINNET: config(
            NetworkMode.MAINNET, ProviderKind.CIRCLE, "ARC", "https://arcscan.app/tx/{tx_hash}"
        ),
    }
