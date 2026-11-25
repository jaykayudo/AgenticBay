"""
Error recovery and session cancellation tests.
"""

import pytest

from app.agents.user_agent.agent import MAX_TOOL_ROUNDS
from app.agents.user_agent.types import AgentState
from tests.test_user_agent.conftest import (
    _llm_response,
    _text_block,
    _tool_use_block,
    build_agent,
    tool_results,
    user_texts,
)


@pytest.mark.asyncio
async def test_orchestrator_error_triggers_llm_turn() -> None:
    """An ERROR message from orchestrator injects context and triggers LLM."""
    responses = [
        _llm_response(
            [
                _tool_use_block(
                    "user_feedback",
                    {"message": "An error occurred, retrying...", "type": "warning"},
                    "tu_1",
                ),
                _tool_use_block(
                    "send_orchestrator_message",
                    {"message_type": "SEARCH_AGENT", "data": {"message": "retry"}},
                    "tu_2",
                ),
            ]
        ),
    ]
    agent, fake_user_ws, fake_orch_ws = build_agent(responses)

    await agent.handle_orchestrator_message(
        {
            "type": "ERROR",
            "data": {"error_type": "search_error", "message": "Search service unavailable"},
        }
    )

    # LLM was called and reacted
    memory_msgs = await agent.memory.get_messages_for_llm()
    context_texts = user_texts(memory_msgs)
    assert any("search_error" in t for t in context_texts)

    # User was informed
    warnings = [
        m for m in fake_user_ws.of_type("AGENT_MESSAGE") if m["data"]["message_type"] == "warning"
    ]
    assert len(warnings) >= 1


@pytest.mark.asyncio
async def test_error_recovery_close_session_on_unrecoverable() -> None:
    """LLM can choose to close the session on an unrecoverable error."""
    responses = [
        _llm_response(
            [
                _tool_use_block(
                    "user_feedback",
                    {"message": "Unrecoverable error, closing.", "type": "warning"},
                    "tu_1",
                ),
                _tool_use_block(
                    "close_session",
                    {"final_result": "Error: service unavailable.", "success": False},
                    "tu_2",
                ),
            ]
        ),
    ]
    agent, fake_user_ws, fake_orch_ws = build_agent(responses)

    await agent.handle_orchestrator_message(
        {
            "type": "ERROR",
            "data": {"error_type": "connect_error", "message": "Service agent unreachable"},
        }
    )

    complete = fake_user_ws.of_type("SESSION_COMPLETE")
    assert len(complete) == 1
    assert complete[0]["data"]["success"] is False
    assert agent.state == AgentState.CLOSED


@pytest.mark.asyncio
async def test_cancel_session_closes_agent() -> None:
    """Calling agent.close() directly marks state CLOSED and clears memory."""
    responses = []
    agent, _, _ = build_agent(responses)

    await agent.close("Cancelled")

    assert agent.state == AgentState.CLOSED
    # Memory cleared
    msgs = await agent.memory.get_messages_for_llm()
    assert msgs == []


@pytest.mark.asyncio
async def test_unknown_tool_call_returns_error_result() -> None:
    """
    If LLM hallucinates a non-existent tool, the agent returns an error
    tool_result and continues without crashing.
    """

    # Turn 1: calls a non-existent tool; turn 2: fallback text
    responses = [
        _llm_response(
            [
                _tool_use_block("nonexistent_tool", {"arg": "val"}, "tu_1"),
            ]
        ),
        _llm_response([_text_block("Okay, all done.")], stop_reason="end_turn"),
    ]

    agent, fake_user_ws, _ = build_agent(responses)
    await agent.run_llm_turn()

    # The error was captured in memory but the session kept running
    memory = await agent.memory.get_messages_for_llm()
    results = tool_results(memory)
    assert len(results) >= 1
    # The error string is embedded in the result, flagged as an error
    assert "Unknown tool" in results[0].content
    assert results[0].is_error is True

    # User received the fallback text message
    msgs = fake_user_ws.of_type("AGENT_MESSAGE")
    assert any("done" in m["data"]["message"].lower() for m in msgs)


@pytest.mark.asyncio
async def test_user_prompt_tool_shows_modal() -> None:
    """user_prompt tool sends USER_PROMPT_MODAL to frontend."""
    responses = [
        _llm_response(
            [
                _tool_use_block(
                    "user_prompt",
                    {
                        "question": "Which format do you prefer?",
                        "input_type": "choice",
                        "options": ["PDF", "HTML", "Text"],
                    },
                    "tu_1",
                ),
            ]
        ),
    ]
    agent, fake_user_ws, _ = build_agent(responses)
    await agent.run_llm_turn()

    modals = fake_user_ws.of_type("USER_PROMPT_MODAL")
    assert len(modals) == 1
    assert modals[0]["data"]["question"] == "Which format do you prefer?"
    assert modals[0]["data"]["options"] == ["PDF", "HTML", "Text"]
    assert modals[0]["data"]["requires_response"] is True
    assert agent.state == AgentState.AWAITING_USER


@pytest.mark.asyncio
async def test_memory_persists_across_multiple_turns() -> None:
    """Messages accumulate in memory across multiple LLM turns."""

    responses = [
        _llm_response([_text_block("Response from turn 1.")], stop_reason="end_turn"),
        _llm_response([_text_block("Response from turn 2.")], stop_reason="end_turn"),
    ]
    agent, _, _ = build_agent(responses)
    await agent.run_llm_turn()
    await agent.run_llm_turn()

    msgs = await agent.memory.get_messages_for_llm()
    # Both assistant turns should be stored
    assistant_turns = [m for m in msgs if m.role == "assistant"]
    assert len(assistant_turns) == 2


async def test_cut_off_tool_calls_are_not_run_and_get_error_results() -> None:
    """A tool call in a reply cut off by max_tokens is answered with an error, not run."""
    responses = [
        _llm_response(
            [_tool_use_block("close_session", {"final_result": "partial"}, "tu_1")],
            stop_reason="max_tokens",
        ),
        _llm_response([_text_block("Retrying properly.")], stop_reason="end_turn"),
    ]
    agent, fake_user_ws, _ = build_agent(responses)

    await agent.run_llm_turn()

    assert agent.state != AgentState.CLOSED
    (result,) = tool_results(await agent.memory.get_messages_for_llm())
    assert result.tool_call_id == "tu_1"
    assert result.is_error is True
    assert "cut off" in result.content
    assert fake_user_ws.of_type("AGENT_MESSAGE")[-1]["data"]["message"] == "Retrying properly."


async def test_turn_stops_after_the_tool_round_limit() -> None:
    """A model that keeps calling non-blocking tools is stopped with a warning."""
    looping = [
        _llm_response([_tool_use_block("user_feedback", {"message": "still going"}, f"tu_{i}")])
        for i in range(MAX_TOOL_ROUNDS + 5)
    ]
    agent, fake_user_ws, _ = build_agent(looping)

    await agent.run_llm_turn()

    assert len(tool_results(await agent.memory.get_messages_for_llm())) == MAX_TOOL_ROUNDS
    last = fake_user_ws.of_type("AGENT_MESSAGE")[-1]["data"]
    assert last["message_type"] == "warning"
