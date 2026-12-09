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


SIMULATED_GAS_TOKENS = 1000  # what a simulated GAS wallet is topped up to


async def fund_simulated_gas(
    db: AsyncSession, chain: Chain, platform: list[PlatformWallet]
) -> bool:
    """On a simulated chain (LOCAL, DEMO), top the GAS wallet up to SIMULATED_GAS_TOKENS
    from the faucet so payouts, refunds and fee sweeps can pay their network fees. Real
    chains are funded by hand. True when it added funds."""
    from app.payments.core.enums import ProviderKind  # noqa: PLC0415
    from app.payments.providers.simulated import state  # noqa: PLC0415
    from app.payments.registry import chain_config  # noqa: PLC0415

    config = chain_config(chain)
    if config.provider != ProviderKind.SIMULATED:
        return False
    # The balance's units for the gas token (Arc: the 6-decimal USDC its native gas shares)
    native = config.token(config.native_token.symbol)
    target = SIMULATED_GAS_TOKENS * 10**native.decimals
    funded = False
    for wallet in platform:
        if wallet.purpose != PlatformWalletPurpose.GAS:
            continue
        custody = await db.get(CustodyWallet, wallet.custody_wallet_id)
        if custody is None:
            continue
        row = await state.balance_row(db, chain, custody.address, native.symbol.value)
        have = int(row.balance_base) if row is not None else 0
        if have < target:
            await state.fund(db, chain, custody.address, native.symbol.value, target - have)
            funded = True
    return funded
