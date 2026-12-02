"""Money alerts and the fee and gas report (Phase 9).

`payments.alerts` (beat, hourly) emails, once per occurrence (a Redis key):
- FINANCE and SUPERADMIN: an invoice RELEASING longer than
  `invoices.releasing_alert_hours`; an escrow sub-account still holding money
  after its invoice is DISBURSED or REFUNDED with nothing on its way out; a GAS
  wallet below `wallets.gas_low_threshold`.
- FINANCE: network fees collected over 30 days below `fees.network_fee_drift_ratio`
  × the gas spent (only where gas is paid in the payment token: no price oracle).

A transfer FAILED after its last attempt is alerted by the transfer engine itself.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.notifier import MONEY_ROLES, AdminNotifier
from app.core.config import settings
from app.core.platform_settings import (
    FEES_NETWORK_FEE_DRIFT_RATIO,
    INVOICES_RELEASING_ALERT_HOURS,
    WALLETS_GAS_LOW_THRESHOLD,
    platform_settings,
)
from app.core.redis import get_redis
from app.models.admin import AdminRole
from app.models.invoices import Invoice, InvoiceStatus
from app.models.ledger import (
    LedgerAccount,
    LedgerAccountKind,
    LedgerEntry,
    LedgerTransaction,
    LedgerTxStatus,
    LedgerTxType,
)
from app.models.payments import PlatformWallet, PlatformWalletPurpose
from app.models.transfers import Transfer
from app.payments.accounts import (
    NETWORK_FEE_SUB_REF,
    PLATFORM_FEE_SUB_REF,
    escrow_account,
)
from app.payments.approvals import unclaimed_total
from app.payments.balances import polled
from app.payments.ledger import available, confirmed_balance, pending_out
from app.payments.registry import enabled_chains, get_gateway
from app.payments.release import RELEASE_KINDS

logger = logging.getLogger(__name__)

_ONCE_SECONDS = 7 * 24 * 3600


async def _first_time(key: str, seconds: int = _ONCE_SECONDS) -> bool:
    try:
        return bool(await (await get_redis()).set(f"alerts:{key}", "1", nx=True, ex=seconds))
    except RedisError:
        return True


def _admin_invoice_url(invoice_id: uuid.UUID) -> str:
    return f"{settings.FRONTEND_URL.rstrip('/')}/admin/invoices/{invoice_id}"


async def releasing_too_long(db: AsyncSession, now: datetime) -> int:
    """Invoices whose payout or fee transfer has waited longer than the setting."""
    hours = await platform_settings.get(db, INVOICES_RELEASING_ALERT_HOURS)
    rows = (
        await db.execute(
            select(Invoice.id, Invoice.chain, func.min(Transfer.created_at))
            .join(Transfer, Transfer.invoice_id == Invoice.id)
            .where(Invoice.status == InvoiceStatus.RELEASING, Transfer.kind.in_(RELEASE_KINDS))
            .group_by(Invoice.id, Invoice.chain)
            .having(func.min(Transfer.created_at) <= now - timedelta(hours=hours))
        )
    ).all()
    sent = 0
    for invoice_id, chain, since in rows:
        if not await _first_time(f"releasing:{invoice_id}"):
            continue
        AdminNotifier.notify(
            db,
            "admin_invoice_releasing",
            MONEY_ROLES,
            {
                "invoice_id": str(invoice_id),
                "chain": chain.value,
                "hours": hours,
                "since": since.strftime("%Y-%m-%d %H:%M UTC"),
                "admin_url": _admin_invoice_url(invoice_id),
            },
            about=invoice_id,
        )
        sent += 1
    return sent


async def escrow_residue(db: AsyncSession) -> int:
    """Finished invoices whose escrow sub-account isn't empty and nothing is leaving it."""
    invoices = await db.scalars(
        select(Invoice)
        .join(LedgerAccount, LedgerAccount.invoice_id == Invoice.id)
        .where(
            Invoice.status.in_((InvoiceStatus.DISBURSED, InvoiceStatus.REFUNDED)),
            LedgerAccount.kind == LedgerAccountKind.CUSTODIAL,
            LedgerAccount.balance_base != 0,
        )
        .distinct()
    )
    sent = 0
    for invoice in list(invoices):
        escrow = await escrow_account(db, invoice)
        balance = await confirmed_balance(db, escrow.id)
        if balance == 0 or await pending_out(db, escrow.id):
            continue
        if not await _first_time(f"residue:{invoice.id}:{balance}"):
            continue
        AdminNotifier.notify(
            db,
            "admin_escrow_residue",
            MONEY_ROLES,
            {
                "invoice_id": str(invoice.id),
                "status": invoice.status.value,
                "chain": invoice.chain.value,
                "token": invoice.token,
                "address": escrow.address,
                "balance": str(balance),
                "admin_url": _admin_invoice_url(invoice.id),
            },
            about=invoice.id,
        )
        sent += 1
    return sent


