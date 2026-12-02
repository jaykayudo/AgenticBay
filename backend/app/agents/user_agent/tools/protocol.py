"""Typed tools for the orchestrator protocol (entry 12, GAP-LLM-02 part).

One tool per action, with a strict input schema; the backend builds the protocol
message, so the model never has to know message shapes. Replies arrive later as
[SYSTEM CONTEXT].
"""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from app.agents.user_agent.tools.base import Tool
from app.agents.user_agent.types import AgentState
from app.llm import ToolSpec

_SENT = "Sent. The orchestrator's answer arrives as [SYSTEM CONTEXT] on the next turn."


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


class _ProtocolTool(Tool):
    message_type: str
    next_state: AgentState | None = None

    def build(self, input: dict[str, Any]) -> dict[str, Any]:
        """The protocol message's data from the tool input."""
        return dict(input)

    async def execute(self, input: dict[str, Any]) -> dict[str, Any]:
        """Send the protocol message."""
        data = self.build(input)
        if self.next_state is not None:
            self.agent.state = self.next_state
        await self.agent.link.send({"type": self.message_type, "data": data})
        return {"status": "sent", "message": _SENT}


class SearchAgentsTool(_ProtocolTool):
    """Find service agents for the user's request."""

    name = "search_agents"
    message_type = "SEARCH_AGENT"
    next_state = AgentState.SEARCHING
    description = (
        "Search the marketplace for service agents that can do the user's request. "
        "Pass the user's request in natural language. Only before an agent is connected."
    )
    input_schema = _object({"query": {"type": "string", "minLength": 1}}, ["query"])

    def build(self, input: dict[str, Any]) -> dict[str, Any]:
        """SEARCH_AGENT carries the query as `message`."""
        return {"message": input["query"]}


class ConnectAgentTool(_ProtocolTool):
    """Connect the session to one agent (once per session)."""

    name = "connect_agent"
    message_type = "CONNECT_AGENT"
    next_state = AgentState.CONNECTING
    description = (
        "Connect this session to one service agent from the search results. A session has "
        "one agent for good; for another agent the user needs a new session."
    )
    input_schema = _object({"agent_id": {"type": "string"}}, ["agent_id"])


class RunAgentActionTool(Tool):
    """Run one of the connected agent's actions (starts a job, or a follow-up command)."""

    name = "run_agent_action"
    description = (
        "Run one of the connected agent's actions with its arguments. The first call "
        "starts a job; while that job is in progress further calls send follow-up "
        "commands. A new job can only start after the previous one is accepted, "
        "disputed, cancelled or failed."
    )

    @property
    def input_schema(self) -> dict[str, Any]:  # type: ignore[override]
        """Built from the connected agent's listed actions."""
        actions = self.agent.connected_actions
        names = [a["name"] for a in actions]
        action: dict[str, Any] = {"type": "string"}
        if names:
            action["enum"] = names
        return _object({"action": action, "arguments": {"type": "object"}}, ["action", "arguments"])

    def spec(self) -> ToolSpec:
        """The tool definition, listing each action's argument schema."""
        lines = [self.description]
        for a in self.agent.connected_actions:
            lines.append(
                f"- {a['name']}: {a.get('description', '')} "
                f"arguments schema: {a.get('input_schema') or {}}"
            )
        if not self.agent.connected_actions:
            lines.append("Use the command names and arguments from the capability document.")
        return ToolSpec(
            name=self.name, description="\n".join(lines), input_schema=self.input_schema
        )

    async def execute(self, input: dict[str, Any]) -> dict[str, Any]:
        """Validate the arguments against the action's schema, then send SERVICE_AGENT."""
        action = str(input.get("action", ""))
        arguments = input.get("arguments") or {}
        listed = {a["name"]: a for a in self.agent.connected_actions}
        if listed:
            if action not in listed:
                return {"error": f"Unknown action {action!r}; choose one of {sorted(listed)}."}
            schema = listed[action].get("input_schema") or {}
            if schema:
                try:
                    errors = sorted(
                        Draft202012Validator(schema).iter_errors(arguments), key=lambda e: e.path
                    )
                except SchemaError:
                    errors = []
                if errors:
                    return {
                        "error": "Arguments don't match the action's schema: "
                        + "; ".join(e.message for e in errors[:5])
                    }
        await self.agent.link.send(
            {"type": "SERVICE_AGENT", "data": {"command": action, "arguments": arguments}}
        )
        self.agent.state = AgentState.ACTIVE
        return {"status": "sent", "message": _SENT}


