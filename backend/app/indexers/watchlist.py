"""Addresses the indexers watch: our escrow wallets and user platform wallets."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payments import CustodyWallet
from app.models.user_wallets import UserPlatformWallet
from app.models.wallets import EscrowWallet
from app.payments.core.enums import Chain


async def escrow_addresses(db: AsyncSession, chain: Chain) -> set[str]:
    """Every escrow address on the chain, whatever its pool status (late payments count)."""
    rows = await db.scalars(
        select(CustodyWallet.address)
        .join(EscrowWallet, EscrowWallet.custody_wallet_id == CustodyWallet.id)
        .where(CustodyWallet.chain == chain)
    )
    return set(rows)


async def watched_addresses(db: AsyncSession, chain: Chain) -> set[str]:
    """Escrow addresses (invoice payments) and user platform wallets (top-ups)."""
    platform = await db.scalars(
        select(CustodyWallet.address)
        .join(UserPlatformWallet, UserPlatformWallet.custody_wallet_id == CustodyWallet.id)
        .where(CustodyWallet.chain == chain)
    )
    return await escrow_addresses(db, chain) | set(platform)
