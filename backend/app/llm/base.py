"""
Provider-neutral interface for text-generation LLMs.

Every concrete provider (Anthropic, Ollama, DeepSeek, ...) subclasses
``BaseLLMProvider`` and implements ``complete`` and ``aclose``. Callers only
ever talk to this interface, so the provider can be swapped through config
without touching business logic.
"""

from __future__ import annotations

import abc
from collections.abc import Sequence
from dataclasses import dataclass, field
from types import TracebackType
from typing import ClassVar, Literal

Role = Literal["user", "assistant"]


@dataclass(frozen=True)
class LLMMessage:
    """One conversation turn. The system prompt is passed separately."""

    role: Role
    content: str


@dataclass(frozen=True)
class LLMUsage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class LLMResponse:
    """Normalised result of a completion, whatever provider produced it."""

    text: str
    model: str
    stop_reason: str | None = None
    usage: LLMUsage = field(default_factory=LLMUsage)


class LLMProviderError(RuntimeError):
    """Raised when a provider call fails or returns no usable text."""

    def __init__(self, provider: str, message: str) -> None:
        super().__init__(f"[{provider}] {message}")
        self.provider = provider


class BaseLLMProvider(abc.ABC):
    """
    Contract every LLM provider must implement.

    Implementations must:
      * translate ``system`` + ``messages`` into the provider's request format,
      * return the model's answer text (never reasoning/thinking output) in
        ``LLMResponse.text``,
      * raise ``LLMProviderError`` for transport errors, API errors, refusals
        and responses that contain no text, so callers handle one error type.
    """

    #: Short identifier used in config (``LLM_PROVIDER``) and error messages.
    provider_name: ClassVar[str]

    def __init__(self, model: str) -> None:
        if not model:
            raise ValueError(f"{type(self).__name__} requires a model name")
        self.model = model

    @abc.abstractmethod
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

    @abc.abstractmethod
    async def aclose(self) -> None:
        """Release network resources held by the provider."""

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
