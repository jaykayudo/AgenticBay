"""Tool calling and structured output on the neutral LLM types (D-28).

The Anthropic client is faked at `messages.create` and returns real SDK
`Message` objects; the OpenAI-compatible providers run on httpx.MockTransport.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import anthropic
import httpx
import pytest
from anthropic.types import Message
from pydantic import BaseModel

from app.llm import (
    AnthropicProvider,
    AssistantMsg,
    DeepSeekProvider,
    LLMProviderError,
    LLMStructuredOutputError,
    OllamaProvider,
    StopReason,
    ToolCall,
    ToolResultMsg,
    ToolSpec,
    UserMsg,
)
from app.llm.anthropic_provider import to_anthropic_messages
from app.llm.openai_compatible import to_openai_messages

WEATHER = ToolSpec(
    name="get_weather",
    description="Weather for a city",
    input_schema={"type": "object", "properties": {"city": {"type": "string"}}},
)


class Verdict(BaseModel):
    fits: bool
    reason: str


# ── Anthropic ─────────────────────────────────────────────────────────────────


def _message(
    content: list[dict[str, Any]], stop_reason: str = "end_turn", model: str = "claude-sonnet-5-5"
) -> Message:
    return Message.model_validate(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 20, "output_tokens": 8},
        }
    )


def _anthropic(*responses: Message) -> AnthropicProvider:
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=list(responses))
    client.close = AsyncMock()
    return AnthropicProvider("claude-sonnet-5-5", effort="low", client=client)


def _kwargs(provider: AnthropicProvider, call: int = -1) -> dict[str, Any]:
    return dict(provider.client.messages.create.call_args_list[call].kwargs)  # type: ignore[attr-defined]


TOOL_TURN = [
    {"type": "thinking", "thinking": "", "signature": "sig-abc"},
    {"type": "text", "text": "Checking."},
    {"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {"city": "Paris"}},
]


async def test_anthropic_tool_turn_is_parsed_into_neutral_types() -> None:
    provider = _anthropic(_message(TOOL_TURN, stop_reason="tool_use"))

    result = await provider.complete_with_tools(
        system="sys", messages=[UserMsg(text="Weather in Paris?")], tools=[WEATHER]
    )

    assert result.stop_reason == StopReason.TOOL_USE
    assert result.message.text == "Checking."
    assert result.message.tool_calls == [
        ToolCall(id="toolu_1", name="get_weather", arguments={"city": "Paris"})
    ]
    assert (result.usage.input_tokens, result.usage.output_tokens) == (20, 8)
    kwargs = _kwargs(provider)
    assert kwargs["tools"] == [WEATHER.model_dump()]
    assert kwargs["system"] == "sys"
    assert kwargs["output_config"] == {"effort": "low"}
    assert kwargs["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "Weather in Paris?"}]}
    ]


async def test_anthropic_replays_its_own_raw_turn_including_thinking() -> None:
    provider = _anthropic(
        _message(TOOL_TURN, stop_reason="tool_use"),
        _message([{"type": "text", "text": "Sunny."}]),
    )
    first = await provider.complete_with_tools(
        system="sys", messages=[UserMsg(text="Weather?")], tools=[WEATHER]
    )

    history = [
        UserMsg(text="Weather?"),
        first.message,
        ToolResultMsg(tool_call_id="toolu_1", content='{"temp": 21}'),
        UserMsg(text="[SYSTEM CONTEXT] note"),
    ]
    second = await provider.complete_with_tools(system="sys", messages=history, tools=[WEATHER])

    sent = _kwargs(provider)["messages"]
    assert sent[1] == {"role": "assistant", "content": TOOL_TURN}
    # Tool results and the following text share one user turn, results first.
    assert sent[2] == {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "toolu_1",
                "content": '{"temp": 21}',
                "is_error": False,
            },
            {"type": "text", "text": "[SYSTEM CONTEXT] note"},
        ],
    }
    assert second.stop_reason == StopReason.END_TURN
    assert second.message.text == "Sunny."
    assert second.message.tool_calls == []


def test_anthropic_rebuilds_turns_written_by_another_provider() -> None:
    turn = AssistantMsg(
        text="Let me check.",
        tool_calls=[ToolCall(id="call_9", name="get_weather", arguments={"city": "Rome"})],
    )

    sent = to_anthropic_messages([UserMsg(text="hi"), turn])

    assert sent[1] == {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "Let me check."},
            {"type": "tool_use", "id": "call_9", "name": "get_weather", "input": {"city": "Rome"}},
        ],
    }


async def test_anthropic_tool_turn_refusal_raises() -> None:
    provider = _anthropic(_message([], stop_reason="refusal"))

    with pytest.raises(LLMProviderError, match="refusal"):
        await provider.complete_with_tools(
            system="sys", messages=[UserMsg(text="x")], tools=[WEATHER]
        )


async def test_anthropic_structured_uses_native_json_schema() -> None:
    provider = _anthropic(_message([{"type": "text", "text": '{"fits": true, "reason": "ok"}'}]))

    verdict = await provider.complete_structured(system="judge", prompt="fit?", schema=Verdict)

    assert verdict == Verdict(fits=True, reason="ok")
    output_config = _kwargs(provider)["output_config"]
    assert output_config["effort"] == "low"
    assert output_config["format"]["type"] == "json_schema"
    assert output_config["format"]["schema"]["additionalProperties"] is False
    assert _kwargs(provider)["system"] == "judge"


async def test_structured_falls_back_to_prompt_and_retries_on_invalid_output() -> None:
    provider = _anthropic(
        _message([{"type": "text", "text": '{"fits": "maybe"}'}]),
        _message([{"type": "text", "text": '```json\n{"fits": false, "reason": "no"}\n```'}]),
    )

    verdict = await provider.complete_structured(system="judge", prompt="fit?", schema=Verdict)

    assert verdict == Verdict(fits=False, reason="no")
    retry = _kwargs(provider, 1)
    assert "format" not in retry["output_config"]
    assert "JSON schema" in retry["system"]
    assert [m["role"] for m in retry["messages"]] == ["user", "assistant", "user"]
    assert "did not match the schema" in retry["messages"][2]["content"]


async def test_structured_raises_after_the_attempt_budget() -> None:
    bad = [_message([{"type": "text", "text": "not json"}]) for _ in range(3)]
    provider = _anthropic(*bad)

    with pytest.raises(LLMStructuredOutputError, match="after 3 attempts"):
        await provider.complete_structured(system="s", prompt="p", schema=Verdict)
    assert provider.client.messages.create.await_count == 3  # type: ignore[attr-defined]


async def test_structured_falls_back_when_native_mode_errors() -> None:
    provider = _anthropic(_message([{"type": "text", "text": '{"fits": true, "reason": "r"}'}]))
    provider.client.messages.create.side_effect = [  # type: ignore[attr-defined]
        anthropic.AnthropicError("structured outputs unsupported"),
        _message([{"type": "text", "text": '{"fits": true, "reason": "r"}'}]),
    ]

    verdict = await provider.complete_structured(system="s", prompt="p", schema=Verdict)

    assert verdict.fits is True
    assert "format" not in _kwargs(provider, 1)["output_config"]


# ── OpenAI-compatible ─────────────────────────────────────────────────────────


def _chat(message: dict[str, Any], finish_reason: str) -> dict[str, Any]:
    return {
        "model": "served",
        "choices": [{"message": {"role": "assistant", **message}, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 4},
    }


def _ollama(
    *bodies: dict[str, Any],
    captured: list[dict[str, Any]],
    cls: Callable[..., Any] = OllamaProvider,
) -> Any:
    replies = list(bodies)

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(200, json=replies.pop(0))

    if cls is DeepSeekProvider:
        provider = DeepSeekProvider("deepseek-chat", api_key="sk")
    else:
        provider = OllamaProvider("qwen3")
    provider.client._transport = httpx.MockTransport(handler)
    return provider


async def test_openai_tool_turn_request_and_parsing() -> None:
    captured: list[dict[str, Any]] = []
    call = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "get_weather", "arguments": '{"city": "Paris"}'},
    }
    provider = _ollama(
        _chat({"content": None, "tool_calls": [call]}, "tool_calls"), captured=captured
    )

    result = await provider.complete_with_tools(
        system="sys", messages=[UserMsg(text="Weather?")], tools=[WEATHER], temperature=0.2
    )

    assert result.stop_reason == StopReason.TOOL_USE
    assert result.message.tool_calls == [
        ToolCall(id="call_1", name="get_weather", arguments={"city": "Paris"})
    ]
    assert result.message.text is None
    body = captured[0]
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Weather for a city",
                "parameters": WEATHER.input_schema,
            },
        }
    ]
    assert body["temperature"] == 0.2
    assert body["messages"][0] == {"role": "system", "content": "sys"}


def test_openai_message_conversion() -> None:
    history = [
        UserMsg(text="Weather?"),
        AssistantMsg(
            text=None,
            tool_calls=[ToolCall(id="c1", name="get_weather", arguments={"city": "Oslo"})],
            provider_data={"provider": "anthropic", "content": [{"type": "thinking"}]},
        ),
        ToolResultMsg(tool_call_id="c1", content="timeout", is_error=True),
    ]

    assert to_openai_messages("sys", history) == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "Weather?"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "get_weather", "arguments": '{"city": "Oslo"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "ERROR: timeout"},
    ]


async def test_openai_stop_with_tool_calls_counts_as_tool_use() -> None:
    call = {"id": "c", "function": {"name": "get_weather", "arguments": {"city": "Lima"}}}
    provider = _ollama(_chat({"content": "", "tool_calls": [call]}, "stop"), captured=[])

    result = await provider.complete_with_tools(
        system="s", messages=[UserMsg(text="x")], tools=[WEATHER]
    )

    assert result.stop_reason == StopReason.TOOL_USE
    assert result.message.tool_calls[0].arguments == {"city": "Lima"}


async def test_openai_invalid_tool_arguments_raise() -> None:
    call = {"id": "c", "function": {"name": "get_weather", "arguments": "{city: Lima"}}
    provider = _ollama(_chat({"content": None, "tool_calls": [call]}, "tool_calls"), captured=[])

    with pytest.raises(LLMProviderError, match="not valid JSON"):
        await provider.complete_with_tools(
            system="s", messages=[UserMsg(text="x")], tools=[WEATHER]
        )


async def test_ollama_structured_sends_json_schema_response_format() -> None:
    captured: list[dict[str, Any]] = []
    provider = _ollama(
        _chat({"content": '{"fits": true, "reason": "r"}'}, "stop"), captured=captured
    )

    verdict = await provider.complete_structured(system="s", prompt="p", schema=Verdict)

    assert verdict.reason == "r"
    response_format = captured[0]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["name"] == "Verdict"


async def test_deepseek_structured_uses_json_object_mode_with_schema_in_prompt() -> None:
    captured: list[dict[str, Any]] = []
    provider = _ollama(
        _chat({"content": '{"fits": false, "reason": "r"}'}, "stop"),
        captured=captured,
        cls=DeepSeekProvider,
    )

    verdict = await provider.complete_structured(system="s", prompt="p", schema=Verdict)

    assert verdict.fits is False
    assert captured[0]["response_format"] == {"type": "json_object"}
    assert "JSON schema" in captured[0]["messages"][0]["content"]
