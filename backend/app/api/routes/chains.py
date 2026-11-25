"""The chains users can pay on in this deployment (D-03, D-61)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.payments.core.tokens import TokenRef
from app.payments.registry import chain_config, enabled_chains

router = APIRouter(tags=["chains"])


def _token(token: TokenRef) -> dict[str, Any]:
    return {
        "symbol": token.symbol.value,
        "decimals": token.decimals,
        "address": token.address,
        "native": token.native,
    }


@router.get("/chains")
async def list_chains() -> list[dict[str, Any]]:
    """Enabled chains with their tokens and display data."""
    out = []
    for chain in enabled_chains():
        config = chain_config(chain)
        out.append(
            {
                "chain": chain.value,
                "displayName": config.display_name,
                "network": config.network_id,
                "simulated": config.provider.value == "SIMULATED",
                "paymentTokens": [_token(t) for t in config.payment_tokens],
                "nativeToken": _token(config.native_token),
                "escrowKind": config.escrow_kind.value,
                "explorerTxUrl": config.explorer_tx_url,
            }
        )
    return out
