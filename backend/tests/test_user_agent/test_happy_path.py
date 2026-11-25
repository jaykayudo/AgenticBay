"""
Full happy-path session:
  user message → search → connect → invoke → payment required → paid → accept → close
"""

import pytest

from app.agents.user_agent.types import AgentState
from tests.test_user_agent.conftest import (
    _llm_response,
    _orch,
    _text_block,
    _tool_use_block,
    build_agent,
)

PAYMENT_REQUIRED = {
    "type": "PAYMENT_REQUIRED",
    "data": {
        "invoice_id": "inv-1",
        "job_id": "job-1",
        "chain": "ARC",
        "token": "USDC",
        "total": "0.5",
        "items": [{"kind": "SERVICE_FEE", "amount": "0.5"}],
        "network_fee": "0",
        "deposit_target": {"address": "0xABC", "to_ref": None},
        "payment_uri": "ethereum:0xusdc/transfer?address=0xABC",
        "expires_at": "2026-11-25T12:00:00+00:00",
        "description": "Summarization",
    },
}


@pytest.mark.asyncio
async def test_happy_path_full_session() -> None:
    """
    LLM turn sequence:
    1. search for agents
    2. show user feedback + connect to chosen agent
    3. invoke SERVICE_AGENT
    4. tell the user to pay (PAYMENT_REQUIRED); 5. note the payment arrived
    (PAYMENT_CONFIRMED); 6. accept the delivery; 7. close session with result
    """
    responses = [
        # Turn 1: search
        _llm_response(
            [
                _tool_use_block(
                    "user_feedback",
                    {"message": "Searching for agents...", "type": "progress"},
                    "tu_1",
                ),
                _orch(
                    {"message_type": "SEARCH_AGENT", "data": {"message": "summarize document"}},
                    "tu_2",
                ),
            ]
        ),
        # Turn 2: after SEARCH_AGENT context — choose and connect
        _llm_response(
            [
                _tool_use_block(
                    "user_feedback",
                    {"message": "Connecting to Doc Summarizer", "type": "progress"},
                    "tu_3",
                ),
                _orch(
                    {"message_type": "CONNECT_AGENT", "data": {"agent_id": "agent-1"}},
                    "tu_4",
                ),
            ]
        ),
        # Turn 3: after CONNECT context — invoke service
        _llm_response(
            [
                _orch(
                    {
                        "message_type": "SERVICE_AGENT",
                        "data": {"command": "summarize", "arguments": {"document": "hello world"}},
                    },
                    "tu_5",
                ),
            ]
        ),
        # Turn 4: after PAYMENT_REQUIRED — tell the user how to pay (nothing to send)
        _llm_response(["Please send 0.5 USDC on ARC to 0xABC."], stop_reason="end_turn"),
        # Turn 5: after PAYMENT_CONFIRMED — the agent is working
        _llm_response(["Payment received; the agent is working."], stop_reason="end_turn"),
        # Turn 5: after JOB_DONE — the user's result is good, accept it
        _llm_response([_orch({"message_type": "ACCEPT", "data": {"job_id": "job-1"}}, "tu_7a")]),
        # Turn 6: after the JOB_UPDATE (ACCEPTED) — close the session
        _llm_response(
            [
                _tool_use_block(
                    "close_session",
                    {"final_result": "Here is your summary: ...", "success": True},
                    "tu_7",
                ),
            ]
        ),
    ]

    agent, fake_user_ws, fake_orch_ws = build_agent(responses)

    # Simulate receiving the user's initial message
    await agent.memory.add_user_message("Please summarize this document: hello world")
    await agent.run_llm_turn()

    # Simulate receiving orchestrator SEARCH_AGENT response
    await agent.handle_orchestrator_message(
        {
            "type": "SEARCH_AGENT",
            "data": {
                "agents": [
                    {
                        "id": "agent-1",
                        "name": "Doc Summarizer",
                        "description": "Summarizes docs",
                        "rating": 4.8,
                        "pricing": {"summarize": 0.5},
                    }
                ]
            },
        }
    )

    # Simulate receiving orchestrator CONNECT response
    await agent.handle_orchestrator_message(
        {
            "type": "CONNECT",
            "data": {
                "agent_id": "agent-1",
                "capabilities": "I summarize documents. Command: summarize.",
            },
        }
    )

    # The agent asked for payment; the user pays from their wallet; the matcher confirms
    await agent.handle_orchestrator_message(PAYMENT_REQUIRED)
    await agent.handle_orchestrator_message(
        {"type": "PAYMENT_CONFIRMED", "data": {"invoice_id": "inv-1", "job_id": "job-1"}}
    )

    # Simulate JOB_DONE (delivery), then the acceptance update
    await agent.handle_orchestrator_message(
        {
            "type": "JOB_DONE",
            "data": {
                "job_id": "job-1",
                "message": "Done",
                "details": {"summary": "Summary text here"},
                "accept_deadline": "2026-11-26T10:00:00+00:00",
            },
        }
    )
    await agent.handle_orchestrator_message(
        {"type": "JOB_UPDATE", "data": {"jobId": "job-1", "seq": 1, "status": "ACCEPTED"}}
    )

    # Verify key orchestrator messages were sent
    orch_types = [m["type"] for m in fake_orch_ws.sent]
    assert "SEARCH_AGENT" in orch_types
    assert "CONNECT_AGENT" in orch_types
    assert "SERVICE_AGENT" in orch_types
    assert "PAYMENT_SUCCESSFUL" not in orch_types, "nobody reports payments any more"
    assert [m["type"] for m in fake_user_ws.messages if m["type"].startswith("PAYMENT")] == [
        "PAYMENT_REQUIRED",
        "PAYMENT_CONFIRMED",
    ]
    assert "ACCEPT" in orch_types
    assert "CLOSE" in orch_types

    # Verify user was informed
    agent_msgs = fake_user_ws.of_type("AGENT_MESSAGE")
    assert len(agent_msgs) >= 2  # at least progress + result

    # Verify session ended
    complete_msgs = fake_user_ws.of_type("SESSION_COMPLETE")
    assert len(complete_msgs) == 1
    assert complete_msgs[0]["data"]["success"] is True


