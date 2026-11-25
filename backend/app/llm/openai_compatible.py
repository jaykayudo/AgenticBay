"""
Shared implementation for providers exposing an OpenAI-compatible
``POST /chat/completions`` endpoint (DeepSeek, Ollama, and most others).
Uses plain httpx so no extra SDK is needed.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Sequence
from typing import Any, ClassVar, Literal

import httpx
from pydantic import BaseModel

from app.llm.base import (
    BaseLLMProvider,
    LLMMessage,
    LLMProviderError,
    LLMResponse,
    json_instructions,
)
from app.llm.types import (
    AssistantMsg,
    ChatMessage,
    LLMResult,
    LLMUsage,
    StopReason,
    ToolCall,
    ToolResultMsg,
    ToolSpec,
    UserMsg,
)

# Some reasoning models (e.g. deepseek-r1 served by Ollama) inline their
# reasoning as <think>...</think> before the answer.
_THINK_BLOCK = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)

_FINISH_REASONS = {
    "stop": StopReason.END_TURN,
    "tool_calls": StopReason.TOOL_USE,
    "function_call": StopReason.TOOL_USE,
    "length": StopReason.MAX_TOKENS,
    "content_filter": StopReason.REFUSAL,
}

StructuredMode = Literal["json_schema", "json_object"]


def to_openai_messages(system: str, messages: Sequence[ChatMessage]) -> list[dict[str, Any]]:
    """Neutral messages as chat-completions messages, system prompt first."""
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for message in messages:
        if isinstance(message, UserMsg):
            out.append({"role": "user", "content": message.text})
        elif isinstance(message, ToolResultMsg):
            content = f"ERROR: {message.content}" if message.is_error else message.content
            out.append({"role": "tool", "tool_call_id": message.tool_call_id, "content": content})
        else:
            entry: dict[str, Any] = {"role": "assistant", "content": message.text}
            if message.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                    }
                    for call in message.tool_calls
                ]
            out.append(entry)
    return out


def to_openai_tools(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    """Tool specs as chat-completions function tools."""
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.input_schema,
            },
        }
        for t in tools
    ]


class OpenAICompatibleProvider(BaseLLMProvider):
    provider_name = "openai-compatible"
    supports_native_structured = True
    #: How the server constrains JSON output: a full schema, or "any JSON object".
    structured_mode: ClassVar[StructuredMode] = "json_schema"

    def __init__(
        self,
        model: str,
        *,
        base_url: str,
        api_key: str | None = None,
        timeout: float = 120.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(model)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout
        )

    async def _post(self, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """POST /chat/completions; returns the body and its first choice."""
        payload = {"model": self.model, "stream": False, **payload}
        try:
            resp = await self.client.post("/chat/completions", json=payload)
        except httpx.HTTPError as exc:
            raise LLMProviderError(self.provider_name, f"request failed: {exc!r}") from exc

        if resp.status_code >= 400:
            raise LLMProviderError(
                self.provider_name, f"HTTP {resp.status_code}: {resp.text[:500]}"
            )
        try:
            data: dict[str, Any] = resp.json()
            choice: dict[str, Any] = data["choices"][0]
            choice["message"]  # noqa: B018 - presence check
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMProviderError(
                self.provider_name, f"unexpected response body: {resp.text[:500]}"
            ) from exc
        return data, choice

    @staticmethod
    def _usage(data: dict[str, Any]) -> LLMUsage:
        usage = data.get("usage") or {}
        return LLMUsage(
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
        )

    def _text_response(self, data: dict[str, Any], choice: dict[str, Any]) -> LLMResponse:
        text = _THINK_BLOCK.sub("", choice["message"].get("content") or "")
        if not text.strip():
            raise LLMProviderError(
                self.provider_name,
                f"response contained no text (finish_reason={choice.get('finish_reason')})",
            )
        return LLMResponse(
            text=text,
            model=str(data.get("model") or self.model),
            stop_reason=choice.get("finish_reason"),
            usage=self._usage(data),
        )

    @staticmethod
    def _plain(messages: Sequence[LLMMessage]) -> list[dict[str, Any]]:
        return [{"role": m.role, "content": m.content} for m in messages]

    async def _complete(
        self,
        *,
        system: str,
        messages: Sequence[LLMMessage],
        max_tokens: int,
        temperature: float | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "messages": [{"role": "system", "content": system}, *self._plain(messages)],
            "max_tokens": max_tokens,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        return self._text_response(*await self._post(payload))

    async def _complete_native_json(
        self,
        *,
        system: str,
        messages: Sequence[LLMMessage],
        schema: type[BaseModel],
        max_tokens: int,
    ) -> LLMResponse:
        json_schema = schema.model_json_schema()
        if self.structured_mode == "json_schema":
            response_format: dict[str, Any] = {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "schema": json_schema},
            }
        else:
            # json_object only guarantees JSON, and needs the schema in the prompt.
            response_format = {"type": "json_object"}
            system += json_instructions(json_schema)
        payload = {
            "messages": [{"role": "system", "content": system}, *self._plain(messages)],
            "max_tokens": max_tokens,
            "temperature": 0.0,
            "response_format": response_format,
        }
        return self._text_response(*await self._post(payload))

    def _tool_calls(self, raw_calls: list[dict[str, Any]]) -> list[ToolCall]:
        calls: list[ToolCall] = []
        for raw in raw_calls:
            function = raw.get("function") or {}
            arguments: Any = function.get("arguments") or {}
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments) if arguments.strip() else {}
                except ValueError as exc:
                    raise LLMProviderError(
                        self.provider_name,
                        f"tool call {function.get('name')!r} arguments are not valid JSON",
                    ) from exc
            if not isinstance(arguments, dict):
                raise LLMProviderError(
                    self.provider_name,
                    f"tool call {function.get('name')!r} arguments not an object",
                )
            calls.append(
                ToolCall(
                    id=str(raw.get("id") or f"call_{uuid.uuid4().hex[:12]}"),
                    name=str(function.get("name") or ""),
                    arguments=arguments,
                )
            )
        return calls

    async def _complete_with_tools(
        self,
        *,
        system: str,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        max_tokens: int,
        temperature: float | None = None,
    ) -> LLMResult:
        payload: dict[str, Any] = {
            "messages": to_openai_messages(system, messages),
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = to_openai_tools(tools)
        if temperature is not None:
            payload["temperature"] = temperature
        data, choice = await self._post(payload)

        message = choice["message"]
        text = _THINK_BLOCK.sub("", message.get("content") or "").strip()
        calls = self._tool_calls(message.get("tool_calls") or [])
        stop = _FINISH_REASONS.get(str(choice.get("finish_reason")), StopReason.OTHER)
        # Some servers (older Ollama) report "stop" even when the model called tools.
        if calls and stop == StopReason.END_TURN:
            stop = StopReason.TOOL_USE
        if stop == StopReason.REFUSAL:
            raise LLMProviderError(self.provider_name, "response was filtered (content_filter)")
        return LLMResult(
            message=AssistantMsg(text=text or None, tool_calls=calls),
            stop_reason=stop,
            usage=self._usage(data),
            model=str(data.get("model") or self.model),
        )

    async def aclose(self) -> None:
        await self.client.aclose()
