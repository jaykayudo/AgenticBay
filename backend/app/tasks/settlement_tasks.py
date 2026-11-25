"""Settlement and wallet timers (Phase 8): the transfer engine, balance polls,
reconciliation. Logic in `app.payments.transfer_engine` and `app.payments.balances`."""

from __future__ import annotations

import logging

from sqlalchemy import select

from app.core.celery_app import QUEUE_SETTLEMENT
from app.core.database import AsyncSessionLocal
from app.models.user_wallets import ActivationStatus, UserPlatformWallet
from app.payments.balances import reconcile, sync_all
from app.payments.platform_wallets import refresh_activation, warn_low_gas
from app.payments.transfer_engine import SETTLEMENT_TASK, run_settlement
from app.tasks.tracking import tracked_task

logger = logging.getLogger(__name__)


@tracked_task(SETTLEMENT_TASK, queue=QUEUE_SETTLEMENT, lock_seconds=120)
async def process_settlement() -> dict[str, int]:
    """Send due transfers (one in flight per source wallet) and confirm submitted ones."""
    report = await run_settlement()
    return {
        "submitted": report.submitted,
        "confirmed": report.confirmed,
        "retrying": report.retrying,
        "failed": report.failed,
    }


@tracked_task("wallets.sync_balances")
async def sync_wallet_balances() -> dict[str, int]:
    """Poll every custody wallet's balances; advance activations; warn on low gas."""
    polled = await sync_all()
    activated = warned = 0
    async with AsyncSessionLocal() as db:
        wallets = list(await db.scalars(select(UserPlatformWallet)))
        for wallet in wallets:
            before = wallet.activation_status
            after = await refresh_activation(db, wallet)
            activated += int(before != after and after == ActivationStatus.ACTIVE)
            warned += int(await warn_low_gas(db, wallet))
        await db.commit()
    return {"polled": polled, "activated": activated, "low_gas_warnings": warned}


@tracked_task("ledger.reconcile")
async def reconcile_ledger() -> dict[str, int]:
    """Compare custodial ledger balances with polled balances; alert on drift."""
    async with AsyncSessionLocal() as db:
        drifts = await reconcile(db)
        await db.commit()
    return {"drifts": len(drifts)}
