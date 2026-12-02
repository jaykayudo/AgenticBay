"""Session sockets across web instances, with offline replay (C-9, GAP-SYS-01, GAP-ORC-12).

Each instance keeps the peers it holds (a service agent's socket, an external
user agent's socket, or the in-process user agent) and one Redis pattern
subscription to `session:*`. Writers never send directly: they log the message
(`Outbound`) and publish a wake-up on `session:{id}:{peer}`. The instance
holding that peer drains the peer's undelivered messages in `seq` order,
marking each delivered after it was sent. A peer that connects drains what it
missed the same way, so delivery is in order and at least once.

Presence keys (`session_peer:{id}:{peer}`, refreshed every 20 seconds) show
whether some instance holds a peer.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import AsyncSessionLocal
from app.core.redis import get_redis
from app.models.sessions import SessionMessage
from app.sessions import messages
from app.sessions.peers import DIRECTION_TO, Peer

logger = logging.getLogger(__name__)

Sender = Callable[[dict[str, Any]], Awaitable[None]]
FeedCallback = Callable[[], Coroutine[Any, Any, None]]

CHANNEL_PREFIX = "session"
_PRESENCE_PREFIX = "session_peer"
_SERVICE_LEFT_PREFIX = "session_service_left"
PRESENCE_TTL_SECONDS = 60
_HEARTBEAT_SECONDS = 20
INSTANCE_ID = uuid.uuid4().hex


def _key(session_id: uuid.UUID | str, peer: Peer) -> tuple[str, Peer]:
    return str(session_id), peer


class SessionRelay:
    """This instance's session peers and its Redis listener."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal
    ) -> None:
        self.session_factory = session_factory
        self._local: dict[tuple[str, Peer], Sender] = {}
        self._locks: dict[tuple[str, Peer], asyncio.Lock] = {}
        self._listener: asyncio.Task[None] | None = None
        self._heartbeat: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._drains: set[asyncio.Task[int]] = set()
        # Browser chat sockets following a session's feed (FE-05), by session id
        self._feed: dict[str, set[FeedCallback]] = {}
        self._feed_tasks: set[asyncio.Task[None]] = set()

    # ── Peers ────────────────────────────────────────────────────────────────────

    async def attach(self, session_id: uuid.UUID, peer: Peer, send: Sender) -> None:
        """Hold `peer` on this instance, then replay what it missed."""
        key = _key(session_id, peer)
        self._local[key] = send
        await self._touch(key)
        await self.ensure_listening()
        await self.drain(session_id, peer)

    async def detach(self, session_id: uuid.UUID, peer: Peer, send: Sender | None = None) -> None:
        """Stop holding `peer` (only if `send` is still the registered one)."""
        key = _key(session_id, peer)
        if send is not None and self._local.get(key) is not send:
            return
        self._local.pop(key, None)
        try:
            redis = await get_redis()
            await redis.delete(f"{_PRESENCE_PREFIX}:{key[0]}:{peer}")
            if peer == "service":
                await redis.set(f"{_SERVICE_LEFT_PREFIX}:{key[0]}", str(time.time()), ex=86_400)
        except RedisError:
            logger.warning("Presence clear failed for %s/%s", key[0], peer)

    def holds(self, session_id: uuid.UUID, peer: Peer) -> bool:
        """Whether this instance holds the peer."""
        return _key(session_id, peer) in self._local

    async def is_online(self, session_id: uuid.UUID, peer: Peer) -> bool:
        """Whether any instance holds the peer."""
        try:
            return bool(await (await get_redis()).exists(f"{_PRESENCE_PREFIX}:{session_id}:{peer}"))
        except RedisError:
            return self.holds(session_id, peer)

    async def service_left_at(self, session_id: uuid.UUID) -> float | None:
        """When the session's service agent last disconnected (epoch seconds), if known."""
        try:
            value = await (await get_redis()).get(f"{_SERVICE_LEFT_PREFIX}:{session_id}")
        except RedisError:
            return None
        return float(value) if value else None

    # ── Delivery ─────────────────────────────────────────────────────────────────

    async def wake(self, session_id: uuid.UUID, peer: Peer) -> None:
        """Tell whichever instance holds the peer to drain. Never raises."""
        if self.holds(session_id, peer):
            self._spawn_drain(str(session_id), peer)
            return
        try:
            await (await get_redis()).publish(f"{CHANNEL_PREFIX}:{session_id}:{peer}", "1")
        except RedisError:
            logger.warning("Session wake-up failed for %s/%s", session_id, peer)

    async def drain(self, session_id: uuid.UUID | str, peer: Peer) -> int:
        """Send the peer's undelivered messages in order; returns how many were sent."""
        key = _key(session_id, peer)
        if key not in self._local:
            return 0
        sid = uuid.UUID(key[0])
        sent = 0
        async with self._locks.setdefault(key, asyncio.Lock()):
            async with self.session_factory() as db:
                pending = [
                    (row.id, row.seq, dict(row.payload))
                    for row in await messages.undelivered(db, sid, DIRECTION_TO[peer])
                ]
            for message_id, seq, payload in pending:
                send = self._local.get(key)
                if send is None:
                    break
                try:
                    await send({**payload, "seq": seq})
                except Exception:
                    logger.warning("Delivery to %s/%s failed at seq %d", sid, peer, seq)
                    break
                async with self.session_factory() as db:
                    await db.execute(
                        update(SessionMessage)
                        .where(SessionMessage.id == message_id)
                        .values(delivered_at=datetime.now(UTC))
                    )
                    await db.commit()
                sent += 1
        return sent

    def _spawn_drain(self, session_id: str, peer: Peer) -> None:
        task = asyncio.create_task(self.drain(session_id, peer))
        self._drains.add(task)
        task.add_done_callback(self._drains.discard)

    # ── Feed followers ───────────────────────────────────────────────────────────

    async def follow_feed(self, session_id: uuid.UUID, callback: FeedCallback) -> None:
        """Call `callback` whenever the session's transcript changes (on any instance)."""
        self._feed.setdefault(str(session_id), set()).add(callback)
        await self.ensure_listening()

    def unfollow_feed(self, session_id: uuid.UUID, callback: FeedCallback) -> None:
        """Stop following."""
        callbacks = self._feed.get(str(session_id))
        if callbacks is not None:
            callbacks.discard(callback)
            if not callbacks:
                self._feed.pop(str(session_id), None)

    async def notify_feed(self, session_id: uuid.UUID | str) -> None:
        """The session got new messages: tell its followers here and elsewhere. Never raises."""
        self._run_feed(str(session_id))
        try:
            await (await get_redis()).publish(f"{CHANNEL_PREFIX}:{session_id}:feed", INSTANCE_ID)
        except Exception:  # noqa: BLE001 - a missed notify only delays the browser
            logger.warning("Feed notify failed for %s", session_id)

    def _run_feed(self, session_id: str) -> None:
        for callback in list(self._feed.get(session_id, ())):
            task: asyncio.Task[None] = asyncio.create_task(callback())
            self._feed_tasks.add(task)
            task.add_done_callback(self._feed_tasks.discard)

    # ── Listener and heartbeat ───────────────────────────────────────────────────

    async def ensure_listening(self) -> None:
        """Start the Redis listener and heartbeat if they aren't running."""
        if self._listener is None or self._listener.done():
            self._ready = asyncio.Event()
            self._listener = asyncio.create_task(self._listen(), name="session-relay")
            await asyncio.wait_for(self._ready.wait(), timeout=5)
        if self._heartbeat is None or self._heartbeat.done():
            self._heartbeat = asyncio.create_task(self._beat(), name="session-relay-heartbeat")

    async def _listen(self) -> None:
        pubsub = (await get_redis()).pubsub()
        await pubsub.psubscribe(f"{CHANNEL_PREFIX}:*")
        self._ready.set()
        try:
            async for message in pubsub.listen():
                if message.get("type") != "pmessage":
                    continue
                parts = str(message.get("channel", "")).split(":")
                if len(parts) == 3 and parts[2] == "feed":
                    if str(message.get("data")) != INSTANCE_ID:
                        self._run_feed(parts[1])
                    continue
                if len(parts) != 3 or parts[2] not in ("user", "service"):
                    continue
                key = (parts[1], parts[2])
                if key in self._local:
                    self._spawn_drain(parts[1], parts[2])  # type: ignore[arg-type]
        finally:
            with contextlib.suppress(Exception):
                await pubsub.aclose()  # type: ignore[no-untyped-call]

    async def _touch(self, key: tuple[str, Peer]) -> None:
        try:
            await (await get_redis()).set(
                f"{_PRESENCE_PREFIX}:{key[0]}:{key[1]}", INSTANCE_ID, ex=PRESENCE_TTL_SECONDS
            )
        except RedisError:
            logger.warning("Presence refresh failed for %s/%s", *key)

    async def _beat(self) -> None:
        while True:
            await asyncio.sleep(_HEARTBEAT_SECONDS)
            for key in list(self._local):
                await self._touch(key)

    async def close(self) -> None:
        """Stop the listener and heartbeat (app shutdown, tests)."""
        for task in (self._listener, self._heartbeat, *self._drains, *self._feed_tasks):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._listener = self._heartbeat = None
        self._local.clear()
        self._feed.clear()


session_relay = SessionRelay()
