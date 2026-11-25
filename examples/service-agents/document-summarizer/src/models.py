from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class ServiceConnectRequest(BaseModel):
    """POST /connect body (signed; see agentic_protocol.verify_connect)."""

    session_id: str
    token: str
    orchestrator_ws_url: str
    ws_url: str = ""
    reconnect_url: str = ""
    agent_id: str = ""
    probe: bool = False


class SummarizeArguments(BaseModel):
    document: str


class CommandMessage(BaseModel):
    command: str
    arguments: dict[str, Any] = {}
