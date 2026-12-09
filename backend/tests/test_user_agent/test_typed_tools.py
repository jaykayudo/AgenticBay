"""Typed user-agent tools (entry 12): schema-checked actions and confirmed reviews."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import Any

import pytest

from app.agents.user_agent.message_handlers.input_handler import prefill_notice
from app.agents.user_agent.tools import session_tools
from app.llm import UserMsg
from tests.test_user_agent.conftest import (
    _llm_response,
    _text_block,
    _tool_use_block,
    build_agent,
)

ACTIONS = [
    {
        "name": "summarize",
        "description": "Summarize a document",
        "input_schema": {
            "type": "object",
            "properties": {"document": {"type": "string"}},
            "required": ["document"],
        },
    }
]


async def connected_agent(responses: list[Any]) -> Any:
    agent, user_ws, link = build_agent(responses)
    await agent.handle_orchestrator_message(
        {"type": "CONNECT", "data": {"agent_id": "a1", "capabilities": "doc", "actions": ACTIONS}}
    )
    return agent, user_ws, link


async def test_tool_definitions_do_not_change_when_an_agent_connects() -> None:
    """Changing `tools` mid-conversation invalidates earlier thinking blocks (a 400 on
    models with preserved thinking), so the actions travel in the CONNECT context."""
    agent, _, _ = build_agent([])
    before = [t.spec() for t in agent.tools.values()]

    await agent.handle_orchestrator_message(
        {"type": "CONNECT", "data": {"agent_id": "a1", "capabilities": "doc", "actions": ACTIONS}}
    )

    assert [t.spec() for t in agent.tools.values()] == before
    context = [
        m.text
        for m in await agent.memory.get_messages_for_llm()
        if isinstance(m, UserMsg) and m.text.startswith("[SYSTEM CONTEXT]")
    ][-1]
    assert "summarize: Summarize a document" in context
    assert '"required": ["document"]' in context


async def test_arguments_that_break_the_schema_are_refused_locally() -> None:
    agent, _, link = await connected_agent([])
    tool = agent.tools["run_agent_action"]

    bad = await tool.execute({"action": "summarize", "arguments": {}})
    unknown = await tool.execute({"action": "translate", "arguments": {}})
    good = await tool.execute({"action": "summarize", "arguments": {"document": "hi"}})

    assert "document" in bad["error"] and "Unknown action" in unknown["error"]
    assert good["status"] == "sent"
    assert link.sent == [
        {"type": "SERVICE_AGENT", "data": {"command": "summarize", "arguments": {"document": "hi"}}}
    ]


async def test_job_done_leads_to_accept() -> None:
    agent, _, link = await connected_agent(
        [_llm_response([_tool_use_block("accept_job", {"job_id": "j1"})])]
    )

    await agent.handle_orchestrator_message(
        {
            "type": "JOB_DONE",
            "data": {"job_id": "j1", "message": "ok", "details": {}, "accept_deadline": "soon"},
        }
    )

    assert link.sent[-1] == {"type": "ACCEPT", "data": {"job_id": "j1"}}


@pytest.fixture
def reviews(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    submitted: list[dict[str, Any]] = []

    class FakeDb:
        async def commit(self) -> None:
            pass

    @asynccontextmanager
    async def fake_session():  # type: ignore[no-untyped-def]
        yield FakeDb()

    async def fake_submit(db: Any, job_id: uuid.UUID, user_id: uuid.UUID, **kw: Any) -> Any:
        submitted.append({"job_id": str(job_id), **kw})

        class Review:
            id = uuid.uuid4()

        return Review()

    monkeypatch.setattr(session_tools, "AsyncSessionLocal", fake_session)
    monkeypatch.setattr(session_tools, "submit_review", fake_submit)
    return submitted


async def test_reviews_need_the_users_confirmation(reviews: list[dict[str, Any]]) -> None:
    job_id = str(uuid.uuid4())
    agent, user_ws, _ = build_agent([_llm_response([_text_block("ok")], stop_reason="end_turn")])
    tool = agent.tools["submit_review"]

    refused = await tool.execute({"job_id": job_id, "rating": 5})
    assert "hasn't confirmed" in refused["error"] and reviews == []

    await agent.tools["suggest_review"].execute({"job_id": job_id, "suggested_rating": 5})
    assert user_ws.of_type("REVIEW_PROMPT_MODAL")[0]["data"]["suggested_rating"] == 5
    await agent.handle_user_response(
        {"type": "REVIEW", "job_id": job_id, "rating": 4, "comment": "fine", "confirmed": True}
    )

    changed = await tool.execute({"job_id": job_id, "rating": 5, "comment": "fine"})
    assert "error" in changed, "only the exact confirmed review"
    done = await tool.execute({"job_id": job_id, "rating": 4, "comment": "fine"})
    assert done["status"] == "submitted"
    assert reviews[0]["rating"] == 4 and reviews[0]["author_kind"].value == "USER_AGENT_ON_BEHALF"
    again = await tool.execute({"job_id": job_id, "rating": 4, "comment": "fine"})
    assert "error" in again, "a confirmation is used once"


def test_a_prefilled_form_tells_the_user_what_is_left() -> None:
    notice = prefill_notice(
        {
            "secret_fields": ["share_password"],
            "missing": [],
            "errors": {"words": "40 is less than the minimum of 50"},
        }
    )

    assert "words: 40 is less than the minimum of 50" in notice
    assert "only you can enter share_password" in notice
    assert prefill_notice({}) == "I've filled in the agent's form; please check it and send it."
