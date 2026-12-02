"""Messages from the orchestrator to a session's user agent and service agent.

`Outbound` writes each message to the log (undelivered) in the caller's
transaction; `flush()`, called after commit, wakes whichever instance holds the
peer's socket (`relay`). A message to a peer that is offline waits in the log
and is replayed, in order, when it reconnects.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import AsyncSessionLocal
from app.models.sessions import MessageKind, SessionMessage
from app.sessions import cache, messages
from app.sessions.peers import DIRECTION_TO, SERVICE, USER, Peer
from app.sessions.relay import session_relay

__all__ = ["SERVICE", "USER", "Outbound", "Peer", "deliver_after_commit", "unit_of_work"]


class Outbound:
    """Protocol messages staged in one transaction, delivered after it commits."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self._woken: set[tuple[uuid.UUID, Peer]] = set()
        self._stale: set[uuid.UUID] = set()

    def session_changed(self, session_id: uuid.UUID) -> None:
        """The session row changed: drop its cached copy after commit."""
        self._stale.add(session_id)

    async def to_user(
        self,
        session_id: uuid.UUID,
        type: str,
        data: dict[str, Any] | None = None,
        *,
        job_id: uuid.UUID | None = None,
    ) -> SessionMessage:
        """Queue `{"type", "data"}` for the user agent."""
        return await self._stage(session_id, USER, type, {"type": type, "data": data or {}}, job_id)

    async def error(self, session_id: uuid.UUID, error_type: str, message: str) -> SessionMessage:
        """Queue an ERROR for the user agent."""
        return await self.to_user(
            session_id, "ERROR", {"error_type": error_type, "message": message}
        )

    async def to_service(
        self, session_id: uuid.UUID, payload: dict[str, Any], *, job_id: uuid.UUID | None = None
    ) -> SessionMessage:
        """Queue a message for the service agent: `{"type", "data"}` or `{"command", ...}`."""
        type = str(payload.get("type") or payload.get("command") or "MESSAGE")
        return await self._stage(session_id, SERVICE, type, payload, job_id)

    async def _stage(
        self,
        session_id: uuid.UUID,
        peer: Peer,
        type: str,
        payload: dict[str, Any],
        job_id: uuid.UUID | None,
    ) -> SessionMessage:
        message = await messages.append(
            self.db,
            session_id,
            direction=DIRECTION_TO[peer],
            kind=MessageKind.PROTOCOL,
            type=type,
            payload=payload,
            job_id=job_id,
        )
        self._woken.add((session_id, peer))
        return message

    async def flush(self) -> None:
        """Wake the peers that got messages. Call after commit; never raises."""
        stale, self._stale = self._stale, set()
        for session_id in stale:
            await cache.invalidate(session_id)
        woken, self._woken = self._woken, set()
        for session_id, peer in woken:
            await session_relay.wake(session_id, peer)
        # The browser's feed shows these messages (and the user agent's own, FE-05)
        changed = messages.feed_sessions(self.db) | {session_id for session_id, _ in woken}
        for session_id in changed:
            await session_relay.notify_feed(session_id)


_PENDING_FLUSHES: set[asyncio.Task[None]] = set()


def deliver_after_commit(db: AsyncSession, out: Outbound) -> None:
    """For code that doesn't commit itself (an outbox handler): wake the peers once
    the caller's transaction commits."""

    def _after_commit(session: Any) -> None:
        del session
        task = asyncio.get_running_loop().create_task(out.flush())
        _PENDING_FLUSHES.add(task)
        task.add_done_callback(_PENDING_FLUSHES.discard)

    event.listen(db.sync_session, "after_commit", _after_commit, once=True)


@asynccontextmanager
async def unit_of_work(
    session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
) -> AsyncIterator[tuple[AsyncSession, Outbound]]:
    """A transaction plus an Outbound: commits on success, then delivers."""
    async with session_factory() as db:
        out = Outbound(db)
        yield db, out
        await db.commit()
    await out.flush()
