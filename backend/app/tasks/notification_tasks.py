"""Notification delivery tasks on the `notifications` queue."""

from __future__ import annotations

from typing import Any

from app.core.celery_app import celery_app, run_async
from app.notifications.delivery import SEND_EMAIL_TASK
from app.notifications.email import EmailService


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
