"""Per-chain setup the platform needs before it can take payments (admin banner).

A chain is ready when it has an active network fee for USDC (invoices are refused
without one), its FEES and GAS platform wallets, and at least one escrow wallet.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payments import CustodyWallet, PlatformWallet, PlatformWalletPurpose
from app.models.wallets import EscrowWallet
from app.payments.core.enums import Chain
from app.payments.network_fees import active_fees
from app.payments.registry import enabled_chains

NETWORK_FEE_NOT_SET = "NETWORK_FEE_NOT_SET"
PLATFORM_WALLETS_MISSING = "PLATFORM_WALLETS_MISSING"
ESCROW_MISSING = "ESCROW_MISSING"


async def setup_status(db: AsyncSession, token: str = "USDC") -> dict[str, Any]:
    """Each enabled chain's network fee, platform wallets and escrow count, with its gaps."""
    fees = await active_fees(db)
    present = {
        (chain, purpose)
        for chain, purpose in await db.execute(select(PlatformWallet.chain, PlatformWallet.purpose))
    }
    escrow: dict[Chain, int] = {
        chain: int(count)
        for chain, count in await db.execute(
            select(CustodyWallet.chain, func.count(EscrowWallet.id))
            .join(CustodyWallet, CustodyWallet.id == EscrowWallet.custody_wallet_id)
            .group_by(CustodyWallet.chain)
        )
    }
    chains = []
    for chain in enabled_chains():
        fee = fees.get((chain.value, token))
        missing = [p.value for p in PlatformWalletPurpose if (chain, p) not in present]
        issues = []
        if fee is None:
            issues.append(NETWORK_FEE_NOT_SET)
        if missing:
            issues.append(PLATFORM_WALLETS_MISSING)
        if not escrow.get(chain):
            issues.append(ESCROW_MISSING)
        chains.append(
            {
                "chain": chain.value,
                "token": token,
                "networkFeeBase": None if fee is None else str(fee),
                "missingPlatformWallets": missing,
                "escrowWallets": int(escrow.get(chain, 0)),
                "issues": issues,
            }
        )
    return {"ready": all(not c["issues"] for c in chains), "chains": chains}
