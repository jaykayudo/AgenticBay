"""Writing events, and waking the dispatcher right after the commit."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import event, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.celery_app import celery_app
from app.core.config import settings
from app.models.outbox import OutboxEvent

logger = logging.getLogger(__name__)

_DISPATCH_REQUESTED = "outbox_dispatch_requested"
DISPATCH_TASK = "outbox.dispatch"


class OutboxWriter:
    """Adds events to the caller's transaction."""

    @staticmethod
    def add(
        db: AsyncSession,
        event_type: str,
        *,
        aggregate_type: str,
        aggregate_id: uuid.UUID,
        payload: dict[str, Any],
        delay: timedelta | None = None,
    ) -> OutboxEvent:
        """Stage an event; it exists only if the caller's transaction commits.

        `event_type` is past tense `aggregate.verb` (for example `invoice.paid`).
        `payload` is a JSON snapshot of what the handler needs; money as base-unit
        strings. `delay` schedules the event for later instead of now.
        """
        outbox_event = OutboxEvent(
            event_type=event_type,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            payload=payload,
            attempts=0,
        )
        if delay is not None:
            outbox_event.available_at = func.now() + delay
        db.add(outbox_event)
        db.sync_session.info[_DISPATCH_REQUESTED] = True
        return outbox_event


def request_dispatch() -> None:
    """Ask a worker to dispatch now. Never raises: the beat sweep is the safety net."""
    if not settings.OUTBOX_DISPATCH_ON_COMMIT:
        return
    try:
        celery_app.send_task(DISPATCH_TASK, kwargs={"_trigger": "EVENT"})
    except Exception:
        logger.warning("Could not enqueue %s; the beat sweep will pick it up", DISPATCH_TASK)


@event.listens_for(Session, "after_commit")
def _dispatch_after_commit(session: Session) -> None:
    if session.info.pop(_DISPATCH_REQUESTED, False):
        request_dispatch()


@event.listens_for(Session, "after_rollback")
def _forget_after_rollback(session: Session) -> None:
    session.info.pop(_DISPATCH_REQUESTED, None)
