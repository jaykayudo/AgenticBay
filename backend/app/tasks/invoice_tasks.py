from __future__ import annotations

import logging

from app.core.database import AsyncSessionLocal
from app.models.invoices import InvoiceStatus
from app.repositories.invoice_repo import InvoiceRepository
from app.repositories.wallet_repo import EscrowWalletRepository
from app.services.circle_client import CircleClient
from app.services.escrow_wallet_service import EscrowWalletService
from app.services.invoice_service import InvoiceService
from app.tasks.tracking import tracked_task

logger = logging.getLogger(__name__)

_invoice_svc = InvoiceService()
_escrow_svc = EscrowWalletService(CircleClient())


@tracked_task("invoices.expire")
async def expire_unpaid_invoices() -> dict[str, int]:
    """Mark unpaid invoices past expiry as EXPIRED (rewritten in Phase 7)."""
    count = await _invoice_svc.expire_unpaid_invoices()
    if count:
        logger.info("Expired %d unpaid invoice(s)", count)
    return {"expired": count}


@tracked_task("wallets.sync_balances")
async def sync_wallet_balances() -> None:
    """Refresh current_balance on all escrow wallets (on-chain polling from Phase 8)."""
    await _escrow_svc.sync_all_balances()


@tracked_task("escrow.reconcile_locked")
async def reconcile_locked_wallets() -> dict[str, int]:
    """Release LOCKED escrow wallets whose invoice is no longer active (removed in Phase 7)."""
    async with AsyncSessionLocal() as session:
        locked = await EscrowWalletRepository(session).get_all_locked()

    released = 0
    for wallet in locked:
        if not wallet.locked_invoice_id:
            await _escrow_svc.release_wallet(str(wallet.id))
            released += 1
            continue
        async with AsyncSessionLocal() as session:
            invoice = await InvoiceRepository(session).get_by_id(wallet.locked_invoice_id)
        if invoice and invoice.status in (
            InvoiceStatus.PENDING,
            InvoiceStatus.PAYMENT_CHECKING,
            InvoiceStatus.PENDING_RELEASE,
            InvoiceStatus.DISBURSING,
        ):
            continue  # legitimately locked
        logger.warning(
            "Releasing orphaned wallet %s (invoice %s status=%s)",
            wallet.id,
            wallet.locked_invoice_id,
            invoice.status if invoice else "missing",
        )
        await _escrow_svc.release_wallet(str(wallet.id))
        released += 1
    return {"locked": len(locked), "released": released}
