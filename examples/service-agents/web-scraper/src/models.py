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


class ScrapeArguments(BaseModel):
    url: str
    include_links: bool = False
    max_chars: int | None = None


class StructuredDataArguments(BaseModel):
    url: str
    include_links: bool = True
    include_tables: bool = True
    include_json_ld: bool = True


class CommandMessage(BaseModel):
    command: str
    arguments: dict[str, Any] = {}
