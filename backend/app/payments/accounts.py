"""Where Phase 9 money moves between: escrow sub-accounts and the platform wallets.

- An invoice's money sits on its escrow address under `invoice:<id>`.
- The network fee kept back from a refund moves (book-only, same address) to the
  escrow address's `network_fee_due` sub-account; `fees.sweep_network_fees` sends
  those to FEES in one transfer per escrow wallet.
- FEES sub-accounts: `platform_fee`, `network_fee`, and `unclaimed_refund:<invoice>`
  (owed to a user, never revenue).
- A held payout or refund credits a placeholder EXTERNAL account until its
  address is known (`transfer_engine.retarget`).
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.invoices import Invoice
from app.models.ledger import LedgerAccount, LedgerAccountKind
from app.models.payments import CustodyWallet, PlatformWalletPurpose
from app.models.wallets import EscrowWallet
from app.payments.core.enums import Chain
from app.payments.custody.service import platform_wallet
from app.payments.ledger import account, invoice_sub_ref

PLATFORM_FEE_SUB_REF = "platform_fee"
NETWORK_FEE_SUB_REF = "network_fee"
NETWORK_FEE_DUE_SUB_REF = "network_fee_due"
UNCLAIMED_PREFIX = "unclaimed_refund:"
# FEES sub-accounts that are platform revenue (withdrawable with approval)
REVENUE_SUB_REFS = (PLATFORM_FEE_SUB_REF, NETWORK_FEE_SUB_REF)


class SettlementError(RuntimeError):
    """A platform wallet or escrow wallet the money needs doesn't exist."""


def unclaimed_sub_ref(invoice_id: uuid.UUID) -> str:
    """The FEES sub-account holding an invoice's unclaimed refund (owed to the user)."""
    return f"{UNCLAIMED_PREFIX}{invoice_id}"


async def escrow_wallet_of(db: AsyncSession, invoice: Invoice) -> CustodyWallet:
    """The custody wallet behind the invoice's deposit target."""
    if invoice.deposit_target is None:
        await db.refresh(invoice, ["deposit_target"])
    target = invoice.deposit_target
    if target is None:
        raise SettlementError(f"invoice {invoice.id} has no deposit target")
    escrow = await db.get(EscrowWallet, target.escrow_wallet_id)
    if escrow is None:
        raise SettlementError(f"escrow wallet {target.escrow_wallet_id} is missing")
    wallet = await db.get(CustodyWallet, escrow.custody_wallet_id)
    assert wallet is not None
    return wallet


async def escrow_account(db: AsyncSession, invoice: Invoice) -> LedgerAccount:
    """The invoice's escrow sub-account."""
    wallet = await escrow_wallet_of(db, invoice)
    return await account(
        db,
        chain=invoice.chain,
        token=invoice.token,
        address=wallet.address,
        sub_ref=invoice_sub_ref(invoice.id),
        kind=LedgerAccountKind.CUSTODIAL,
        custody_wallet_id=wallet.id,
        invoice_id=invoice.id,
    )


async def network_fee_due_account(
    db: AsyncSession, wallet: CustodyWallet, token: str
) -> LedgerAccount:
    """The escrow address's sub-account of network fees waiting for the sweep."""
    return await account(
        db,
        chain=wallet.chain,
        token=token,
        address=wallet.address,
        sub_ref=NETWORK_FEE_DUE_SUB_REF,
        kind=LedgerAccountKind.CUSTODIAL,
        custody_wallet_id=wallet.id,
    )


async def platform_custody(
    db: AsyncSession, chain: Chain, purpose: PlatformWalletPurpose
) -> CustodyWallet:
    """The chain's FEES or GAS custody wallet (bootstrapped by the CLI)."""
    wallet = await platform_wallet(db, chain, purpose)
    if wallet is None:
        raise SettlementError(
            f"no {purpose.value} wallet on {chain.value}: run `app.cli wallets bootstrap-platform`"
        )
    custody = await db.get(CustodyWallet, wallet.custody_wallet_id)
    assert custody is not None
    return custody


async def platform_account(
    db: AsyncSession, chain: Chain, token: str, purpose: PlatformWalletPurpose, sub_ref: str = ""
) -> LedgerAccount:
    """A sub-account of the chain's FEES or GAS wallet."""
    custody = await platform_custody(db, chain, purpose)
    return await account(
        db,
        chain=chain,
        token=token,
        address=custody.address,
        sub_ref=sub_ref,
        kind=LedgerAccountKind.CUSTODIAL,
        custody_wallet_id=custody.id,
    )


async def external_account(
    db: AsyncSession,
    chain: Chain,
    token: str,
    address: str,
    *,
    user_id: uuid.UUID | None = None,
    agent_id: uuid.UUID | None = None,
) -> LedgerAccount:
    """Someone else's address (an agent's payout address, a user's refund address)."""
    return await account(
        db,
        chain=chain,
        token=token,
        address=address,
        kind=LedgerAccountKind.EXTERNAL,
        user_id=user_id,
        agent_id=agent_id,
    )


async def placeholder_account(
    db: AsyncSession, chain: Chain, token: str, what: str, owner: uuid.UUID
) -> LedgerAccount:
    """Where a held transfer's ledger credit points until it has an address."""
    return await account(
        db,
        chain=chain,
        token=token,
        address=f"pending-{what}:{owner}",
        kind=LedgerAccountKind.EXTERNAL,
    )


__all__ = [
    "NETWORK_FEE_DUE_SUB_REF",
    "NETWORK_FEE_SUB_REF",
    "PLATFORM_FEE_SUB_REF",
    "REVENUE_SUB_REFS",
    "UNCLAIMED_PREFIX",
    "SettlementError",
    "escrow_account",
    "escrow_wallet_of",
    "external_account",
    "network_fee_due_account",
    "placeholder_account",
    "platform_account",
    "platform_custody",
    "unclaimed_sub_ref",
]
