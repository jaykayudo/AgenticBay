"""Outbox tasks: dispatch (after each commit and every OUTBOX_SWEEP_SECONDS) and cleanup."""

from __future__ import annotations

import logging
from typing import Any

from app.core.celery_app import QUEUE_DEFAULT, celery_app, run_async
from app.outbox.dispatcher import delete_processed, dispatch_pending
from app.outbox.writer import DISPATCH_TASK
from app.tasks.tracking import tracked_task

logger = logging.getLogger(__name__)

DISPATCH_BATCH = 100

celery_app.conf.task_routes[DISPATCH_TASK] = {"queue": QUEUE_DEFAULT}


# Not a tracked task: it runs after nearly every commit, and each event already records
# its own attempts, outcome and error on its outbox_events row.
@celery_app.task(name=DISPATCH_TASK)
def dispatch_outbox(_trigger: str = "MANUAL") -> dict[str, Any]:
    """Run due outbox events; re-enqueue itself while a full batch was handled."""
    report = run_async(dispatch_pending(limit=DISPATCH_BATCH))
    if report.handled >= DISPATCH_BATCH:
        celery_app.send_task(DISPATCH_TASK, kwargs={"_trigger": "EVENT"})
    if report.handled:
        logger.info(
            "outbox: %d processed, %d retrying, %d failed",
            report.processed,
            report.retrying,
            report.failed,
        )
    return {"processed": report.processed, "retrying": report.retrying, "failed": report.failed}


@tracked_task("outbox.cleanup")
async def cleanup_outbox() -> dict[str, int]:
    """Delete events processed more than `outbox.retention_days` ago."""
    return {"deleted": await delete_processed()}
