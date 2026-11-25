"""Invoice and payment timers (Phase 7); logic in `app.payments.matcher` and the ledger."""

from __future__ import annotations

import logging

from app.core.database import AsyncSessionLocal
from app.indexers import heartbeat
from app.indexers.registry import build_indexers
from app.payments.ledger import recompute_balances
from app.payments.matcher import expire_due, match_pending
from app.tasks.tracking import tracked_task

logger = logging.getLogger(__name__)


@tracked_task("invoices.expire")
async def expire_unpaid_invoices() -> dict[str, int]:
    """Open invoices past expiry → EXPIRED (their jobs too); partial payments are refunded."""
    count = await expire_due()
    if count:
        logger.info("Expired %d invoice(s)", count)
    return {"expired": count}


@tracked_task("payments.match_pending")
async def match_pending_deposits() -> dict[str, int]:
    """Match FINAL deposits the outbox path hasn't (the safety net)."""
    return {"matched": await match_pending()}


@tracked_task("ledger.recompute_balances")
async def recompute_ledger_balances() -> dict[str, int]:
    """Check cached ledger balances against their entries; fix and log drift."""
    async with AsyncSessionLocal() as db:
        mismatches = await recompute_balances(db)
        await db.commit()
    return {"mismatches": len(mismatches)}


@tracked_task("indexers.heartbeat_check")
async def check_indexer_heartbeats() -> dict[str, int]:
    """Alert OPS and SUPERADMIN when an indexer stopped beating."""
    async with AsyncSessionLocal() as db:
        alerted = await heartbeat.check(db, build_indexers())
        await db.commit()
    return {"alerted": len(alerted)}
