"""Forms the service agent asks for mid-job (FE-06, D-71)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from app.sessions.feed import is_secret

if TYPE_CHECKING:
    from app.agents.user_agent.agent import MarketplaceUserAgent


def _fields(schema: dict[str, Any]) -> str:
    lines = []
    required = set(schema.get("required") or [])
    for name, prop in (schema.get("properties") or {}).items():
        secret = " (SECRET: never fill it; the user types it)" if is_secret(schema, name) else ""
        need = "required" if name in required else "optional"
        lines.append(
            f"- {name} ({prop.get('type')}, {need}): {prop.get('title') or ''} {prop.get('description') or ''}{secret}"
        )
    return "\n".join(lines)


class InputRequiredHandler:
    """INPUT_REQUIRED: the agent needs details; fill what you know, the user does the rest."""

    def __init__(self, agent: MarketplaceUserAgent) -> None:
        self.agent = agent

    async def handle(self, message: dict[str, Any]) -> None:
        """Give the LLM the form and how to answer it."""
        data = message.get("data") or {}
        schema = data.get("fields") or {}
        context = (
            f"The service agent needs details for the job (request_id {data.get('request_id')}):\n"
            f"{data.get('message')}\n\nFields:\n{_fields(schema)}\n\n"
            "Call provide_input with the values you know from the conversation. Set complete=true "
            "only if you're sure of every required field and none is secret; otherwise the user "
            "sees a form with your values filled in and completes it. Don't guess."
        )
        await self.agent.memory.add_system_context(context)
        await self.agent.run_llm_turn()


class InputAnsweredHandler:
    """INPUT_ANSWERED: the form was sent (by the user or by you); the job continues."""

    def __init__(self, agent: MarketplaceUserAgent) -> None:
        self.agent = agent

    async def handle(self, message: dict[str, Any]) -> None:
        """Remember it; nothing to say."""
        data = message.get("data") or {}
        by = "the user" if data.get("answered_by") == "USER" else "you"
        await self.agent.memory.add_system_context(
            f"The details for request {data.get('request_id')} were sent to the agent by {by}. "
            "The job continues; wait for its progress or result."
        )


class InputCancelledHandler:
    """INPUT_CANCELLED: the job ended before the form was answered."""

    def __init__(self, agent: MarketplaceUserAgent) -> None:
        self.agent = agent

    async def handle(self, message: dict[str, Any]) -> None:
        """Remember it."""
        data = message.get("data") or {}
        await self.agent.memory.add_system_context(
            f"The form {data.get('request_id')} is no longer needed: {json.dumps(data.get('reason'))}."
        )


class InputPrefilledHandler:
    """INPUT_PREFILLED: your values were stored for the user to check and complete.

    Tells the user, in one line and without an LLM turn, what the form still needs:
    otherwise the job just waits with no word on why."""

    def __init__(self, agent: MarketplaceUserAgent) -> None:
        self.agent = agent

    async def handle(self, message: dict[str, Any]) -> None:
        """Post what's left on the form, and remember it."""
        data = message.get("data") or {}
        text = prefill_notice(data)
        await self.agent.memory.add_system_context(
            f"Form {data.get('request_id')} is waiting for the user: {text}"
        )
        await self.agent.tools["user_feedback"].execute({"message": text, "type": "info"})


def prefill_notice(data: dict[str, Any]) -> str:
    """One sentence on what a prefilled form still needs from the user."""
    errors = data.get("errors") or {}
    needs = [f"{field}: {problem}" for field, problem in errors.items()]
    missing = data.get("missing") or []
    if missing:
        needs.append("fill in " + ", ".join(missing))
    secret = data.get("secret_fields") or []
    if secret:
        needs.append(
            "only you can enter " + ", ".join(secret) + " (optional fields can stay empty)"
        )
    if not needs:
        return "I've filled in the agent's form; please check it and send it."
    return (
        "I've filled in what I could on the agent's form; please check it and send it ("
        + "; ".join(needs)
        + ")."
    )
