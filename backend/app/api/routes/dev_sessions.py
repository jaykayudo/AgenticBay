"""Dev routes for sessions (LOCAL and DEMO only, D-70), for demos and end-to-end tests.

- `POST /dev/sessions {agentId, command, arguments, initialPrompt?}`: a session already
  connected to the agent (without contacting it) with a job started, as if the user
  agent had sent SERVICE_AGENT.
- `POST /dev/sessions/{id}/agent {message}`: play the session's service agent: the
  message is handled exactly as if the agent had sent it on its socket (PAYMENT,
  PROGRESS, INPUT_REQUIRED, JOB_DONE, FAILED, CANCEL_ACK, …).

Both need the session's owner and return 404 anywhere real money moves (they are only
mounted with the simulated chains).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator.agent import orchestrator
from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.models.sessions import MessageDirection, MessageKind, SessionOrigin
from app.models.users import User
from app.sessions import messages
from app.sessions.errors import SessionError
from app.sessions.relay import session_relay
from app.sessions.service import SessionService

router = APIRouter(route_class=CommittingRoute, prefix="/dev/sessions", tags=["dev"])


class DevSessionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    agent_id: uuid.UUID = Field(alias="agentId")
    command: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)
    initial_prompt: str | None = Field(default=None, alias="initialPrompt", max_length=2000)


class DevSessionRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    session_id: str = Field(alias="sessionId")
    phase: str


class AgentMessageRequest(BaseModel):
    message: dict[str, Any]


@router.post("", response_model=DevSessionRead, status_code=201)
async def start_dev_session(
    payload: DevSessionRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> DevSessionRead:
    """A connected session with a job started (the agent's PAYMENT comes next)."""
    session = await SessionService(db).create(
        user, created_via=SessionOrigin.WEB, initial_prompt=None
    )
    if payload.initial_prompt:
        await messages.append(
            db,
            session.id,
            direction=MessageDirection.USER_TO_UA,
            kind=MessageKind.CHAT,
            type="USER_MESSAGE",
            payload={"type": "USER_MESSAGE", "data": {"message": payload.initial_prompt}},
            delivered=True,
        )
    await db.commit()
    try:
        # No handshake: the caller plays the agent (POST …/agent)
        await orchestrator.connect_without_handshake(session.id, payload.agent_id)
    except SessionError as exc:
        raise HTTPException(exc.http_status, exc.message) from exc
    await orchestrator.handle_user_message(
        session.id,
        {
            "type": "SERVICE_AGENT",
            "data": {"command": payload.command, "arguments": payload.arguments},
        },
    )
    session = await SessionService(db).load(session.id)
    return DevSessionRead(sessionId=str(session.id), phase=session.phase.value)


@router.post("/{session_id}/agent", status_code=204)
async def play_service_agent(
    session_id: uuid.UUID,
    payload: AgentMessageRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    """Handle `message` as if the session's service agent had sent it."""
    try:
        await SessionService(db).load_for_user(session_id, user.id)
    except SessionError as exc:
        raise HTTPException(exc.http_status, exc.message) from exc
    await db.rollback()
    await orchestrator.handle_service_message(session_id, json.dumps(payload.message))
    await session_relay.notify_feed(session_id)
