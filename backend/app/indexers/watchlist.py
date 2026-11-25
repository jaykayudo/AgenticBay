"""Addresses the indexers watch: our escrow wallets, user platform wallets, and the
platform's FEES and GAS wallets (their top-ups are booked, so they reconcile)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payments import CustodyWallet, PlatformWallet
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
    """Escrow addresses (invoice payments), user platform wallets and the platform's
    FEES and GAS wallets (top-ups)."""
    users = await db.scalars(
        select(CustodyWallet.address)
        .join(UserPlatformWallet, UserPlatformWallet.custody_wallet_id == CustodyWallet.id)
        .where(CustodyWallet.chain == chain)
    )
    platform = await db.scalars(
        select(CustodyWallet.address)
        .join(PlatformWallet, PlatformWallet.custody_wallet_id == CustodyWallet.id)
        .where(CustodyWallet.chain == chain)
    )
    return await escrow_addresses(db, chain) | set(users) | set(platform)
