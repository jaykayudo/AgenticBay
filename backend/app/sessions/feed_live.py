"""Pushing the session feed to the browser's chat socket (FE-05, D-86).

One `FeedFollower` per open chat socket. Whenever the session's transcript changes
(on any instance, see `SessionRelay.notify_feed`), it sends the events after the
last seq it sent, each as `{"type": "FEED_EVENT", "data": event}`. Invoices are
pushed on every invoice message, and again whenever an invoice's state changes
without a message (released, refunded), so the card updates in place by id.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import AsyncSessionLocal
from app.models.sessions import Session, SessionMessage
from app.sessions import feed_models as fm
from app.sessions.feed import FeedBuilder
from app.sessions.relay import session_relay

logger = logging.getLogger(__name__)

Send = Callable[[dict[str, Any]], Awaitable[None]]


def feed_frame(event: fm.FeedModel) -> dict[str, Any]:
    """A FEED_EVENT frame for the browser."""
    return {"type": "FEED_EVENT", "data": event.model_dump(mode="json", by_alias=True)}


class FeedFollower:
    """Sends a session's new feed events to one browser socket."""

    def __init__(
        self,
        session_id: uuid.UUID,
        send: Send,
        *,
        after_seq: int,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
    ) -> None:
        self.session_id = session_id
        self.send = send
        self.last_seq = after_seq
        self.session_factory = session_factory
        self._invoices: dict[str, str] = {}
        self._lock = asyncio.Lock()
        self._dirty = False

    async def start(self) -> None:
        """Follow the session; sends anything after `after_seq` straight away."""
        await session_relay.follow_feed(self.session_id, self.changed)
        await self.changed()

    def stop(self) -> None:
        """Stop following (the socket closed)."""
        session_relay.unfollow_feed(self.session_id, self.changed)

    async def changed(self) -> None:
        """Push what's new; overlapping calls collapse into one more pass."""
        if self._lock.locked():
            self._dirty = True
            return
        async with self._lock:
            while True:
                self._dirty = False
                try:
                    await self._push()
                except Exception:
                    logger.exception("Feed push failed for session %s", self.session_id)
                if not self._dirty:
                    return

    async def _push(self) -> None:
        async with self.session_factory() as db:
            session = await db.get(Session, self.session_id)
            if session is None:
                return
            rows = list(
                await db.scalars(
                    select(SessionMessage)
                    .where(SessionMessage.session_id == self.session_id)
                    .order_by(SessionMessage.seq)
                )
            )
            builder = await FeedBuilder(db, session).load(rows)
            events = await builder.events(rows, collapse_invoices=False)
            fresh = [e for e in events if e.seq > self.last_seq]
            for event in fresh:
                if isinstance(event, fm.InvoiceEvent):
                    self._invoices[event.data.id] = event.data.model_dump_json()
                await self.send(feed_frame(event))
            if rows:
                self.last_seq = max(self.last_seq, rows[-1].seq)
            # Invoices whose state moved without a message (a payout, a refund)
            for invoice in builder.invoices.values():
                data = builder.invoice_data(invoice)
                snapshot = data.model_dump_json()
                key = str(invoice.id)
                if key in self._invoices and self._invoices[key] != snapshot:
                    event = fm.InvoiceEvent(
                        seq=self.last_seq,
                        at=invoice.updated_at.isoformat() if invoice.updated_at else "",
                        side="system",
                        job_id=str(invoice.job_id),
                        job_label=builder.job_label(invoice.job_id),
                        data=data,
                    )
                    await self.send(feed_frame(event))
                self._invoices[key] = snapshot
