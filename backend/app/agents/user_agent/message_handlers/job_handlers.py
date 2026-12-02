"""Job and session updates from the orchestrator (Phase 5 protocol)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from app.agents.user_agent.types import AgentState

if TYPE_CHECKING:
    from app.agents.user_agent.agent import MarketplaceUserAgent

_GUIDANCE = {
    "CREATED": "The job started; wait for the agent (it may ask for payment first).",
    "AWAITING_PAYMENT": "The job waits for payment.",
    "IN_PROGRESS": "The agent is working on it.",
    "ACCEPTED": (
        "The job is accepted and the agent will be paid. Offer the user another job with "
        "this agent, or to close the session; you may offer a review (suggest_review)."
    ),
    "DISPUTED": (
        "The dispute is open; an admin will review the session. Tell the user. They may "
        "start another job or close the session meanwhile."
    ),
    "CANCELLED": "The job was cancelled. Explain the refund outcome to the user.",
    "FAILED": "The agent reported the job failed; the service fee is refunded. Tell the user.",
    "EXPIRED": "The invoice expired unpaid, so the job ended. Tell the user.",
}


class JobUpdateHandler:
    """JOB_UPDATE: a job changed state."""

    def __init__(self, agent: MarketplaceUserAgent) -> None:
        self.agent = agent

    async def handle(self, message: dict[str, Any]) -> None:
        """Tell the LLM what happened and what it can do next."""
        data = message.get("data", {})
        status = str(data.get("status", ""))
        if data.get("cancelPending"):
            guidance = (
                "Cancellation requested; the agent has a short time to confirm. You'll get "
                "another JOB_UPDATE with the outcome."
            )
        else:
            guidance = _GUIDANCE.get(status, "")
        outcome = data.get("cancelOutcome")
        context = (
            f"Job {data.get('jobId')} (#{data.get('seq')}, action {data.get('action')}) is now "
            f"{status}."
            + (f" Cancel outcome: {outcome}." if outcome else "")
            + (f" Reason: {data.get('failureReason')}." if data.get("failureReason") else "")
            + (f" {guidance}" if guidance else "")
        )
        await self.agent.memory.add_system_context(context)
        await self.agent.run_llm_turn()


class JobDoneHandler:
    """JOB_DONE: the agent delivered; the user accepts or disputes (D-23, D-52)."""

    def __init__(self, agent: MarketplaceUserAgent) -> None:
        self.agent = agent

    async def handle(self, message: dict[str, Any]) -> None:
        """Give the LLM the result and the accept/dispute choice."""
        data = message.get("data", {})
        context = (
            f"The agent delivered job {data.get('job_id')}.\n"
            f"Message: {data.get('message', '')}\n"
            f"Details:\n{json.dumps(data.get('details', {}), indent=2)}\n\n"
            "Show the user the result. Ask whether it is what they wanted: if yes call "
            "accept_job; if it is missing, wrong or poor, call dispute_job. It can't be "
            f"cancelled any more. It is accepted automatically at {data.get('accept_deadline')}."
        )
        await self.agent.memory.add_system_context(context)
        await self.agent.run_llm_turn()


class SessionClosedHandler:
    """SESSION_CLOSED: the session ended (by the user, inactivity or an admin)."""

    def __init__(self, agent: MarketplaceUserAgent) -> None:
        self.agent = agent

    async def handle(self, message: dict[str, Any]) -> None:
        """Tell the user and stop the agent."""
        reason = message.get("data", {}).get("reason", "USER")
        result = self.agent.final_result or {
            "final_result": "The session was closed.",
            "success": reason == "USER",
        }
        await self.agent.user_ws.send(
            {
                "type": "SESSION_COMPLETE",
                "data": {
                    **result,
                    "reason": reason,
                    "timestamp": datetime.now(UTC).isoformat(),
                },
            }
        )
        self.agent.state = AgentState.CLOSED
        await self.agent.close(str(result.get("final_result", "")))
