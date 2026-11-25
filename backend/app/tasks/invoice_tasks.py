"""Invoice timers (interim; Phase 7 rewrites invoices)."""

from __future__ import annotations

import logging

from app.services.invoice_service import InvoiceService
from app.tasks.tracking import tracked_task

logger = logging.getLogger(__name__)


@tracked_task("invoices.expire")
async def expire_unpaid_invoices() -> dict[str, int]:
    """Mark unpaid invoices past expiry as EXPIRED; their escrow addresses go to cooldown."""
    count = await InvoiceService().expire_unpaid_invoices()
    if count:
        logger.info("Expired %d unpaid invoice(s)", count)
    return {"expired": count}
