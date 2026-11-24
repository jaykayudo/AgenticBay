"""Hand-offs to the Celery `notifications` queue. Tests patch these two functions."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic_core import to_jsonable_python

from app.core.celery_app import QUEUE_NOTIFICATIONS, celery_app

SEND_EMAIL_TASK = "notifications.send_email"
SEND_PUSH_TASK = "notifications.send_push"

celery_app.conf.task_routes[SEND_EMAIL_TASK] = {"queue": QUEUE_NOTIFICATIONS}
celery_app.conf.task_routes[SEND_PUSH_TASK] = {"queue": QUEUE_NOTIFICATIONS}


def enqueue_email(event: str, to: str, data: dict[str, Any]) -> None:
    """Queue a catalogue email; the worker renders and sends it."""
    celery_app.send_task(
        SEND_EMAIL_TASK, kwargs={"event": event, "to": to, "data": to_jsonable_python(data)}
    )


def enqueue_push(user_id: uuid.UUID, payload: dict[str, Any]) -> None:
    """Queue a Web Push to every subscription of the user."""
    celery_app.send_task(
        SEND_PUSH_TASK, kwargs={"user_id": str(user_id), "payload": to_jsonable_python(payload)}
    )
