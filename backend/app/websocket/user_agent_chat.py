"""The web app's chat socket with the platform user agent (GAP-UA-04, GAP-UA-07).

The session row exists first (`POST /api/sessions`); the browser connects with
the chat token. The agent's conversation and the session's messages are stored,
so a reconnect on any instance resumes the agent: it joins the session relay and
handles every orchestrator message it missed, in order. A session created by new-
session routing starts with its `initial_prompt`.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from fastapi.websockets import WebSocketState

from app.agents.user_agent.agent import MarketplaceUserAgent
from app.agents.user_agent.types import AgentState
from app.agents.user_agent.ws_clients.user_client import UserWSClient, log_chat
from app.api.routing import CommittingRoute
from app.auth.session_token import ChatSessionTokenError, decode_chat_session_token
from app.core.database import AsyncSessionLocal
from app.models.sessions import MessageDirection, Session, SessionOrigin, SessionPhase
from app.sessions.feed_live import FeedFollower

logger = logging.getLogger(__name__)
router = APIRouter(route_class=CommittingRoute)

# This instance's agents, by session id.
_active_agents: dict[str, MarketplaceUserAgent] = {}


@router.websocket("/ws/user-agent/{session_id}")
async def user_agent_chat(websocket: WebSocket, session_id: str) -> None:
    """
    Frontend chat WebSocket for the marketplace user agent.

    Authentication: ?token=<chat_session_token>  (from POST /api/sessions)

    Protocol:
      Inbound:  USER_MESSAGE | MODAL_RESPONSE | CANCEL_SESSION
      Outbound: FEED_EVENT {event} (the session feed, FE-05) | AGENT_THINKING {state}

    `?afterSeq=` is the last feed seq the page already has; events after it are sent
    on connect, then live.
    """
    user_id = _authenticate(websocket.query_params.get("token"), session_id)
    if user_id is None:
        await websocket.close(code=4001)
        return
    session = await _open_web_session(session_id, user_id)
    if session is None:
        await websocket.close(code=4004)
        return

    await websocket.accept()
    user_ws = UserWSClient(websocket, session_id)
    follower = FeedFollower(
        session.id, user_ws.send_transient, after_seq=_after_seq(websocket, session)
    )
    await follower.start()
    agent = MarketplaceUserAgent(session_id=session_id, user_id=user_id)
    _active_agents[session_id] = agent

    try:
        fresh = not await agent.memory.get_messages_for_llm()
        initial = session.initial_prompt if fresh else None
        if initial:
            # Logged like a typed message, so the chat shows it as the user's first message
            await log_chat(
                session_id,
                MessageDirection.USER_TO_UA,
                {"type": "USER_MESSAGE", "data": {"message": initial}},
            )
        await agent.start(user_ws, initial)
        while agent.state != AgentState.CLOSED:
            raw: dict[str, Any] = await websocket.receive_json()
            msg_type: str = raw.get("type", "")
            data: dict[str, Any] = raw.get("data", {})
            await log_chat(session_id, MessageDirection.USER_TO_UA, raw)

            if msg_type == "USER_MESSAGE":
                await agent.handle_user_message(str(data.get("message", "")))
            elif msg_type == "MODAL_RESPONSE":
                await agent.handle_user_response(data)
            elif msg_type == "CANCEL_SESSION":
                await agent.handle_user_message(
                    "[USER] Please close this session (cancel any job that isn't delivered)."
                )
            else:
                logger.warning("[%s] Unknown frontend message type: %s", session_id, msg_type)

    except WebSocketDisconnect:
        logger.info("[%s] User WS disconnected", session_id)
    except Exception:
        logger.exception("[%s] User WS error", session_id)
        if websocket.client_state != WebSocketState.DISCONNECTED:
            await websocket.close(code=1011)
    finally:
        follower.stop()
        if _active_agents.get(session_id) is agent:
            _active_agents.pop(session_id, None)
        if agent.state != AgentState.CLOSED:
            await agent.detach()  # keep the conversation for the next connection


def _after_seq(websocket: WebSocket, session: Session) -> int:
    """The page's last seq, or the session's (only new events then)."""
    raw = websocket.query_params.get("afterSeq")
    try:
        return max(0, int(raw)) if raw is not None else session.last_message_seq
    except ValueError:
        return session.last_message_seq


def _authenticate(token: str | None, session_id: str) -> str | None:
    """The user id of a valid chat token issued for this session, else None."""
    if not token:
        return None
    try:
        payload = decode_chat_session_token(token)
    except ChatSessionTokenError:
        return None
    if payload.session_id != session_id:
        return None
    return payload.sub


async def _open_web_session(session_id: str, user_id: str) -> Session | None:
    """The user's open web session, or None."""
    try:
        async with AsyncSessionLocal() as db:
            session = await db.get(Session, uuid.UUID(session_id))
    except ValueError:
        return None
    if (
        session is None
        or str(session.user_id) != user_id
        or session.created_via != SessionOrigin.WEB
        or session.phase == SessionPhase.CLOSED
    ):
        return None
    return session
