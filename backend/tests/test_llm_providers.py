"""
Unit tests for the LLM provider abstraction (app.llm).

No network: the Anthropic SDK client is an AsyncMock, and the
OpenAI-compatible providers (DeepSeek, Ollama) use httpx.MockTransport.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import anthropic
import httpx
import pytest

from app.llm import (
    AnthropicProvider,
    BaseLLMProvider,
    DeepSeekProvider,
    LLMMessage,
    LLMProviderError,
    OllamaProvider,
    get_llm_provider,
)

pytestmark = [pytest.mark.asyncio]

MESSAGES = [LLMMessage(role="user", content="hello")]


# ═══════════════════════════════════════════════════════════════════════════════
# BaseLLMProvider contract
# ═══════════════════════════════════════════════════════════════════════════════


async def test_base_provider_cannot_be_instantiated() -> None:
    with pytest.raises(TypeError):
        BaseLLMProvider("model")  # type: ignore[abstract]


async def test_provider_without_complete_cannot_be_instantiated() -> None:
    class Incomplete(BaseLLMProvider):
        provider_name = "incomplete"

        async def aclose(self) -> None:
            pass

    with pytest.raises(TypeError):
        Incomplete("model")  # type: ignore[abstract]


async def test_empty_model_rejected() -> None:
    with pytest.raises(ValueError):
        OllamaProvider("")


# ═══════════════════════════════════════════════════════════════════════════════
# AnthropicProvider
# ═══════════════════════════════════════════════════════════════════════════════


def _block(type_: str, text: str = "") -> MagicMock:
    block = MagicMock()
    block.type = type_
    block.text = text
    return block


def _anthropic_response(
    blocks: list[MagicMock], stop_reason: str = "end_turn", model: str = "claude-sonnet-5-5"
) -> MagicMock:
    resp = MagicMock()
    resp.content = blocks
    resp.stop_reason = stop_reason
    resp.model = model
    resp.usage.input_tokens = 12
    resp.usage.output_tokens = 34
    return resp


def _anthropic(response: Any = None, *, effort: str | None = "low") -> AnthropicProvider:
    client = MagicMock()
    client.messages.create = AsyncMock(return_value=response)
    client.close = AsyncMock()
    return AnthropicProvider("claude-sonnet-5-5", effort=effort, client=client)


async def test_anthropic_returns_text_and_usage() -> None:
    provider = _anthropic(_anthropic_response([_block("text", "hi there")]))

    result = await provider.complete(system="sys", messages=MESSAGES, max_tokens=100)

    assert result.text == "hi there"
    assert result.model == "claude-sonnet-5-5"
    assert result.stop_reason == "end_turn"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (12, 34)


async def test_anthropic_skips_thinking_blocks() -> None:
    provider = _anthropic(
        _anthropic_response([_block("thinking"), _block("text", "answer"), _block("text", "!")])
    )

    result = await provider.complete(system="sys", messages=MESSAGES, max_tokens=100)

    assert result.text == "answer!"


async def test_anthropic_request_shape() -> None:
    provider = _anthropic(_anthropic_response([_block("text", "x")]))

    await provider.complete(system="sys", messages=MESSAGES, max_tokens=321, temperature=0.0)

    kwargs = provider.client.messages.create.call_args.kwargs  # type: ignore[attr-defined]
    assert kwargs["model"] == "claude-sonnet-5-5"
    assert kwargs["system"] == "sys"
    assert kwargs["max_tokens"] == 321
    assert kwargs["messages"] == [{"role": "user", "content": "hello"}]
    assert kwargs["output_config"] == {"effort": "low"}
    # Current Claude models reject sampling parameters.
    assert "temperature" not in kwargs


async def test_anthropic_omits_effort_when_none() -> None:
    provider = _anthropic(_anthropic_response([_block("text", "x")]), effort=None)

    await provider.complete(system="sys", messages=MESSAGES, max_tokens=10)

    kwargs = provider.client.messages.create.call_args.kwargs  # type: ignore[attr-defined]
    assert kwargs["output_config"] is anthropic.omit


async def test_anthropic_rejects_invalid_effort() -> None:
    with pytest.raises(ValueError):
        AnthropicProvider("claude-sonnet-5-5", effort="extreme", client=MagicMock())


async def test_anthropic_refusal_raises() -> None:
    provider = _anthropic(_anthropic_response([], stop_reason="refusal"))

    with pytest.raises(LLMProviderError, match="refusal"):
        await provider.complete(system="sys", messages=MESSAGES, max_tokens=10)


async def test_anthropic_no_text_raises() -> None:
    provider = _anthropic(_anthropic_response([_block("thinking")], stop_reason="max_tokens"))

    with pytest.raises(LLMProviderError, match="max_tokens"):
        await provider.complete(system="sys", messages=MESSAGES, max_tokens=10)


async def test_anthropic_sdk_error_wrapped() -> None:
    provider = _anthropic()
    provider.client.messages.create.side_effect = anthropic.AnthropicError("boom")  # type: ignore[attr-defined]

    with pytest.raises(LLMProviderError, match="boom") as exc_info:
        await provider.complete(system="sys", messages=MESSAGES, max_tokens=10)
    assert exc_info.value.provider == "anthropic"


async def test_anthropic_aclose_closes_client() -> None:
    provider = _anthropic()

    async with provider:
        pass

    provider.client.close.assert_awaited_once()  # type: ignore[attr-defined]


# ═══════════════════════════════════════════════════════════════════════════════
# OpenAI-compatible providers (DeepSeek, Ollama)
# ═══════════════════════════════════════════════════════════════════════════════


def _chat_body(content: str | None, finish_reason: str = "stop") -> dict[str, Any]:
    return {
        "model": "served-model",
        "choices": [
            {"message": {"role": "assistant", "content": content}, "finish_reason": finish_reason}
        ],
        "usage": {"prompt_tokens": 5, "completion_tokens": 7},
    }


def _transport(
    captured: list[httpx.Request], respond: Callable[[httpx.Request], httpx.Response]
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return respond(request)

    return httpx.MockTransport(handler)


def _deepseek(
    respond: Callable[[httpx.Request], httpx.Response], captured: list[httpx.Request]
) -> DeepSeekProvider:
    provider = DeepSeekProvider("deepseek-chat", api_key="sk-test")
    # Swap the transport but keep the base URL and auth header the provider configured.
    provider.client._transport = _transport(captured, respond)
    return provider


async def test_deepseek_request_and_response() -> None:
    captured: list[httpx.Request] = []
    provider = _deepseek(lambda r: httpx.Response(200, json=_chat_body("hello back")), captured)

    result = await provider.complete(
        system="sys", messages=MESSAGES, max_tokens=50, temperature=0.0
    )

    request = captured[0]
    assert str(request.url) == "https://api.deepseek.com/chat/completions"
    assert request.headers["Authorization"] == "Bearer sk-test"
    body = json.loads(request.content)
    assert body["model"] == "deepseek-chat"
    assert body["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hello"},
    ]
    assert body["max_tokens"] == 50
    assert body["temperature"] == 0.0
    assert body["stream"] is False

    assert result.text == "hello back"
    assert result.model == "served-model"
    assert result.stop_reason == "stop"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (5, 7)


async def test_deepseek_omits_temperature_when_none() -> None:
    captured: list[httpx.Request] = []
    provider = _deepseek(lambda r: httpx.Response(200, json=_chat_body("x")), captured)

    await provider.complete(system="sys", messages=MESSAGES, max_tokens=50)

    assert "temperature" not in json.loads(captured[0].content)


async def test_deepseek_requires_api_key() -> None:
    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        DeepSeekProvider("deepseek-chat", api_key="")


async def test_deepseek_http_error_raises() -> None:
    provider = _deepseek(lambda r: httpx.Response(401, json={"error": "bad key"}), [])

    with pytest.raises(LLMProviderError, match="HTTP 401"):
        await provider.complete(system="sys", messages=MESSAGES, max_tokens=50)


async def test_deepseek_transport_error_raises() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable", request=request)

    provider = _deepseek(fail, [])

    with pytest.raises(LLMProviderError, match="request failed"):
        await provider.complete(system="sys", messages=MESSAGES, max_tokens=50)


async def test_deepseek_empty_content_raises() -> None:
    provider = _deepseek(lambda r: httpx.Response(200, json=_chat_body(None, "length")), [])

    with pytest.raises(LLMProviderError, match="length"):
        await provider.complete(system="sys", messages=MESSAGES, max_tokens=50)


async def test_deepseek_malformed_body_raises() -> None:
    provider = _deepseek(lambda r: httpx.Response(200, json={"unexpected": True}), [])

    with pytest.raises(LLMProviderError, match="unexpected response body"):
        await provider.complete(system="sys", messages=MESSAGES, max_tokens=50)


async def test_ollama_uses_v1_endpoint_without_auth() -> None:
    captured: list[httpx.Request] = []
    provider = OllamaProvider("llama3.1", base_url="http://ollama.local:11434/")
    provider.client._transport = _transport(
        captured, lambda r: httpx.Response(200, json=_chat_body("local answer"))
    )

    result = await provider.complete(system="sys", messages=MESSAGES, max_tokens=50)

    assert str(captured[0].url) == "http://ollama.local:11434/v1/chat/completions"
    assert "Authorization" not in captured[0].headers
    assert result.text == "local answer"


async def test_ollama_strips_inline_think_block() -> None:
    provider = OllamaProvider("deepseek-r1")
    provider.client._transport = _transport(
        [],
        lambda r: httpx.Response(
            200, json=_chat_body('<think>\nreasoning here\n</think>\n\n{"ok": true}')
        ),
    )

    result = await provider.complete(system="sys", messages=MESSAGES, max_tokens=50)

    assert result.text == '{"ok": true}'


# ═══════════════════════════════════════════════════════════════════════════════
# get_llm_provider
# ═══════════════════════════════════════════════════════════════════════════════


async def test_factory_builds_each_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "sk-test")

    anthropic_provider = get_llm_provider("anthropic")
    ollama_provider = get_llm_provider("OLLAMA", model="qwen3")
    deepseek_provider = get_llm_provider("deepseek")

    assert isinstance(anthropic_provider, AnthropicProvider)
    assert anthropic_provider.model == settings.ANTHROPIC_MODEL
    assert isinstance(ollama_provider, OllamaProvider)
    assert ollama_provider.model == "qwen3"
    assert isinstance(deepseek_provider, DeepSeekProvider)
    assert deepseek_provider.model == settings.DEEPSEEK_MODEL

    for p in (anthropic_provider, ollama_provider, deepseek_provider):
        await p.aclose()


async def test_factory_defaults_to_settings_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")

    provider = get_llm_provider()

    assert isinstance(provider, OllamaProvider)
    await provider.aclose()


async def test_factory_unknown_provider_raises() -> None:
    with pytest.raises(ValueError, match="Unknown LLM provider 'gpt'"):
        get_llm_provider("gpt")
