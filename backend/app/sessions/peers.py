"""The two peers of a session the orchestrator sends to."""

from __future__ import annotations

from typing import Literal

from app.models.sessions import MessageDirection

Peer = Literal["user", "service"]
USER: Peer = "user"
SERVICE: Peer = "service"

DIRECTION_TO: dict[Peer, MessageDirection] = {
    USER: MessageDirection.ORC_TO_UA,
    SERVICE: MessageDirection.ORC_TO_SA,
}
