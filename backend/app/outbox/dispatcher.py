"""Claiming and running pending outbox events, retries, giving up, cleanup."""

from __future__ import annotations

import logging
import traceback
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import ColumnElement, and_, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.admin.notifier import ADMIN_NOTIFICATION, AdminNotifier
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import (
    OUTBOX_MAX_ATTEMPTS,
    OUTBOX_RETENTION_DAYS,
    platform_settings,
)
from app.models.admin import AdminRole
from app.models.outbox import OutboxEvent
from app.outbox.registry import handler_for, load_handlers, registered_types

logger = logging.getLogger(__name__)

BACKOFF_BASE_SECONDS = 5
BACKOFF_MAX_SECONDS = 3600
_MAX_ERROR_CHARS = 4000

SessionFactory = async_sessionmaker[AsyncSession]


class NoHandlerError(LookupError):
    """No handler is registered for the event type."""


@dataclass
class DispatchReport:
    """What one dispatch run did."""

    processed: int = 0
    retrying: int = 0
    failed: int = 0

    @property
    def handled(self) -> int:
        """Events claimed in this run."""
        return self.processed + self.retrying + self.failed


def backoff_seconds(attempts: int) -> int:
    """Delay before the next try after `attempts` failures: 5, 10, 20 … capped at 1 hour."""
    return int(min(BACKOFF_BASE_SECONDS * 2 ** (attempts - 1), BACKOFF_MAX_SECONDS))


def _pending() -> ColumnElement[bool]:
    """Rows still waiting: neither processed nor given up."""
    return and_(OutboxEvent.processed_at.is_(None), OutboxEvent.failed_at.is_(None))


async def _run_one(db: AsyncSession, outbox_event: OutboxEvent, max_attempts: int) -> str:
    """Run the handler for one claimed event and record the outcome on the row."""
    outbox_event.attempts += 1
    try:
        handler = handler_for(outbox_event.event_type)
        if handler is None:
            raise NoHandlerError(f"no outbox handler for {outbox_event.event_type}")
        async with db.begin_nested():  # the handler's writes roll back on failure
            await handler(db, outbox_event)
    except Exception as exc:
        outbox_event.last_error = "".join(traceback.format_exception_only(type(exc), exc)).strip()[
            :_MAX_ERROR_CHARS
        ]
        if outbox_event.attempts >= max_attempts:
            outbox_event.failed_at = func.now()
            if outbox_event.event_type != ADMIN_NOTIFICATION:  # never alert about alerts
                AdminNotifier.notify(
                    db,
                    "admin_outbox_failed",
                    [AdminRole.SUPERADMIN],
                    {
                        "event_id": str(outbox_event.id),
                        "event_type": outbox_event.event_type,
                        "attempts": outbox_event.attempts,
                        "last_error": outbox_event.last_error,
                    },
                    about=outbox_event.id,
                )
            logger.critical(
                "Outbox event %s (%s) failed %d times and was given up: %s",
                outbox_event.id,
                outbox_event.event_type,
                outbox_event.attempts,
                outbox_event.last_error,
            )
            return "failed"
        delay = timedelta(seconds=backoff_seconds(outbox_event.attempts))
        outbox_event.available_at = func.now() + delay
        return "retrying"
    outbox_event.processed_at = func.now()
    return "processed"


async def dispatch_pending(
    *,
    limit: int = 100,
    max_attempts: int | None = None,
    session_factory: SessionFactory = AsyncSessionLocal,
) -> DispatchReport:
    """Run up to `limit` due events, one transaction each.

    Each event is claimed with `FOR UPDATE SKIP LOCKED`, so concurrent dispatchers
    never run the same event; its handler's writes and `processed_at` commit together.
    """
    load_handlers()
    if max_attempts is None:
        async with session_factory() as db:
            max_attempts = await platform_settings.get(db, OUTBOX_MAX_ATTEMPTS)

    report = DispatchReport()
    handled_types = registered_types()
    for _ in range(limit):
        async with session_factory() as db:
            outbox_event = await db.scalar(
                select(OutboxEvent)
                .where(
                    _pending(),
                    OutboxEvent.available_at <= func.now(),
                    OutboxEvent.event_type.in_(handled_types),
                )
                .order_by(OutboxEvent.available_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if outbox_event is None:
                break
            outcome = await _run_one(db, outbox_event, max_attempts)
            await db.commit()
        setattr(report, outcome, getattr(report, outcome) + 1)
    return report


async def delete_processed(*, session_factory: SessionFactory = AsyncSessionLocal) -> int:
    """Delete events processed more than `outbox.retention_days` ago. Failed rows stay."""
    async with session_factory() as db:
        days = await platform_settings.get(db, OUTBOX_RETENTION_DAYS)
        result = await db.execute(
            delete(OutboxEvent).where(OutboxEvent.processed_at < func.now() - timedelta(days=days))
        )
        await db.commit()
    return int(getattr(result, "rowcount", 0) or 0)


async def list_failed(*, session_factory: SessionFactory = AsyncSessionLocal) -> list[OutboxEvent]:
    """Events that were given up, newest first."""
    async with session_factory() as db:
        rows = await db.scalars(
            select(OutboxEvent)
            .where(OutboxEvent.failed_at.is_not(None))
            .order_by(OutboxEvent.failed_at.desc())
        )
        return list(rows)


async def retry_failed(
    event_id: uuid.UUID, *, session_factory: SessionFactory = AsyncSessionLocal
) -> bool:
    """Put a failed event back to pending, due now, with its attempt count reset."""
    async with session_factory() as db:
        result = await db.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == event_id, OutboxEvent.failed_at.is_not(None))
            .values(failed_at=None, attempts=0, available_at=func.now())
        )
        await db.commit()
    return bool(getattr(result, "rowcount", 0))