@pytest.mark.asyncio
async def test_user_feedback_delivered_during_session() -> None:
    """user_feedback tool correctly pushes AGENT_MESSAGE to frontend."""
    responses = [
        _llm_response(
            [
                _tool_use_block(
                    "user_feedback", {"message": "Working on it!", "type": "progress"}, "tu_1"
                ),
                _tool_use_block("close_session", {"final_result": "done", "success": True}, "tu_2"),
            ]
        ),
    ]
    agent, fake_user_ws, _ = build_agent(responses)

    await agent.run_llm_turn()

    msgs = fake_user_ws.of_type("AGENT_MESSAGE")
    assert len(msgs) == 1
    assert msgs[0]["data"]["message"] == "Working on it!"
    assert msgs[0]["data"]["message_type"] == "progress"


@pytest.mark.asyncio
async def test_session_complete_on_close_session_tool() -> None:
    """close_session tool sends SESSION_COMPLETE and marks state CLOSED."""
    responses = [
        _llm_response(
            [
                _tool_use_block(
                    "close_session",
                    {"final_result": "All done!", "success": True, "summary": "Job complete"},
                    "tu_1",
                ),
            ]
        ),
    ]
    agent, fake_user_ws, fake_orch_ws = build_agent(responses)

    await agent.run_llm_turn()

    complete = fake_user_ws.of_type("SESSION_COMPLETE")
    assert len(complete) == 1
    assert complete[0]["data"]["final_result"] == "All done!"
    assert complete[0]["data"]["success"] is True

    # Orchestrator received CLOSE
    assert any(m["type"] == "CLOSE" for m in fake_orch_ws.sent)
    assert agent.state == AgentState.CLOSED


@pytest.mark.asyncio
async def test_text_response_delivered_as_agent_message() -> None:
    """Pure text LLM response (no tool calls) is forwarded to user."""
    responses = [
        _llm_response([_text_block("Let me help you with that!")], stop_reason="end_turn"),
    ]
    agent, fake_user_ws, _ = build_agent(responses)

    await agent.run_llm_turn()

    msgs = fake_user_ws.of_type("AGENT_MESSAGE")
    assert len(msgs) == 1
    assert "help you" in msgs[0]["data"]["message"]
