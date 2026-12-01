"""Service agents reconnecting to a session (GAP-ORC-15).

A service agent whose socket dropped asks for a fresh single-use token here,
within `sessions.service_reconnect_minutes` of the drop. The request is signed
with its orchestrator key (X-Agentic-Timestamp / X-Agentic-Signature over the raw
body, see `app.agents.signing`). Messages sent while it was away are replayed
when it reconnects. If it doesn't come back, the delivery deadline ends the job.
"""

from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator.agent import reconnect_url, service_ws_url
from app.agents.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, verify
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.auth.ws_tokens import create_service_ws_token
from app.core.platform_settings import SESSIONS_SERVICE_RECONNECT_MINUTES, platform_settings
from app.models.agents import Agent, AgentStatus
from app.models.sessions import Session, SessionPhase
from app.sessions.relay import session_relay

router = APIRouter(route_class=CommittingRoute, prefix="/agent-sessions", tags=["agent sessions"])


class ReconnectRequest(BaseModel):
    agent_id: uuid.UUID


class ReconnectResponse(BaseModel):
    token: str
    ws_url: str
    reconnect_url: str


def _refuse(code: int, message: str) -> HTTPException:
    return HTTPException(status_code=code, detail=message)


@router.post("/{session_id}/token", response_model=ReconnectResponse)
async def reconnect_token(
    session_id: uuid.UUID, request: Request, db: AsyncSession = Depends(get_session)
) -> ReconnectResponse:
    """A fresh service-ws token for the session's agent (signed request)."""
    body = await request.body()
    try:
        payload = ReconnectRequest.model_validate_json(body)
    except ValidationError as exc:
        raise _refuse(status.HTTP_422_UNPROCESSABLE_CONTENT, "Body must be {agent_id}.") from exc
    agent = await db.get(Agent, payload.agent_id)
    if agent is None or not verify(
        agent.orchestrator_api_key,
        body,
        request.headers.get(TIMESTAMP_HEADER),
        request.headers.get(SIGNATURE_HEADER),
    ):
        raise _refuse(status.HTTP_401_UNAUTHORIZED, "Invalid signature.")
    session = await db.get(Session, session_id)
    if session is None or session.agent_id != agent.id:
        raise _refuse(status.HTTP_404_NOT_FOUND, "Session not found for this agent.")
    if session.phase == SessionPhase.CLOSED:
        raise _refuse(status.HTTP_410_GONE, "The session is closed.")
    if agent.status != AgentStatus.ACTIVE:
        raise _refuse(status.HTTP_403_FORBIDDEN, "The agent isn't active.")
    left_at = await session_relay.service_left_at(session_id)
    minutes = await platform_settings.get(db, SESSIONS_SERVICE_RECONNECT_MINUTES)
    if left_at is not None and time.time() - left_at > minutes * 60:
        raise _refuse(status.HTTP_409_CONFLICT, "The reconnect window has passed.")
    token = await create_service_ws_token(agent_id=agent.id, session_id=session_id)
    return ReconnectResponse(
        token=token,
        ws_url=service_ws_url(session_id, token),
        reconnect_url=reconnect_url(session_id),
    )
