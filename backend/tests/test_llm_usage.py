"""Every LLM provider call is recorded for `llm_usage` (GAP-LLM-03)."""

from __future__ import annotations

import json
import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from anthropic.types import Message
from pydantic import BaseModel

from app.core.config import settings
from app.llm import AnthropicProvider, LLMMessage, OllamaProvider, UserMsg, get_llm_provider
from app.llm.usage import UsageContext, UsageEvent, set_usage_recorder


class Answer(BaseModel):
    value: int


def _message(text: str, input_tokens: int, output_tokens: int) -> Message:
    return Message.model_validate(
        {
            "id": "msg",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        }
    )


def _anthropic(*responses: Message) -> AnthropicProvider:
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=list(responses))
    return AnthropicProvider("claude-sonnet-5-5", client=client)


async def test_text_call_records_tokens_and_context(llm_usage_events: list[UsageEvent]) -> None:
    session_id, user_id = uuid.uuid4(), uuid.uuid4()
    provider = _anthropic(_message("hi", 10, 3)).bind(
        "orchestrator", session_id=str(session_id), user_id=user_id
    )

    await provider.complete(
        system="s", messages=[LLMMessage(role="user", content="x")], max_tokens=10
    )

    (event,) = llm_usage_events
    assert event.provider == "anthropic"
    assert event.model == "claude-sonnet-5-5"
    assert event.context == UsageContext("orchestrator", session_id, user_id)
    assert (event.usage.input_tokens, event.usage.output_tokens) == (10, 3)


async def test_tool_call_is_recorded(llm_usage_events: list[UsageEvent]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "qwen3",
                "choices": [
                    {"message": {"role": "assistant", "content": "done"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 40, "completion_tokens": 2},
            },
        )

    provider = OllamaProvider("qwen3").bind("user_agent", session_id="not-a-uuid")
    provider.client._transport = httpx.MockTransport(handler)

    await provider.complete_with_tools(system="s", messages=[UserMsg(text="x")], tools=[])

    (event,) = llm_usage_events
    assert (event.provider, event.model, event.context.purpose) == ("ollama", "qwen3", "user_agent")
    assert event.context.session_id is None
    assert event.usage.input_tokens == 40


async def test_every_structured_attempt_is_recorded(llm_usage_events: list[UsageEvent]) -> None:
    provider = _anthropic(_message("nope", 5, 1), _message(json.dumps({"value": 3}), 7, 2))

    answer = await provider.complete_structured(system="s", prompt="p", schema=Answer)

    assert answer.value == 3
    assert [e.usage.input_tokens for e in llm_usage_events] == [5, 7]


async def test_recording_failure_does_not_fail_the_call() -> None:
    async def broken(event: UsageEvent) -> None:
        raise RuntimeError("database down")

    previous = set_usage_recorder(broken)
    try:
        response = await _anthropic(_message("still works", 1, 1)).complete(
            system="s", messages=[LLMMessage(role="user", content="x")], max_tokens=5
        )
    finally:
        set_usage_recorder(previous)

    assert response.text == "still works"


async def test_factory_binds_purpose_and_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    user_id = uuid.uuid4()

    provider = get_llm_provider(purpose="prompt_fit", user_id=str(user_id))

    assert provider.usage_context == UsageContext("prompt_fit", None, user_id)
    await provider.aclose()


async def test_default_context_is_general() -> None:
    provider: Any = _anthropic()

    assert provider.usage_context == UsageContext("general")
