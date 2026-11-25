from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel


class AgentState(StrEnum):
    """Where the user agent is in a job: idle, searching, connecting, active and so on."""

    IDLE = "IDLE"
    SEARCHING = "SEARCHING"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    ACTIVE = "ACTIVE"
    AWAITING_PAYMENT = "AWAITING_PAYMENT"
    AWAITING_USER = "AWAITING_USER"
    CLOSING = "CLOSING"
    CLOSED = "CLOSED"


class FrontendMessage(BaseModel):
    """Inbound message from user frontend over the chat WebSocket."""

    type: str
    data: dict[str, Any] = {}