async def low_gas_wallets(db: AsyncSession) -> int:
    """GAS wallets below `wallets.gas_low_threshold` (once per low spell)."""
    thresholds = await platform_settings.get(db, WALLETS_GAS_LOW_THRESHOLD)
    sent = 0
    for wallet in await db.scalars(
        select(PlatformWallet).where(
            PlatformWallet.purpose == PlatformWalletPurpose.GAS,
            PlatformWallet.chain.in_(enabled_chains()),
        )
    ):
        threshold = thresholds.get(wallet.chain.value)
        if threshold is None:
            continue
        token = get_gateway(wallet.chain).config.native_token.symbol.value
        balance = await polled(db, wallet.custody_wallet_id, token)
        key = f"low_gas:{wallet.id}"
        if balance >= int(threshold):
            try:
                await (await get_redis()).delete(f"alerts:{key}")
            except RedisError:
                pass
            continue
        if not await _first_time(key):
            continue
        AdminNotifier.notify(
            db,
            "admin_low_gas_wallet",
            MONEY_ROLES,
            {
                "chain": wallet.chain.value,
                "address": wallet.custody_wallet.address,
                "token": token,
                "balance": str(balance),
                "threshold": str(threshold),
            },
            about=wallet.id,
        )
        sent += 1
    return sent


async def _credited_30d(db: AsyncSession, chain: Any, token: str, sub_ref: str) -> int:
    since = datetime.now(UTC) - timedelta(days=30)
    total = await db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount_base), 0))
        .join(LedgerTransaction, LedgerTransaction.id == LedgerEntry.transaction_id)
        .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
        .join(PlatformWallet, PlatformWallet.custody_wallet_id == LedgerAccount.custody_wallet_id)
        .where(
            PlatformWallet.purpose == PlatformWalletPurpose.FEES,
            LedgerAccount.chain == chain,
            LedgerAccount.token == token,
            LedgerAccount.sub_ref == sub_ref,
            LedgerEntry.amount_base > 0,
            LedgerTransaction.status == LedgerTxStatus.CONFIRMED,
            LedgerTransaction.confirmed_at >= since,
        )
    )
    return int(total or 0)


async def _gas_30d(db: AsyncSession, chain: Any) -> dict[str, int]:
    since = datetime.now(UTC) - timedelta(days=30)
    rows = (
        await db.execute(
            select(LedgerTransaction.token, func.coalesce(func.sum(LedgerEntry.amount_base), 0))
            .join(LedgerEntry, LedgerEntry.transaction_id == LedgerTransaction.id)
            .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
            .where(
                LedgerTransaction.type == LedgerTxType.GAS,
                LedgerTransaction.status == LedgerTxStatus.CONFIRMED,
                LedgerTransaction.chain == chain,
                LedgerTransaction.confirmed_at >= since,
                LedgerAccount.kind == LedgerAccountKind.NETWORK,
            )
            .group_by(LedgerTransaction.token)
        )
    ).all()
    return {token: int(total) for token, total in rows}


