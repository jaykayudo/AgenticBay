"""
Provider-neutral interface for LLMs (D-28).

Every concrete provider (Anthropic, Ollama, DeepSeek, ...) subclasses
``BaseLLMProvider`` and implements the protected ``_complete``,
``_complete_with_tools`` and (optionally) ``_complete_native_json``. Callers only
use the public methods, so the provider can be swapped through config without
touching business logic.

Every provider request is recorded in `llm_usage` (GAP-LLM-03) under the
provider's `usage_context`; set it with `bind(purpose, session_id=, user_id=)`.
"""

from __future__ import annotations

import abc
import json
import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, ClassVar, Literal, Self, TypeVar

from pydantic import BaseModel, ValidationError

from app.llm.types import ChatMessage, LLMResult, LLMUsage, ToolSpec
from app.llm.usage import UsageContext, UsageEvent, record_usage

logger = logging.getLogger(__name__)

Role = Literal["user", "assistant"]
M = TypeVar("M", bound=BaseModel)

_CODE_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)
_MAX_ERROR_CHARS = 1500


@dataclass(frozen=True)
class LLMMessage:
    """One plain-text conversation turn. The system prompt is passed separately."""

    role: Role
    content: str


@dataclass(frozen=True)
class LLMResponse:
    """Normalised result of a text completion, whatever provider produced it."""

    text: str
    model: str
    stop_reason: str | None = None
    usage: LLMUsage = field(default_factory=LLMUsage)


class LLMProviderError(RuntimeError):
    """Raised when a provider call fails or returns no usable output."""

    def __init__(self, provider: str, message: str) -> None:
        super().__init__(f"[{provider}] {message}")
        self.provider = provider


class LLMStructuredOutputError(LLMProviderError):
    """`complete_structured` got no valid object within its attempt budget."""


def strip_code_fence(text: str) -> str:
    """The JSON inside a ```json fenced block, which many models emit; else the text."""
    match = _CODE_FENCE.match(text.strip())
    return match.group(1) if match else text.strip()


def json_instructions(schema: dict[str, Any]) -> str:
    """System-prompt suffix asking for a bare JSON object matching `schema`."""
    return (
        "\n\nRespond with only a JSON object that matches this JSON schema. "
        "No prose, no code fences.\n"
        f"{json.dumps(schema, separators=(',', ':'))}"
    )