class AcceptJobTool(_ProtocolTool):
    """Accept a delivered job."""

    name = "accept_job"
    message_type = "ACCEPT"
    description = (
        "Accept a delivered job: the agent is paid now. Only when the user is satisfied "
        "with the result (ask if unsure). Without action it is accepted automatically at "
        "its deadline."
    )
    input_schema = _object({"job_id": {"type": "string"}}, ["job_id"])


class CancelJobTool(_ProtocolTool):
    """Cancel a job that isn't delivered yet."""

    name = "cancel_job"
    message_type = "CANCEL"
    description = (
        "Cancel a job that is not delivered yet, when the user asks to. Before work starts "
        "everything is refunded; while the agent works, the service fee is refunded only "
        "if the agent confirms. A delivered job can't be cancelled: accept or dispute it."
    )
    input_schema = _object(
        {
            "job_id": {"type": "string"},
            "reason": {"type": "string", "maxLength": 500, "description": "The user's reason"},
        },
        ["job_id"],
    )


class DisputeJobTool(_ProtocolTool):
    """Dispute a delivered job."""

    name = "dispute_job"
    message_type = "DISPUTE"
    description = (
        "Open a dispute on a delivered job when the user says the result is missing, wrong "
        "or poor. Only inside the acceptance window. An admin reviews the whole session and "
        "decides; the agent's payment waits until then."
    )
    input_schema = _object(
        {
            "job_id": {"type": "string"},
            "reason": {
                "type": "string",
                "enum": ["NOT_DELIVERED", "WRONG_RESULT", "POOR_QUALITY", "OTHER"],
            },
            "description": {"type": "string", "minLength": 1},
        },
        ["job_id", "reason", "description"],
    )


class CloseSessionTool(_ProtocolTool):
    """Close the session (never pays anyone)."""

    name = "close_session"
    message_type = "CLOSE"
    next_state = AgentState.CLOSING
    description = (
        "Close the session when the user is done. Only possible when no job is open "
        "(accept, dispute or cancel it first). Closing never pays the agent; payment "
        "follows acceptance."
    )
    input_schema = _object(
        {
            "final_result": {"type": "string", "description": "Summary for the user"},
            "success": {"type": "boolean"},
        },
        ["final_result", "success"],
    )

    def build(self, input: dict[str, Any]) -> dict[str, Any]:
        """CLOSE carries no data; the summary is shown once the session closes."""
        self.agent.final_result = {
            "final_result": input["final_result"],
            "success": bool(input["success"]),
        }
        return {}


class ProvideInputTool(Tool):
    """Fill an agent's form (INPUT_REQUIRED) with what the conversation says (FE-06)."""

    name = "provide_input"
    description = (
        "Answer a service agent's INPUT_REQUIRED form with values you know from the "
        "conversation. Never fill secret fields (passwords, keys): the user types those. "
        "complete=true sends the answer at once and only works when every required field "
        "is filled and none is secret; otherwise your values are shown to the user, who "
        "checks and completes the form."
    )
    input_schema = _object(
        {
            "request_id": {"type": "string", "minLength": 1},
            "values": {"type": "object"},
            "complete": {"type": "boolean"},
        },
        ["request_id", "values"],
    )

    async def execute(self, input: dict[str, Any]) -> dict[str, Any]:
        """Send PROVIDE_INPUT (secret fields are refused here and by the orchestrator)."""
        values = input.get("values") or {}
        if not isinstance(values, dict):
            return {"error": "values must be an object of field names to values."}
        secret_words = ("password", "secret", "token", "api_key", "apikey")
        risky = [k for k in values if any(w in k.lower() for w in secret_words)]
        if risky:
            return {"error": f"Don't fill secret fields ({', '.join(risky)}); the user types them."}
        await self.agent.link.send(
            {
                "type": "PROVIDE_INPUT",
                "data": {
                    "request_id": input["request_id"],
                    "values": values,
                    "final": bool(input.get("complete")),
                },
            }
        )
        return {"status": "sent", "message": _SENT}
