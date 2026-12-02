"""LOCAL Stellar on the quickstart container (Phase 11a): bootstrap and test money.

- `bootstrap_local`: the test USDC issuer (a managed key, so it survives restarts
  and the same issuer is recreated after the container resets), funded by
  friendbot; then the platform FEES and GAS accounts and the shared escrow account,
  each funded and trusting USDC. Run again after the container restarts: the
  quickstart network starts empty, and every account we know is reopened.
- `open_accounts`: (re)open every platform and escrow account (any network).
- `mint`: the issuer pays USDC to an account that trusts it (LOCAL only).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.payments import CustodyWallet, KeyAlgorithm, ManagedKey, PlatformWallet
from app.models.wallets import EscrowWallet
from app.payments.core.encoding import stellar_address
from app.payments.core.enums import Chain, NetworkMode, ProviderKind
from app.payments.core.money import parse_amount
from app.payments.core.types import CustodyWalletRef
from app.payments.custody.service import bootstrap_escrow, bootstrap_platform
from app.payments.keys.registry import get_key_manager
from app.payments.providers.stellar.provider import StellarError, StellarWallets, asset_of
from app.payments.registry import chain_config, get_gateway

ISSUER_PURPOSE = "stellar:local-usdc-issuer"


@dataclass(frozen=True)
class LocalBootstrap:
    """What `bootstrap_local` set up."""

    issuer: str
    issuer_configured: bool
    accounts: dict[str, str]


def _local_wallets() -> StellarWallets:
    if settings.NETWORK_MODE != NetworkMode.LOCAL or not settings.STELLAR_LOCAL_HORIZON:
        raise StellarError("needs NETWORK_MODE=LOCAL and STELLAR_LOCAL_HORIZON=true")
    wallets = get_gateway(Chain.STELLAR).wallets
    assert isinstance(wallets, StellarWallets)
    return wallets


async def issuer_key(db: AsyncSession) -> ManagedKey:
    """The LOCAL USDC issuer's managed key (created once)."""
    row = await db.scalar(
        select(ManagedKey)
        .where(ManagedKey.purpose == ISSUER_PURPOSE)
        .order_by(ManagedKey.created_at)
        .limit(1)
    )
    if row is not None:
        return row
    ref = await get_key_manager().create_key(db, ISSUER_PURPOSE, KeyAlgorithm.ED25519)
    created = await db.get(ManagedKey, ref.id)
    assert created is not None
    return created


async def open_accounts(db: AsyncSession) -> dict[str, str]:
    """Open (fund + trust USDC) every platform and escrow account; label → address."""
    wallets = get_gateway(Chain.STELLAR).wallets
    if not isinstance(wallets, StellarWallets):
        raise StellarError("Stellar isn't on Horizon in this mode")
    rows = list(
        await db.scalars(
            select(CustodyWallet).where(
                CustodyWallet.chain == Chain.STELLAR,
                CustodyWallet.id.in_(
                    select(PlatformWallet.custody_wallet_id).union(
                        select(EscrowWallet.custody_wallet_id)
                    )
                ),
            )
        )
    )
    # GAS first: without a friendbot it funds the others
    rows.sort(key=lambda w: "GAS" not in w.label)
    opened = {}
    for wallet in rows:
        ref = CustodyWalletRef(wallet.id, Chain.STELLAR, ProviderKind.STELLAR_LOCAL, wallet.address)
        await wallets.ensure_open(db, ref)
        opened[wallet.label] = wallet.address
    return opened


async def bootstrap_local(db: AsyncSession) -> LocalBootstrap:
    """The issuer, then the platform and escrow accounts (idempotent; commits)."""
    wallets = _local_wallets()
    key = await issuer_key(db)
    issuer = stellar_address(bytes.fromhex(key.public_key))
    await db.commit()
    await wallets.horizon.fund(issuer)
    configured = settings.STELLAR_USDC_ISSUER == issuer
    if not configured:
        return LocalBootstrap(issuer, False, {})
    await bootstrap_platform(db, Chain.STELLAR)
    await bootstrap_escrow(db, Chain.STELLAR, 1)
    await db.commit()
    accounts = await open_accounts(db)
    await db.commit()
    return LocalBootstrap(issuer, True, accounts)


async def mint(db: AsyncSession, to_address: str, amount: str) -> str:
    """LOCAL: the issuer pays `amount` USDC to `to_address`; returns the tx hash."""
    wallets = _local_wallets()
    key = await issuer_key(db)
    issuer = stellar_address(bytes.fromhex(key.public_key))
    usdc = chain_config(Chain.STELLAR).usdc
    if usdc.address != issuer:
        raise StellarError("STELLAR_USDC_ISSUER isn't this database's issuer; run bootstrap-local")
    parse_amount(amount, usdc)  # validates the decimal string
    envelope = await wallets.signer.build_with_key(
        db,
        issuer,
        key.id,
        lambda builder: builder.append_payment_op(to_address, asset_of(usdc), amount),
    )
    result = await wallets.horizon.submit(envelope.to_xdr())
    return str(result.get("hash") or envelope.hash_hex())


__all__ = [
    "ISSUER_PURPOSE",
    "LocalBootstrap",
    "bootstrap_local",
    "issuer_key",
    "mint",
    "open_accounts",
]
