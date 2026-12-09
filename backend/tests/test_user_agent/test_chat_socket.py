"""The chat socket logs a session's initial prompt as the user's first message, so the
chat shows it (it used to go to the agent without appearing in the feed)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agents.user_agent.types import AgentState
from app.main import app
from app.models.sessions import MessageDirection
from app.websocket import user_agent_chat


class FakeMemory:
    def __init__(self, messages: list[Any]) -> None:
        self.messages = messages

    async def get_messages_for_llm(self) -> list[Any]:
        return self.messages


class FakeAgent:
    started: list[str | None] = []
    history: list[Any] = []

    def __init__(self, session_id: str, user_id: str) -> None:
        self.state = AgentState.IDLE
        self.memory = FakeMemory(FakeAgent.history)

    async def start(self, user_ws: Any, initial_user_message: str | None = None) -> None:
        FakeAgent.started.append(initial_user_message)
        self.state = AgentState.CLOSED  # end the receive loop at once

    async def detach(self) -> None:
        return None


class FakeFollower:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def start(self) -> None:
        return None

    def stop(self) -> None:
        return None


@pytest.fixture
def logged(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, MessageDirection, dict[str, Any]]]:
    seen: list[tuple[str, MessageDirection, dict[str, Any]]] = []

    async def log_chat(session_id: str, direction: MessageDirection, payload: dict) -> None:
        seen.append((session_id, direction, payload))

    async def open_session(session_id: str, user_id: str) -> Any:
        return SimpleNamespace(
            id=uuid.UUID(session_id), initial_prompt="Summarise my notes", last_message_seq=0
        )

    FakeAgent.started = []
    monkeypatch.setattr(user_agent_chat, "log_chat", log_chat)
    monkeypatch.setattr(user_agent_chat, "_authenticate", lambda token, sid: "user-1")
    monkeypatch.setattr(user_agent_chat, "_open_web_session", open_session)
    monkeypatch.setattr(user_agent_chat, "FeedFollower", FakeFollower)
    monkeypatch.setattr(user_agent_chat, "MarketplaceUserAgent", FakeAgent)
    return seen


@pytest.mark.parametrize(("history", "shown"), [([], True), (["earlier turn"], False)])
def test_the_initial_prompt_is_logged_as_the_first_user_message(
    logged: list[tuple[str, MessageDirection, dict[str, Any]]], history: list[Any], shown: bool
) -> None:
    FakeAgent.history = history
    session_id = str(uuid.uuid4())

    with TestClient(app).websocket_connect(f"/ws/user-agent/{session_id}?token=t"):
        pass

    if shown:
        assert logged == [
            (
                session_id,
                MessageDirection.USER_TO_UA,
                {"type": "USER_MESSAGE", "data": {"message": "Summarise my notes"}},
            )
        ]
        assert FakeAgent.started == ["Summarise my notes"]
    else:  # a resumed conversation doesn't replay it
        assert logged == []
        assert FakeAgent.started == [None]
