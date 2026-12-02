"""The orchestrator's session sockets (GAP-AUTH-01, GAP-AUTH-03, GAP-SYS-01).

- `/ws/user/{session_id}?token=` an external user agent (sessions created through
  the external API); `user-ws` token, `sub` must own the session.
- `/ws/service/{session_id}?token=` the service agent; a single-use `service-ws`
  token whose `sub` is the session's agent, which must be ACTIVE. No `key` in the
  URL any more. Onboarding probe sessions are accepted and closed at once.

Each socket joins the session relay, which first replays what the peer missed.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.agents.orchestrator.agent import orchestrator
from app.api.routing import CommittingRoute
from app.auth.ws_tokens import (
    WsTokenError,
    consume_service_ws_token,
    verify_user_ws_token,
)
from app.core.database import AsyncSessionLocal
from app.models.agents import Agent, AgentStatus
from app.models.sessions import Session, SessionOrigin, SessionPhase
from app.services.agent_probe import is_probe_session, record_probe_dial_back
from app.sessions.relay import session_relay

logger = logging.getLogger(__name__)
router = APIRouter(route_class=CommittingRoute)

CLOSE_UNAUTHORIZED = 4001
CLOSE_FORBIDDEN = 4003
CLOSE_GONE = 4004


async def _session(session_id: str) -> Session | None:
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        return None
    async with AsyncSessionLocal() as db:
        return await db.get(Session, sid)


@router.websocket("/ws/user/{session_id}")
async def user_websocket(websocket: WebSocket, session_id: str) -> None:
    """An external user agent speaking the protocol directly."""
    try:
        claims = verify_user_ws_token(websocket.query_params.get("token") or "", session_id)
    except WsTokenError:
        await websocket.close(code=CLOSE_UNAUTHORIZED)
        return
    session = await _session(session_id)
    if (
        session is None
        or str(session.user_id) != claims.subject
        or session.created_via != SessionOrigin.EXTERNAL_API
    ):
        await websocket.close(code=CLOSE_FORBIDDEN)
        return
    if session.phase == SessionPhase.CLOSED:
        await websocket.close(code=CLOSE_GONE)
        return

    await websocket.accept()

    async def send(payload: dict[str, Any]) -> None:
        await websocket.send_text(json.dumps(payload, default=str))

    await session_relay.attach(session.id, "user", send)
    try:
        while True:
            raw = await websocket.receive_text()
            await orchestrator.handle_user_message(session.id, raw)
    except WebSocketDisconnect:
        logger.info("user-ws disconnected  session=%s", session_id)
    finally:
        await session_relay.detach(session.id, "user", send)


@router.websocket("/ws/service/{session_id}")
async def service_websocket(websocket: WebSocket, session_id: str) -> None:
    """The session's service agent (or an onboarding probe dialing back)."""
    try:
        claims = await consume_service_ws_token(
            websocket.query_params.get("token") or "", session_id
        )
    except WsTokenError:
        await websocket.close(code=CLOSE_UNAUTHORIZED)
        return

    if is_probe_session(session_id):
        if claims.agent_id is not None or not await record_probe_dial_back(session_id):
            await websocket.close(code=CLOSE_FORBIDDEN)
            return
        await websocket.accept()
        await websocket.close(code=1000)
        return

    session = await _session(session_id)
    if session is None or claims.agent_id is None or str(session.agent_id) != claims.agent_id:
        await websocket.close(code=CLOSE_FORBIDDEN)
        return
    if session.phase == SessionPhase.CLOSED:
        await websocket.close(code=CLOSE_GONE)
        return
    async with AsyncSessionLocal() as db:
        agent = await db.get(Agent, session.agent_id)
    if agent is None or agent.status != AgentStatus.ACTIVE:
        await websocket.close(code=CLOSE_FORBIDDEN)
        return

    await websocket.accept()

    async def send(payload: dict[str, Any]) -> None:
        await websocket.send_text(json.dumps(payload, default=str))

    await session_relay.attach(session.id, "service", send)
    try:
        while True:
            raw = await websocket.receive_text()
            await orchestrator.handle_service_message(session.id, raw)
    except WebSocketDisconnect:
        logger.info("service-ws disconnected  session=%s", session_id)
    finally:
        await session_relay.detach(session.id, "service", send)