class BaseLLMProvider(abc.ABC):
    """
    Contract every LLM provider must implement.

    Implementations must:
      * translate the system prompt and messages into the provider's format,
      * return the model's answer (never reasoning/thinking output) as text,
      * raise ``LLMProviderError`` for transport errors, API errors, refusals
        and responses with no usable output, so callers handle one error type.
    """

    #: Short identifier used in config (``LLM_PROVIDER``) and error messages.
    provider_name: ClassVar[str]
    #: True when ``_complete_native_json`` constrains output to a JSON schema.
    supports_native_structured: ClassVar[bool] = False

    def __init__(self, model: str) -> None:
        if not model:
            raise ValueError(f"{type(self).__name__} requires a model name")
        self.model = model
        self.usage_context = UsageContext()

    def bind(
        self,
        purpose: str,
        *,
        session_id: uuid.UUID | str | None = None,
        user_id: uuid.UUID | str | None = None,
    ) -> Self:
        """Attribute this provider's calls in `llm_usage` to a purpose, session and user."""
        self.usage_context = UsageContext.build(purpose, session_id=session_id, user_id=user_id)
        return self

    async def _record(self, model: str, usage: LLMUsage) -> None:
        await record_usage(
            UsageEvent(self.provider_name, model or self.model, self.usage_context, usage)
        )

    # ── Provider hooks ──────────────────────────────────────────────────────────

    @abc.abstractmethod
    async def _complete(
        self,
        *,
        system: str,
        messages: Sequence[LLMMessage],
        max_tokens: int,
        temperature: float | None = None,
    ) -> LLMResponse:
        """One text completion."""

    @abc.abstractmethod
    async def _complete_with_tools(
        self,
        *,
        system: str,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        max_tokens: int,
        temperature: float | None = None,
    ) -> LLMResult:
        """One tool-calling turn."""

    async def _complete_native_json(
        self,
        *,
        system: str,
        messages: Sequence[LLMMessage],
        schema: type[BaseModel],
        max_tokens: int,
    ) -> LLMResponse:
        """One completion constrained to `schema` by the provider's structured-output mode."""
        raise NotImplementedError

    @abc.abstractmethod
    async def aclose(self) -> None:
        """Release network resources held by the provider."""

    # ── Public API ──────────────────────────────────────────────────────────────

    async def complete(
        self,
        *,
        system: str,
        messages: Sequence[LLMMessage],
        max_tokens: int,
        temperature: float | None = None,
    ) -> LLMResponse:
        """
        Generate a reply to ``messages`` under the ``system`` prompt.

        ``max_tokens`` caps the generated output. ``temperature`` is a hint:
        providers whose models do not accept sampling parameters ignore it.
        """
        response = await self._complete(
            system=system, messages=messages, max_tokens=max_tokens, temperature=temperature
        )
        await self._record(response.model, response.usage)
        return response

    async def complete_text(
        self,
        *,
        system: str,
        prompt: str,
        max_tokens: int,
        temperature: float | None = None,
    ) -> str:
        """Single-turn convenience wrapper returning the stripped answer text."""
        response = await self.complete(
            system=system,
            messages=[LLMMessage(role="user", content=prompt)],
            max_tokens=max_tokens,
            temperature=temperature,
        )
        return response.text.strip()

    async def complete_with_tools(
        self,
        *,
        system: str,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        max_tokens: int = 4096,
        temperature: float | None = None,
    ) -> LLMResult:
        """One model turn that may call tools; the caller runs them and loops."""
        result = await self._complete_with_tools(
            system=system,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        await self._record(result.model, result.usage)
        return result

    async def complete_structured(
        self,
        *,
        system: str,
        prompt: str,
        schema: type[M],
        max_tokens: int = 4096,
        max_attempts: int = 3,
    ) -> M:
        """A validated `schema` instance, or LLMStructuredOutputError after `max_attempts`.

        Uses the provider's native structured-output mode when it has one. If that
        fails, or its output does not validate, it falls back to asking for JSON in
        the prompt and retrying with the validation errors.
        """
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        prompt_system = system + json_instructions(schema.model_json_schema())
        conversation: list[LLMMessage] = [LLMMessage(role="user", content=prompt)]
        native = self.supports_native_structured
        problem = "no attempt made"

        for _ in range(max_attempts):
            if native:
                try:
                    response = await self._complete_native_json(
                        system=system, messages=conversation, schema=schema, max_tokens=max_tokens
                    )
                    await self._record(response.model, response.usage)
                except (LLMProviderError, NotImplementedError) as exc:
                    logger.warning("%s native structured output failed: %s", self, exc)
                    problem, native = str(exc), False
                    continue
            else:
                response = await self.complete(
                    system=prompt_system,
                    messages=conversation,
                    max_tokens=max_tokens,
                    temperature=0.0,
                )
            try:
                return schema.model_validate_json(strip_code_fence(response.text))
            except ValidationError as exc:
                problem = str(exc)[:_MAX_ERROR_CHARS]
                native = False
                conversation = [
                    *conversation,
                    LLMMessage(role="assistant", content=response.text),
                    LLMMessage(
                        role="user",
                        content=(
                            f"That reply did not match the schema:\n{problem}\n"
                            "Reply again with only the corrected JSON object."
                        ),
                    ),
                ]

        raise LLMStructuredOutputError(
            self.provider_name,
            f"no valid {schema.__name__} after {max_attempts} attempts: {problem}",
        )

    async def __aenter__(self) -> BaseLLMProvider:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    def __repr__(self) -> str:
        return f"{type(self).__name__}(model={self.model!r})"
