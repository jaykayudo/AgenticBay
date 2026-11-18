from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, cast

import anthropic
from anthropic import AsyncAnthropic, omit
from anthropic.types import MessageParam, OutputConfigParam

from app.llm.base import BaseLLMProvider, LLMMessage, LLMProviderError, LLMResponse, LLMUsage

Effort = Literal["low", "medium", "high", "xhigh", "max"]
_EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")


class AnthropicProvider(BaseLLMProvider):
    """
    Claude models through the official Anthropic SDK.

    Notes on current Claude models:
      * ``temperature`` is not sent: current models reject non-default
        sampling parameters, so the hint from the caller is ignored.
      * Responses may start with thinking blocks; only ``text`` blocks are
        returned as the answer.
      * ``effort`` (``output_config.effort``) controls how much the model
        thinks. ``None`` omits it, which older models (e.g. Haiku 4.5) need.
    """

    provider_name = "anthropic"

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

    async def complete(
        self,
        *,
        system: str,
        messages: Sequence[LLMMessage],
        max_tokens: int,
        temperature: float | None = None,
    ) -> LLMResponse:
        api_messages: list[MessageParam] = [
            {"role": m.role, "content": m.content} for m in messages
        ]
        output_config: OutputConfigParam | None = (
            {"effort": self.effort} if self.effort is not None else None
        )

        try:
            response = await self.client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=api_messages,
                output_config=output_config if output_config is not None else omit,
            )
        except anthropic.AnthropicError as exc:
            raise LLMProviderError(self.provider_name, str(exc)) from exc

        if response.stop_reason == "refusal":
            raise LLMProviderError(self.provider_name, "model declined the request (refusal)")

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
            usage=LLMUsage(
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
            ),
        )

    async def aclose(self) -> None:
        await self.client.close()
