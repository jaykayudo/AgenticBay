from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal, cast

import anthropic
from anthropic import AsyncAnthropic, omit, transform_schema
from anthropic.types import Message, MessageParam, OutputConfigParam, ToolParam
from pydantic import BaseModel

from app.llm.base import BaseLLMProvider, LLMMessage, LLMProviderError, LLMResponse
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

Effort = Literal["low", "medium", "high", "xhigh", "max"]
_EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")

_STOP_REASONS = {
    "end_turn": StopReason.END_TURN,
    "stop_sequence": StopReason.END_TURN,
    "tool_use": StopReason.TOOL_USE,
    "max_tokens": StopReason.MAX_TOKENS,
    "refusal": StopReason.REFUSAL,
}


def _user_blocks(message: UserMsg | ToolResultMsg) -> dict[str, Any]:
    if isinstance(message, UserMsg):
        return {"type": "text", "text": message.text}
    return {
        "type": "tool_result",
        "tool_use_id": message.tool_call_id,
        "content": message.content,
        "is_error": message.is_error,
    }


def _assistant_blocks(message: AssistantMsg) -> list[dict[str, Any]]:
    """The turn as Anthropic content blocks; replays the raw reply when Anthropic wrote it."""
    data = message.provider_data or {}
    if data.get("provider") == AnthropicProvider.provider_name and data.get("content"):
        return list(data["content"])
    blocks: list[dict[str, Any]] = []
    if message.text:
        blocks.append({"type": "text", "text": message.text})
    blocks.extend(
        {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
        for call in message.tool_calls
    )
    return blocks


def to_anthropic_messages(messages: Sequence[ChatMessage]) -> list[MessageParam]:
    """Neutral messages as Anthropic turns.

    Consecutive user-side messages (tool results, then any text) merge into one
    user turn with the tool results first, as the API requires.
    """
    turns: list[dict[str, Any]] = []
    for message in messages:
        if isinstance(message, AssistantMsg):
            blocks = _assistant_blocks(message)
            if blocks:
                turns.append({"role": "assistant", "content": blocks})
            continue
        block = _user_blocks(message)
        if turns and turns[-1]["role"] == "user":
            turns[-1]["content"].append(block)
        else:
            turns.append({"role": "user", "content": [block]})
    for turn in turns:
        if turn["role"] == "user":
            turn["content"].sort(key=lambda b: b["type"] != "tool_result")
    return cast(list[MessageParam], turns)


class AnthropicProvider(BaseLLMProvider):
    """
    Claude models through the official Anthropic SDK.

    Notes on current Claude models:
      * ``temperature`` is not sent: current models reject non-default
        sampling parameters, so the hint from the caller is ignored.
      * Responses may start with thinking blocks; only ``text`` blocks are
        returned as the answer. In tool-calling turns the raw content is kept in
        ``AssistantMsg.provider_data`` and replayed unchanged, as the API expects.
      * ``effort`` (``output_config.effort``) controls how much the model
        thinks. ``None`` omits it, which older models (e.g. Haiku 4.5) need.
    """

    provider_name = "anthropic"
    supports_native_structured = True

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        effort: str | None = "low",
        client: AsyncAnthropic | None = None,
    ) -> None:
        super().__init__(model)
        if effort is not None and effort not in _EFFORTS:
            raise ValueError(f"Invalid Anthropic effort {effort!r}; expected one of {_EFFORTS}")
        self.effort = cast(Effort | None, effort)
        # api_key=None lets the SDK resolve credentials from the environment.
        self.client = client or AsyncAnthropic(api_key=api_key or None)

    def _output_config(self, json_schema: dict[str, Any] | None = None) -> OutputConfigParam | Any:
        config: dict[str, Any] = {}
        if self.effort is not None:
            config["effort"] = self.effort
        if json_schema is not None:
            config["format"] = {"type": "json_schema", "schema": json_schema}
        return cast(OutputConfigParam, config) if config else omit

    async def _create(self, **kwargs: Any) -> Message:
        try:
            response: Message = await self.client.messages.create(model=self.model, **kwargs)
        except anthropic.AnthropicError as exc:
            raise LLMProviderError(self.provider_name, str(exc)) from exc
        if response.stop_reason == "refusal":
            raise LLMProviderError(self.provider_name, "model declined the request (refusal)")
        return response

    @staticmethod
    def _usage(response: Message) -> LLMUsage:
        return LLMUsage(
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )

    def _text_response(self, response: Message) -> LLMResponse:
        text = "".join(block.text for block in response.content if block.type == "text")
        if not text:
            raise LLMProviderError(
                self.provider_name,
                f"response contained no text (stop_reason={response.stop_reason})",
            )
        return LLMResponse(
            text=text,
            model=response.model,
            stop_reason=response.stop_reason,
            usage=self._usage(response),
        )

    async def _complete(
        self,
        *,
        system: str,
        messages: Sequence[LLMMessage],
        max_tokens: int,
        temperature: float | None = None,
    ) -> LLMResponse:
        response = await self._create(
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": m.role, "content": m.content} for m in messages],
            output_config=self._output_config(),
        )
        return self._text_response(response)

    async def _complete_native_json(
        self,
        *,
        system: str,
        messages: Sequence[LLMMessage],
        schema: type[BaseModel],
        max_tokens: int,
    ) -> LLMResponse:
        response = await self._create(
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": m.role, "content": m.content} for m in messages],
            output_config=self._output_config(transform_schema(schema)),
        )
        return self._text_response(response)

    async def _complete_with_tools(
        self,
        *,
        system: str,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        max_tokens: int,
        temperature: float | None = None,
    ) -> LLMResult:
        tool_params: list[ToolParam] = [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in tools
        ]
        response = await self._create(
            max_tokens=max_tokens,
            system=system,
            messages=to_anthropic_messages(messages),
            tools=tool_params if tool_params else omit,
            output_config=self._output_config(),
        )
        text = "".join(block.text for block in response.content if block.type == "text")
        calls = [
            ToolCall(id=block.id, name=block.name, arguments=dict(block.input or {}))
            for block in response.content
            if block.type == "tool_use"
        ]
        raw = [block.model_dump(mode="json", exclude_none=True) for block in response.content]
        stop = _STOP_REASONS.get(str(response.stop_reason), StopReason.OTHER)
        return LLMResult(
            message=AssistantMsg(
                text=text or None,
                tool_calls=calls,
                provider_data={
                    "provider": self.provider_name,
                    "model": response.model,
                    "content": raw,
                },
            ),
            stop_reason=stop,
            usage=self._usage(response),
            model=response.model,
        )

    async def aclose(self) -> None:
        await self.client.close()
