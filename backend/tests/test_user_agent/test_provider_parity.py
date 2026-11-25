"""The user-agent loop behaves the same on the Anthropic and OpenAI-compatible adapters.

One scripted conversation, written once in neutral terms, is served in each
provider's wire format (an Anthropic `Message` from a faked SDK client; a
chat-completions body through httpx.MockTransport). The agent runs with the
real `AgentLLM` and real `SessionMemory` (on FakeRedis), so the conversation is
stored in neutral form and converted back on every call.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from anthropic.types import Message

from app.agents.user_agent import memory as memory_module
from app.agents.user_agent.llm import AgentLLM
from app.agents.user_agent.memory import SessionMemory
from app.agents.user_agent.types import AgentState
from app.llm import AnthropicProvider, BaseLLMProvider, OllamaProvider, ToolResultMsg, UserMsg
from tests.fakes import FakeRedis
from tests.test_user_agent.conftest import build_agent


@dataclass
class Turn:
    """One scripted model reply."""

    text: str | None = None
    calls: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)


SCRIPT = [
    Turn(
        text="Let me look.",
        calls=[
            ("c1", "user_feedback", {"message": "Searching for agents...", "type": "progress"}),
            (
                "c2",
                "send_orchestrator_message",
                {"message_type": "SEARCH_AGENT", "data": {"message": "translate a pdf"}},
            ),
        ],
    ),
    Turn(text="I found PDF Translator, rated 4.8. Shall I connect to it?"),
]


def _anthropic_message(turn: Turn) -> Message:
    content: list[dict[str, Any]] = [{"type": "thinking", "thinking": "", "signature": "sig"}]
    if turn.text:
        content.append({"type": "text", "text": turn.text})
    content += [
        {"type": "tool_use", "id": cid, "name": name, "input": args}
        for cid, name, args in turn.calls
    ]
    return Message.model_validate(
        {
            "id": "msg",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-5",
            "content": content,
            "stop_reason": "tool_use" if turn.calls else "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 20},
        }
    )


def _chat_body(turn: Turn) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": turn.text}
    if turn.calls:
        message["tool_calls"] = [
            {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(a)}}
            for cid, name, a in turn.calls
        ]
    return {
        "model": "qwen3",
        "choices": [{"message": message, "finish_reason": "tool_calls" if turn.calls else "stop"}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
    }


def anthropic_provider(requests: list[dict[str, Any]]) -> BaseLLMProvider:
    replies = [_anthropic_message(t) for t in SCRIPT]

    async def create(**kwargs: Any) -> Message:
        requests.append(json.loads(json.dumps(kwargs, default=str)))
        return replies.pop(0)

    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=create)
    client.close = AsyncMock()
    return AnthropicProvider("claude-sonnet-5-5", client=client)


def openai_provider(requests: list[dict[str, Any]]) -> BaseLLMProvider:
    replies = [_chat_body(t) for t in SCRIPT]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=replies.pop(0))

    provider = OllamaProvider("qwen3")
    provider.client._transport = httpx.MockTransport(handler)
    return provider


PROVIDERS: dict[str, Callable[[list[dict[str, Any]]], BaseLLMProvider]] = {
    "anthropic": anthropic_provider,
    "openai-compatible": openai_provider,
}


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()

    async def _get_redis() -> FakeRedis:
        return fake

    monkeypatch.setattr(memory_module, "get_redis", _get_redis)
    return fake


@pytest.mark.parametrize("provider_name", list(PROVIDERS))
async def test_scripted_conversation_runs_the_same_on_each_adapter(
    provider_name: str, redis: FakeRedis
) -> None:
    requests: list[dict[str, Any]] = []
    agent, user_ws, orchestrator_ws = build_agent([])
    agent.memory = SessionMemory("parity-session")
    agent.llm = AgentLLM(provider=PROVIDERS[provider_name](requests))

    # Turn 1: the model reports progress and asks the orchestrator to search.
    await agent.memory.add_user_message("Translate this PDF into French")
    await agent.run_llm_turn()

    assert orchestrator_ws.sent == [
        {"type": "SEARCH_AGENT", "data": {"message": "translate a pdf"}}
    ]
    assert user_ws.of_type("AGENT_MESSAGE")[0]["data"]["message"] == "Searching for agents..."

    # Turn 2: search results arrive as system context; the model answers in text.
    await agent.run_llm_turn(prompt_context="SEARCH_RESULTS: PDF Translator (4.8)")

    final = user_ws.of_type("AGENT_MESSAGE")[-1]["data"]["message"]
    assert final == "I found PDF Translator, rated 4.8. Shall I connect to it?"
    assert agent.state != AgentState.CLOSED

    # Memory holds neutral messages only, whatever provider wrote them.
    stored = await agent.memory.get_messages_for_llm()
    assert [m.role for m in stored] == ["user", "assistant", "tool", "tool", "user", "assistant"]
    assert [m.tool_call_id for m in stored if isinstance(m, ToolResultMsg)] == ["c1", "c2"]
    assert isinstance(stored[4], UserMsg) and stored[4].text.startswith("[SYSTEM CONTEXT]")

    # The second request carried both tool results back in the provider's format.
    second = requests[1]
    if provider_name == "anthropic":
        results_turn = second["messages"][2]
        assert results_turn["role"] == "user"
        kinds = [block["type"] for block in results_turn["content"]]
        assert kinds == ["tool_result", "tool_result", "text"]
        # The thinking block from turn 1 was replayed unchanged.
        assert second["messages"][1]["content"][0]["type"] == "thinking"
    else:
        roles = [m["role"] for m in second["messages"]]
        assert roles == ["system", "user", "assistant", "tool", "tool", "user"]
        assert second["messages"][2]["tool_calls"][1]["function"]["name"] == (
            "send_orchestrator_message"
        )


async def test_switching_provider_mid_conversation_keeps_working(redis: FakeRedis) -> None:
    """History written on Anthropic is replayed to an OpenAI-compatible provider."""
    anthropic_requests: list[dict[str, Any]] = []
    openai_requests: list[dict[str, Any]] = []
    agent, user_ws, _ = build_agent([])
    agent.memory = SessionMemory("switch-session")
    agent.llm = AgentLLM(provider=anthropic_provider(anthropic_requests))

    await agent.memory.add_user_message("Translate this PDF into French")
    await agent.run_llm_turn()

    openai = openai_provider(openai_requests)
    openai.client._transport = httpx.MockTransport(  # type: ignore[attr-defined]
        lambda request: (
            openai_requests.append(json.loads(request.content))
            or httpx.Response(200, json=_chat_body(SCRIPT[1]))
        )
    )
    agent.llm = AgentLLM(provider=openai)
    await agent.run_llm_turn(prompt_context="SEARCH_RESULTS: PDF Translator (4.8)")

    assistant = openai_requests[0]["messages"][2]
    assert assistant["role"] == "assistant"
    assert [c["id"] for c in assistant["tool_calls"]] == ["c1", "c2"]
    assert user_ws.of_type("AGENT_MESSAGE")[-1]["data"]["message"].startswith("I found")


async def test_old_format_memory_is_discarded(redis: FakeRedis) -> None:
    memory = SessionMemory("legacy")
    await redis.set(
        "user_agent_memory:v2:legacy",
        json.dumps([{"role": "user", "content": [{"type": "tool_result"}]}]),
    )

    assert await memory.get_messages_for_llm() == []
    assert await redis.get("user_agent_memory:v2:legacy") is None
