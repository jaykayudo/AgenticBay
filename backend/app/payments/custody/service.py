"""Bootstrapping platform and escrow wallets, and looking custody wallets up."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payments import CustodyWallet, PlatformWallet, PlatformWalletPurpose
from app.models.wallets import EscrowWallet
from app.payments.core.enums import Chain
from app.payments.core.types import CustodyWalletRef
from app.payments.registry import get_gateway


async def custody_ref(db: AsyncSession, custody_wallet_id: uuid.UUID) -> CustodyWalletRef:
    """The provider-neutral reference of a custody wallet."""
    wallet = await db.get(CustodyWallet, custody_wallet_id)
    if wallet is None:
        raise LookupError(f"no custody wallet {custody_wallet_id}")
    return CustodyWalletRef(wallet.id, wallet.chain, wallet.provider, wallet.address)


async def platform_wallet(
    db: AsyncSession, chain: Chain, purpose: PlatformWalletPurpose
) -> PlatformWallet | None:
    """The chain's FEES or GAS wallet, if bootstrapped."""
    wallet: PlatformWallet | None = await db.scalar(
        select(PlatformWallet).where(
            PlatformWallet.chain == chain, PlatformWallet.purpose == purpose
        )
    )
    return wallet


async def bootstrap_platform(db: AsyncSession, chain: Chain) -> list[PlatformWallet]:
    """The chain's FEES and GAS wallets, creating whichever is missing (idempotent)."""
    gateway = get_gateway(chain)
    out = []
    for purpose in PlatformWalletPurpose:
        existing = await platform_wallet(db, chain, purpose)
        if existing is not None:
            out.append(existing)
            continue
        ref = await gateway.wallets.create_wallet(db, label=f"{chain} platform {purpose}")
        wallet = PlatformWallet(custody_wallet_id=ref.id, purpose=purpose, chain=chain)
        db.add(wallet)
        await db.flush()
        out.append(wallet)
    return out


async def bootstrap_escrow(db: AsyncSession, chain: Chain, count: int) -> list[EscrowWallet]:
    """`count` pooled escrow addresses, or the chain's shared escrow account."""
    if count < 1:
        raise ValueError("count must be at least 1")
    return await get_gateway(chain).escrow.bootstrap(db, count)
