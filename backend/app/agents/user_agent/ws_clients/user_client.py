from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from fastapi import WebSocket

from app.core.database import AsyncSessionLocal
from app.models.sessions import MessageDirection, MessageKind
from app.sessions import messages
from app.sessions.relay import session_relay

logger = logging.getLogger(__name__)


async def log_chat(session_id: str, direction: MessageDirection, payload: dict[str, Any]) -> None:
    """Add a chat message to the session transcript (C-9). Never raises."""
    try:
        async with AsyncSessionLocal() as db:
            await messages.append(
                db,
                uuid.UUID(session_id),
                direction=direction,
                kind=MessageKind.CHAT,
                type=str(payload.get("type") or "CHAT"),
                payload=payload,
                delivered=True,
            )
            await db.commit()
        await session_relay.notify_feed(session_id)
    except Exception:
        logger.exception("Could not log a chat message for session %s", session_id)


class UserWSClient:
    """The user agent's side of the browser socket.

    What the agent says (`send`) is stored in the transcript; the browser sees it as
    a feed event (FE-05), never as the raw message. Only transient frames
    (`AGENT_THINKING`) go straight to the socket."""

    def __init__(self, websocket: WebSocket, session_id: str | None = None) -> None:
        self.websocket = websocket
        self.session_id = session_id

    async def send(self, payload: dict[str, Any]) -> None:
        """Store a message for the user; the feed pushes it to the browser."""
        if self.session_id:
            await log_chat(self.session_id, MessageDirection.UA_TO_USER, payload)
        else:  # no transcript (tests): send it as it is
            await self.send_transient(payload)

    async def send_transient(self, payload: dict[str, Any]) -> None:
        """Send a frame that isn't stored (typing indicator, feed events). Never raises."""
        try:
            await self.websocket.send_text(json.dumps(payload, default=str))
        except Exception:
            logger.debug("Browser socket gone for session %s", self.session_id)

    async def close(self) -> None:
        """Close the user's socket, ignoring errors if it is already closed."""
        try:
            await self.websocket.close()
        except Exception:
            pass
