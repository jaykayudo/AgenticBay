"""
Shared test fixtures for the marketplace user agent.

Fakes:
  - FakeUserWS       — captures outbound messages to the frontend
  - FakeOrchestratorWS — captures outbound messages to the orchestrator
  - FakeMemory       — in-memory (no Redis) conversation history
  - FakeAgentLLM     — returns a scripted sequence of LLM responses
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from app.agents.user_agent.agent import MarketplaceUserAgent
from app.agents.user_agent.types import AutoPaySettings
from app.llm import (
    AssistantMsg,
    ChatMessage,
    LLMResult,
    StopReason,
    ToolCall,
    ToolResultMsg,
    UserMsg,
)

# ── WebSocket fakes ──────────────────────────────────────────────────────────


class FakeUserWS:
    """Captures messages sent to the frontend."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    async def send(self, payload: dict[str, Any]) -> None:
        self.messages.append(payload)

    async def close(self) -> None:
        pass

    def of_type(self, msg_type: str) -> list[dict[str, Any]]:
        return [m for m in self.messages if m.get("type") == msg_type]


class FakeLink:
    """Stands in for the in-process orchestrator link: records what the agent sends.

    CLOSE is answered with SESSION_CLOSED, as the orchestrator does for a closable session.
    """

    def __init__(self, agent: Any = None) -> None:
        self.agent = agent
        self.sent: list[dict[str, Any]] = []

    async def start(self) -> None:
        pass

    async def send(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)
        if payload.get("type") == "CLOSE" and self.agent is not None:
            await self.agent.handle_orchestrator_message(
                {"type": "SESSION_CLOSED", "data": {"reason": "USER"}}
            )

    async def close(self) -> None:
        pass


# Kept for older test modules
FakeOrchestratorWS = FakeLink


# ── Memory fake ───────────────────────────────────────────────────────────────


class FakeMemory:
    """In-memory conversation store with neutral messages — no Redis."""

    def __init__(self) -> None:
        self._messages: list[ChatMessage] = []

    async def add_user_message(self, content: str) -> None:
        self._messages.append(UserMsg(text=content))

    async def add_assistant_message(self, message: AssistantMsg) -> None:
        self._messages.append(message)

    async def add_tool_result(
        self, tool_call_id: str, result: dict[str, Any], *, is_error: bool = False
    ) -> None:
        self._messages.append(
            ToolResultMsg(tool_call_id=tool_call_id, content=json.dumps(result), is_error=is_error)
        )

    async def add_system_context(self, context: str) -> None:
        self._messages.append(UserMsg(text=f"[SYSTEM CONTEXT] {context}"))

    async def get_messages_for_llm(self) -> list[ChatMessage]:
        return list(self._messages)

    async def clear(self) -> None:
        self._messages.clear()


def user_texts(messages: list[ChatMessage]) -> list[str]:
    """The text of every user turn (including injected system context)."""
    return [m.text for m in messages if isinstance(m, UserMsg)]


def tool_results(messages: list[ChatMessage]) -> list[ToolResultMsg]:
    """Every stored tool result."""
    return [m for m in messages if isinstance(m, ToolResultMsg)]


# ── LLM fake ─────────────────────────────────────────────────────────────────


def _tool_use_block(name: str, input: dict[str, Any], tool_id: str = "tu_1") -> ToolCall:
    return ToolCall(id=tool_id, name=name, arguments=input)


_TYPED = {
    "SEARCH_AGENT": ("search_agents", lambda d: {"query": d.get("message", "")}),
    "CONNECT_AGENT": ("connect_agent", lambda d: {"agent_id": d["agent_id"]}),
    "SERVICE_AGENT": (
        "run_agent_action",
        lambda d: {"action": d["command"], "arguments": d.get("arguments", {})},
    ),
    "PAYMENT_SUCCESSFUL": ("report_payment", lambda d: {"invoice_id": d["invoice_id"]}),
    "ACCEPT": ("accept_job", lambda d: {"job_id": d["job_id"]}),
    "CANCEL": ("cancel_job", lambda d: {"job_id": d["job_id"]}),
}


def _orch(input: dict[str, Any], tool_id: str = "tu_1") -> ToolCall:
    """The typed tool call for a protocol message ({"message_type", "data"})."""
    name, build = _TYPED[input["message_type"]]
    return ToolCall(id=tool_id, name=name, arguments=build(input.get("data", {})))


def _text_block(text: str) -> str:
    return text


def _llm_response(
    blocks: list[ToolCall | str], stop_reason: str = StopReason.TOOL_USE
) -> LLMResult:
    text = "".join(b for b in blocks if isinstance(b, str))
    calls = [b for b in blocks if isinstance(b, ToolCall)]
    return LLMResult(
        message=AssistantMsg(text=text or None, tool_calls=calls), stop_reason=stop_reason
    )


class ScriptedLLM:
    """Returns a pre-programmed sequence of LLM results."""

    def __init__(self, responses: list[LLMResult]) -> None:
        self._responses = list(responses)
        self._idx = 0

    async def call_with_tools(self, *, messages, tools, system, max_tokens=4096) -> LLMResult:  # type: ignore[no-untyped-def]
        if self._idx >= len(self._responses):
            # Safety fallback: return an empty end_turn so the loop exits cleanly
            return _llm_response([], stop_reason=StopReason.END_TURN)
        resp = self._responses[self._idx]
        self._idx += 1
        return resp

    async def aclose(self) -> None:
        pass


# ── Agent builder ─────────────────────────────────────────────────────────────


def build_agent(
    llm_responses: list[LLMResult],
    auto_pay: AutoPaySettings | None = None,
) -> tuple[MarketplaceUserAgent, FakeUserWS, FakeLink]:
    """Build a fully wired agent with fakes instead of real I/O."""
    agent = MarketplaceUserAgent(session_id=str(uuid.uuid4()), user_id=str(uuid.uuid4()))

    # Swap in fakes
    fake_user_ws = FakeUserWS()
    fake_orch_ws = FakeLink(agent)

    agent.user_ws = fake_user_ws  # type: ignore[assignment]
    agent.memory = FakeMemory()  # type: ignore[assignment]
    agent.llm = ScriptedLLM(llm_responses)  # type: ignore[assignment]
    agent.link = fake_orch_ws  # type: ignore[assignment]

    _auto_pay = auto_pay or AutoPaySettings(
        auto_pay_enabled=False,
        auto_pay_max_per_job=0,
        auto_pay_max_per_day=0,
    )

    # Patch the DB call used by payment_handler
    async def _fake_get_auto_pay() -> AutoPaySettings:
        return _auto_pay

    agent._get_auto_pay_settings = _fake_get_auto_pay  # type: ignore[method-assign]

    # Re-build tools so they reference the updated agent
    agent.tools = agent._build_tools()

    return agent, fake_user_ws, fake_orch_ws