async def network_fee_drift(db: AsyncSession) -> int:
    """Network fees collected vs gas spent over 30 days, per chain (FINANCE)."""
    ratio_floor = await platform_settings.get(db, FEES_NETWORK_FEE_DRIFT_RATIO)
    sent = 0
    for chain in enabled_chains():
        config = get_gateway(chain).config
        token = config.usdc.symbol.value
        if config.native_token.symbol.value != token:
            continue  # gas in another token: nothing to compare without a price
        gas = (await _gas_30d(db, chain)).get(token, 0)
        if gas <= 0:
            continue
        collected = await _credited_30d(db, chain, token, NETWORK_FEE_SUB_REF)
        ratio = collected / gas
        if ratio >= ratio_floor:
            continue
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        if not await _first_time(f"fee_drift:{chain.value}:{day}", 24 * 3600):
            continue
        AdminNotifier.notify(
            db,
            "admin_network_fee_drift",
            (AdminRole.FINANCE,),
            {
                "chain": chain.value,
                "token": token,
                "collected": str(collected),
                "gas_spent": str(gas),
                "ratio": f"{ratio:.2f}",
                "threshold": f"{ratio_floor:.2f}",
            },
            about=uuid.uuid5(uuid.NAMESPACE_URL, f"fee-drift:{chain.value}"),
        )
        sent += 1
    return sent


async def run_alerts(db: AsyncSession, *, now: datetime | None = None) -> dict[str, int]:
    """Every check above (the caller commits)."""
    current = now or datetime.now(UTC)
    return {
        "releasing": await releasing_too_long(db, current),
        "residue": await escrow_residue(db),
        "low_gas": await low_gas_wallets(db),
        "fee_drift": await network_fee_drift(db),
    }


# ── The fee and gas report ────────────────────────────────────────────────────


async def fee_report(db: AsyncSession) -> list[dict[str, Any]]:
    """Per chain: FEES revenue and unclaimed refunds, GAS balance, 30-day fees and gas."""
    out = []
    for chain in enabled_chains():
        config = get_gateway(chain).config
        token = config.usdc.symbol.value
        fees = await db.scalar(
            select(PlatformWallet).where(
                PlatformWallet.chain == chain, PlatformWallet.purpose == PlatformWalletPurpose.FEES
            )
        )
        gas = await db.scalar(
            select(PlatformWallet).where(
                PlatformWallet.chain == chain, PlatformWallet.purpose == PlatformWalletPurpose.GAS
            )
        )
        balances: dict[str, str] = {}
        unclaimed = 0
        if fees is not None:
            for sub_ref in (PLATFORM_FEE_SUB_REF, NETWORK_FEE_SUB_REF):
                found = await db.scalar(
                    select(LedgerAccount.id).where(
                        LedgerAccount.chain == chain,
                        LedgerAccount.token == token,
                        LedgerAccount.address == fees.custody_wallet.address,
                        LedgerAccount.sub_ref == sub_ref,
                    )
                )
                balances[sub_ref] = str(await available(db, found) if found else 0)
            unclaimed = await unclaimed_total(db, chain, token)
        native = config.native_token.symbol.value
        out.append(
            {
                "chain": chain.value,
                "token": token,
                "fees": {
                    "address": fees.custody_wallet.address if fees else None,
                    "availableBase": balances,
                    "unclaimedRefundsBase": str(unclaimed),
                    "polledBase": str(await polled(db, fees.custody_wallet_id, token))
                    if fees
                    else "0",
                },
                "gas": {
                    "address": gas.custody_wallet.address if gas else None,
                    "token": native,
                    "polledBase": str(await polled(db, gas.custody_wallet_id, native))
                    if gas
                    else "0",
                },
                "last30Days": {
                    "platformFeeBase": str(
                        await _credited_30d(db, chain, token, PLATFORM_FEE_SUB_REF)
                    ),
                    "networkFeeBase": str(
                        await _credited_30d(db, chain, token, NETWORK_FEE_SUB_REF)
                    ),
                    "gasSpentBase": {k: str(v) for k, v in (await _gas_30d(db, chain)).items()},
                },
            }
        )
    return out


__all__ = [
    "escrow_residue",
    "fee_report",
    "low_gas_wallets",
    "network_fee_drift",
    "releasing_too_long",
    "run_alerts",
]
