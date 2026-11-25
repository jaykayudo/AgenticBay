from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from fastapi import WebSocket

from app.core.database import AsyncSessionLocal
from app.models.sessions import MessageDirection, MessageKind
from app.sessions import messages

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
    except Exception:
        logger.exception("Could not log a chat message for session %s", session_id)


class UserWSClient:
    """Wraps the user's frontend WebSocket; every message sent is kept in the transcript."""

    def __init__(self, websocket: WebSocket, session_id: str | None = None) -> None:
        self.websocket = websocket
        self.session_id = session_id

    async def send(self, payload: dict[str, Any]) -> None:
        """Send a JSON message to the user's browser."""
        if self.session_id:
            await log_chat(self.session_id, MessageDirection.UA_TO_USER, payload)
        await self.websocket.send_text(json.dumps(payload, default=str))

    async def close(self) -> None:
        """Close the user's socket, ignoring errors if it is already closed."""
        try:
            await self.websocket.close()
        except Exception:
            pass
