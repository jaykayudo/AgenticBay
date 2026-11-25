"""Provider-neutral conversation and tool-calling types (D-28).

Callers build conversations from these and every provider translates them to its
own wire format at call time, so stored history (the user agent's Redis memory)
never depends on which provider wrote it.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class StopReason:
    """Why the model stopped, normalised across providers."""

    END_TURN = "end_turn"
    TOOL_USE = "tool_use"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"
    OTHER = "other"


class LLMUsage(BaseModel):
    """Tokens one call consumed."""

    model_config = ConfigDict(frozen=True)

    input_tokens: int = 0
    output_tokens: int = 0


class ToolCall(BaseModel):
    """One tool invocation the model asked for."""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolSpec(BaseModel):
    """A tool the model may call: name, description and JSON schema of its input."""

    name: str
    description: str
    input_schema: dict[str, Any]


class UserMsg(BaseModel):
    """A user turn (also used for system context injected into the conversation)."""

    role: Literal["user"] = "user"
    text: str


class AssistantMsg(BaseModel):
    """A model turn: optional text plus any tool calls.

    `provider_data` carries the provider's raw reply when it must be replayed
    verbatim on the next call (Anthropic thinking blocks, for example). Only the
    provider named in it reads it; every other provider rebuilds the turn from
    `text` and `tool_calls`.
    """

    role: Literal["assistant"] = "assistant"
    text: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    provider_data: dict[str, Any] | None = None


class ToolResultMsg(BaseModel):
    """The result of one tool call, sent back to the model."""

    role: Literal["tool"] = "tool"
    tool_call_id: str
    content: str
    is_error: bool = False


ChatMessage = Annotated[UserMsg | AssistantMsg | ToolResultMsg, Field(discriminator="role")]
CHAT_MESSAGES: TypeAdapter[list[ChatMessage]] = TypeAdapter(list[ChatMessage])


class LLMResult(BaseModel):
    """One tool-calling turn: the assistant message, why it stopped, and usage."""

    message: AssistantMsg
    stop_reason: str
    usage: LLMUsage = Field(default_factory=LLMUsage)
    model: str = ""
