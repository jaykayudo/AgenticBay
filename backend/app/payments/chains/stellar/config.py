"""Stellar: one shared escrow account with muxed ids (D-13); payouts need a USDC trustline.

LOCAL switches from simulated to the quickstart container, and TESTNET/MAINNET get
their provider (our keys + Horizon), in Phase 11.
"""

from __future__ import annotations

from app.core.config import settings
from app.payments.chains.simulated_explorer import simulated_explorer
from app.payments.core.config import ChainConfig, Endpoints, FinalityRule
from app.payments.core.enums import Chain, EscrowKind, NetworkMode, ProviderKind, TokenSymbol
from app.payments.core.tokens import TokenRef

TESTNET_PASSPHRASE = "Test SDF Network ; September 2015"
PUBLIC_PASSPHRASE = "Public Global Stellar Network ; September 2015"
TESTNET_USDC_ISSUER = "GBBD47IF6LWK7P7MDEVSCWR7DPUWV3NY3DTQEVFL4NAT4AQH3ZLLFLA5"
PUBLIC_USDC_ISSUER = "GA5ZSEJYB37JRC5AVCIA5MOP4RHTM335X2KGX3IHOJAPP5RE34K4KZVN"


def stellar_configs() -> dict[NetworkMode, ChainConfig]:
    """Stellar in every mode."""
    native = TokenRef(Chain.STELLAR, TokenSymbol.XLM, 7, native=True)

    def config(
        mode: NetworkMode, provider: ProviderKind, network: str, issuer: str, explorer: str
    ) -> ChainConfig:
        live = provider != ProviderKind.SIMULATED
        return ChainConfig(
            chain=Chain.STELLAR,
            mode=mode,
            provider=provider,
            network_id=network,
            display_name="Stellar",
            native_token=native,
            payment_tokens=(TokenRef(Chain.STELLAR, TokenSymbol.USDC, 7, issuer),),
            escrow_kind=EscrowKind.SHARED_ACCOUNT,
            finality=FinalityRule(confirmations=1),
            explorer_tx_url=explorer,
            endpoints=Endpoints(horizon_url=settings.STELLAR_HORIZON_URL if live else ""),
        )

    sim = simulated_explorer()
    return {
        NetworkMode.LOCAL: config(
            NetworkMode.LOCAL, ProviderKind.SIMULATED, "SIMULATED", TESTNET_USDC_ISSUER, sim
        ),
        NetworkMode.DEMO: config(
            NetworkMode.DEMO, ProviderKind.SIMULATED, "SIMULATED", TESTNET_USDC_ISSUER, sim
        ),
        NetworkMode.TESTNET: config(
            NetworkMode.TESTNET,
            ProviderKind.STELLAR_LOCAL,
            TESTNET_PASSPHRASE,
            TESTNET_USDC_ISSUER,
            "https://stellar.expert/explorer/testnet/tx/{tx_hash}",
        ),
        NetworkMode.MAINNET: config(
            NetworkMode.MAINNET,
            ProviderKind.STELLAR_LOCAL,
            PUBLIC_PASSPHRASE,
            PUBLIC_USDC_ISSUER,
            "https://stellar.expert/explorer/public/tx/{tx_hash}",
        ),
    }
