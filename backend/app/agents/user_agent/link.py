"""The platform user agent's link to the orchestrator, in process.

The web app's user agent doesn't dial its own server: it calls the orchestrator
directly, and joins the session relay as the session's "user" peer, so the
orchestrator's replies reach it from any instance and anything it missed while
the user was away is replayed, in order, when the chat reconnects (GAP-UA-07).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from app.agents.orchestrator.agent import orchestrator
from app.sessions.relay import session_relay

logger = logging.getLogger(__name__)

Receiver = Callable[[dict[str, Any]], Awaitable[None]]


class OrchestratorLink:
    """Send protocol messages to the orchestrator; receive its replies through the relay."""

    def __init__(self, session_id: str, receive: Receiver) -> None:
        self._session_id = session_id
        self._receive = receive
        self._attached = False

    @property
    def session_id(self) -> uuid.UUID:
        """The session this link belongs to."""
        return uuid.UUID(self._session_id)

    async def start(self) -> None:
        """Join the relay; replays undelivered messages before returning."""
        await session_relay.attach(self.session_id, "user", self._receive)
        self._attached = True

    async def send(self, payload: dict[str, Any]) -> None:
        """Hand a protocol message to the orchestrator (replies arrive through the relay)."""
        await orchestrator.handle_user_message(self.session_id, payload)

    async def close(self) -> None:
        """Leave the relay (later replies wait in the log for the next connection)."""
        if self._attached:
            await session_relay.detach(self.session_id, "user", self._receive)
            self._attached = False
