"""Notification delivery tasks on the `notifications` queue."""

from __future__ import annotations

import uuid
from typing import Any

from app.core.celery_app import celery_app, run_async
from app.core.database import AsyncSessionLocal
from app.notifications.delivery import SEND_EMAIL_TASK, SEND_PUSH_TASK
from app.notifications.email import EmailService
from app.notifications.push import PushService


# Not tracked in task_runs (one run per email); Celery retries transport failures.
@celery_app.task(
    name=SEND_EMAIL_TASK,
    autoretry_for=(Exception,),
    retry_backoff=10,
    retry_backoff_max=600,
    max_retries=5,
)
def send_email(event: str, to: str, data: dict[str, Any]) -> None:
    """Render catalogue email `event` and send it to `to`."""
    run_async(EmailService().send(event, to, data))


async def _push(user_id: str, payload: dict[str, Any]) -> dict[str, int]:
    async with AsyncSessionLocal() as db:
        report = await PushService(db).send(uuid.UUID(user_id), payload)
    return {"sent": report.sent, "removed": report.removed, "failed": report.failed}


# Not retried: a push is best effort and the in-app row already exists.
@celery_app.task(name=SEND_PUSH_TASK)
def send_push(user_id: str, payload: dict[str, Any]) -> dict[str, int]:
    """Push `payload` to every subscription of the user."""
    return run_async(_push(user_id, payload))
