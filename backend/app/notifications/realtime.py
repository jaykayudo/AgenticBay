"""Notification sockets across web instances (GAP-SYS-01, notifications part).

Each instance keeps only its own sockets and one Redis pattern subscription to
`notify:*`; a message published anywhere reaches the user's sockets on every
instance. The subscription starts with the first socket (not at app startup)
and stops on shutdown.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from typing import Any

from fastapi import WebSocket

from app.core.redis import get_redis
from app.notifications import presence
from app.notifications.inapp import CHANNEL_PREFIX

logger = logging.getLogger(__name__)


class NotificationHub:
    """This instance's notification sockets and its Redis listener."""

    def __init__(self) -> None:
        self._sockets: dict[str, set[WebSocket]] = {}
        self._listener: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()

    async def connect(self, user_id: uuid.UUID, websocket: WebSocket) -> None:
        """Accept the socket, register it, mark the user online, ensure the listener runs."""
        await websocket.accept()
        self._sockets.setdefault(str(user_id), set()).add(websocket)
        await presence.touch(user_id)
        await self.ensure_listening()

    def disconnect(self, user_id: uuid.UUID, websocket: WebSocket) -> None:
        """Forget the socket (presence expires on its own)."""
        sockets = self._sockets.get(str(user_id))
        if sockets is None:
            return
        sockets.discard(websocket)
        if not sockets:
            self._sockets.pop(str(user_id), None)

    async def heartbeat(self, user_id: uuid.UUID) -> None:
        """A client message arrived: keep the user marked online."""
        await presence.touch(user_id)

    async def ensure_listening(self) -> None:
        """Start the Redis listener if it isn't running, and wait until it is subscribed."""
        if self._listener is None or self._listener.done():
            self._ready = asyncio.Event()
            self._listener = asyncio.create_task(self._listen(), name="notification-hub")
        await asyncio.wait_for(self._ready.wait(), timeout=5)

    async def deliver_local(self, user_id: str, payload: dict[str, Any]) -> int:
        """Send to this instance's sockets for the user; returns how many received it."""
        delivered = 0
        for socket in list(self._sockets.get(user_id, set())):
            try:
                await socket.send_json(payload)
                delivered += 1
            except Exception:
                self.disconnect(uuid.UUID(user_id), socket)
        return delivered

    async def _listen(self) -> None:
        pubsub = (await get_redis()).pubsub()
        await pubsub.psubscribe(f"{CHANNEL_PREFIX}:*")
        self._ready.set()
        try:
            async for message in pubsub.listen():
                if message.get("type") != "pmessage":
                    continue
                user_id = str(message["channel"]).split(":", 1)[1]
                try:
                    await self.deliver_local(user_id, json.loads(message["data"]))
                except Exception:
                    logger.exception("Could not deliver notification to user %s", user_id)
        finally:
            with contextlib.suppress(Exception):
                await pubsub.aclose()  # type: ignore[no-untyped-call]

    async def close(self) -> None:
        """Stop the listener (app shutdown)."""
        if self._listener is not None:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._listener
            self._listener = None


notification_hub = NotificationHub()
