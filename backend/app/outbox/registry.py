"""Handlers by event type. Later phases register theirs (for example `invoice.paid`).

An event whose type has no handler yet is not claimed: it waits, pending, until
a later phase registers one (Phase 5 writes `job.accepted`, `job.cancelled` and
`job.failed`; Phase 9 adds the money handlers that act on them).
"""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox import OutboxEvent

OutboxHandler = Callable[[AsyncSession, OutboxEvent], Awaitable[None]]

_handlers: dict[str, OutboxHandler] = {}

# Every module that registers handlers. The dispatcher imports them before claiming
# events, so no process can dispatch with a handler missing.
HANDLER_MODULES = [
    "app.notifications.handlers",
    "app.admin.notifier",
    "app.sessions.reviews",
    "app.payments.handlers",
]


def load_handlers() -> None:
    """Import every handler module (idempotent)."""
    for module in HANDLER_MODULES:
        importlib.import_module(module)


def outbox_handler(event_type: str) -> Callable[[OutboxHandler], OutboxHandler]:
    """Register the handler for `event_type` (one per type).

    The handler gets the dispatcher's session: its writes commit together with
    `processed_at`, and roll back if it raises. It must be idempotent, and should
    queue slow I/O as its own Celery task rather than do it inline.
    """

    def register(handler: OutboxHandler) -> OutboxHandler:
        if event_type in _handlers:
            raise ValueError(f"an outbox handler for {event_type} is already registered")
        _handlers[event_type] = handler
        return handler

    return register


def registered_types() -> list[str]:
    """Event types that have a handler in this process."""
    return sorted(_handlers)


def handler_for(event_type: str) -> OutboxHandler | None:
    """The registered handler, or None."""
    return _handlers.get(event_type)
