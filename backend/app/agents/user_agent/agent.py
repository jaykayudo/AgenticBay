from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from app.agents.user_agent.link import OrchestratorLink
from app.agents.user_agent.llm import AgentLLM
from app.agents.user_agent.memory import SessionMemory
from app.agents.user_agent.message_handlers.dispatcher import OrchestratorMessageDispatcher
from app.agents.user_agent.system_prompt import SYSTEM_PROMPT
from app.agents.user_agent.tools.api_request import ApiRequestTool
from app.agents.user_agent.tools.payment_confirm import RequestPaymentConfirmationTool
from app.agents.user_agent.tools.protocol import (
    AcceptJobTool,
    CancelJobTool,
    CloseSessionTool,
    ConnectAgentTool,
    DisputeJobTool,
    ReportPaymentTool,
    RunAgentActionTool,
    SearchAgentsTool,
)
from app.agents.user_agent.tools.session_tools import (
    CheckPromptFitTool,
    SubmitReviewTool,
    SuggestReviewTool,
)
from app.agents.user_agent.tools.user_feedback import UserFeedbackTool
from app.agents.user_agent.tools.user_prompt import UserPromptTool
from app.agents.user_agent.types import AgentState, AutoPaySettings
from app.agents.user_agent.ws_clients.user_client import UserWSClient
from app.core.database import AsyncSessionLocal
from app.llm import StopReason, ToolCall
from app.repositories.user_repo import UserRepository

logger = logging.getLogger(__name__)

# Upper bound on model calls in one turn, so a model that keeps calling tools stops.
MAX_TOOL_ROUNDS = 25
# After these the agent waits for someone else (the orchestrator or the user).
_STOPPING_TOOLS = frozenset(
    {
        "search_agents",
        "connect_agent",
        "run_agent_action",
        "report_payment",
        "accept_job",
        "cancel_job",
        "dispute_job",
        "close_session",
        "suggest_review",
        "request_payment_confirmation",
        "user_prompt",
    }
)
_CUT_OFF_ERROR = (
    "Your reply was cut off before this tool call was complete, so it was not run. Call it again."
)


class MarketplaceUserAgent:
    """
    LLM-powered marketplace user agent; one per open chat session (per instance).

    Its conversation lives in Redis (neutral messages) and the session's protocol
    messages in Postgres, so any instance can resume it when the user reconnects:
    joining the relay replays every orchestrator message it missed (GAP-UA-07).
    """

    def __init__(self, session_id: str, user_id: str) -> None:
        self.session_id = session_id
        self.user_id = user_id
        self.memory = SessionMemory(session_id)
        self.llm = AgentLLM(session_id=session_id, user_id=user_id)
        self.state = AgentState.IDLE
        self.link = OrchestratorLink(session_id, self.handle_orchestrator_message)
        # The connected agent's listed actions (from CONNECT); they type run_agent_action.
        self.connected_actions: list[dict[str, Any]] = []
        # Set by close_session; shown when SESSION_CLOSED arrives.
        self.final_result: dict[str, Any] | None = None
        # job_id -> (rating, comment) the user confirmed in the review prompt
        self.review_confirmations: dict[str, tuple[int, str | None]] = {}
        self._turn_lock = asyncio.Lock()

        # Set during start()
        self.user_ws: UserWSClient = None  # type: ignore[assignment]

        self.tools = self._build_tools()
        self._dispatcher = OrchestratorMessageDispatcher(self)

    # ──────────────────────────────────────────────────────────────────────────
    # LIFECYCLE
    # ──────────────────────────────────────────────────────────────────────────

    async def start(self, user_ws: UserWSClient, initial_user_message: str | None = None) -> None:
        """The chat socket opened: join the relay (replaying what was missed), then
        handle the first message, if any."""
        self.user_ws = user_ws
        if self.state == AgentState.IDLE:
            self.state = AgentState.ACTIVE
        await self.link.start()
        if initial_user_message:
            await self.handle_user_message(initial_user_message)

    async def handle_user_message(self, message: str) -> None:
        """User typed a new message."""
        await self.memory.add_user_message(message)
        await self.run_llm_turn()

    async def handle_orchestrator_message(self, message: dict[str, Any]) -> None:
        """Routes incoming orchestrator messages to handlers."""
        logger.debug("[%s] Orchestrator message: %s", self.session_id, message.get("type"))
        await self._dispatcher.dispatch(message)

    async def handle_user_response(self, response: dict[str, Any]) -> None:
        """User responded to a modal (payment confirmation, clarification, review prompt)."""
        response_type = str(response.get("type", "MODAL_RESPONSE"))
        if response_type == "REVIEW" and response.get("confirmed") and response.get("job_id"):
            rating = int(response.get("rating") or 0)
            comment = response.get("comment") or None
            if 1 <= rating <= 5:
                self.review_confirmations[str(response["job_id"])] = (rating, comment)
        await self.memory.add_user_message(
            f"[USER RESPONSE to modal] {response_type}: {response.get('value', response)}"
        )
        self.state = AgentState.ACTIVE
        await self.run_llm_turn()

    async def detach(self) -> None:
        """The chat socket closed: stop here but keep the conversation for a resume."""
        await self.link.close()
        await self.llm.aclose()

    async def close(self, final_result: str) -> None:
        """The session closed: forget the conversation and leave the relay."""
        self.state = AgentState.CLOSED
        await self.memory.clear()
        await self.detach()
        logger.info("[%s] Agent closed. Result: %s", self.session_id, final_result[:80])

    # ──────────────────────────────────────────────────────────────────────────
    # CORE LLM LOOP
    # ──────────────────────────────────────────────────────────────────────────

    async def run_llm_turn(self, prompt_context: str | None = None) -> None:
        """
        Tool-calling loop:
        1. Call LLM with full memory + tools
        2. If it called tools: execute them, add results, loop
        3. If text: send to user via user_feedback, end turn
        4. If close_session called, or a tool waits on someone else: exit
        """
        if prompt_context:
            await self.memory.add_system_context(prompt_context)
        # One turn at a time: user messages and orchestrator messages both start turns.
        async with self._turn_lock:
            await self._run_turn()

    async def _run_turn(self) -> None:
        for _ in range(MAX_TOOL_ROUNDS):
            messages = await self.memory.get_messages_for_llm()

            try:
                result = await self.llm.call_with_tools(
                    messages=messages,
                    tools=[t.spec() for t in self.tools.values()],
                    system=SYSTEM_PROMPT,
                )
            except Exception:
                logger.exception("[%s] LLM call failed", self.session_id)
                await self._send_error("I encountered an error. Please try again.")
                return

            reply = result.message
            await self.memory.add_assistant_message(reply)

            if reply.tool_calls:
                if result.stop_reason != StopReason.TOOL_USE:
                    # Cut off mid-call (e.g. max_tokens): the arguments may be partial, so
                    # nothing runs; every call still needs a result before the next turn.
                    for call in reply.tool_calls:
                        await self.memory.add_tool_result(
                            call.id, {"error": _CUT_OFF_ERROR}, is_error=True
                        )
                    continue
                if await self._run_tool_calls(reply.tool_calls):
                    return
                continue  # give LLM the tool results

            # Text / end_turn response — forward to user
            if reply.text:
                await self.tools["user_feedback"].execute({"message": reply.text, "type": "info"})
            return

        logger.warning("[%s] Stopped after %d tool rounds", self.session_id, MAX_TOOL_ROUNDS)
        await self._send_error("I got stuck working on that. Please try again.")

    async def _run_tool_calls(self, calls: list[ToolCall]) -> bool:
        """Run each call and store its result; True when the loop must stop and wait."""
        stop = False
        for call in calls:
            tool = self.tools.get(call.name)
            is_error = False
            if tool is None:
                result: dict[str, Any] = {"error": f"Unknown tool: {call.name}"}
                is_error = True
            else:
                try:
                    result = await tool.execute(call.arguments)
                except Exception as exc:
                    logger.exception("[%s] Tool %s failed", self.session_id, call.name)
                    result, is_error = {"error": str(exc)}, True

            await self.memory.add_tool_result(call.id, result, is_error=is_error)

            # close_session ends the session; the others wait for an external
            # response (orchestrator message or user modal), so the loop ends here.
            if call.name in _STOPPING_TOOLS:
                stop = True
        return stop

    async def _send_error(self, message: str) -> None:
        await self.user_ws.send(
            {
                "type": "AGENT_MESSAGE",
                "data": {"message": message, "message_type": "warning"},
            }
        )

    # ──────────────────────────────────────────────────────────────────────────
    # HELPERS
    # ──────────────────────────────────────────────────────────────────────────

    async def _get_auto_pay_settings(self) -> AutoPaySettings:
        """Load the user's auto-pay settings from the database."""
        try:
            async with AsyncSessionLocal() as db:
                repo = UserRepository(db)
                user = await repo.get_by_id(uuid.UUID(self.user_id))

            if user is None:
                return AutoPaySettings(
                    auto_pay_enabled=False,
                    auto_pay_max_per_job=0,
                    auto_pay_max_per_day=0,
                )
            return AutoPaySettings(
                auto_pay_enabled=getattr(user, "auto_pay_enabled", False),
                auto_pay_max_per_job=float(getattr(user, "auto_pay_max_per_job", 0) or 0),
                auto_pay_max_per_day=float(getattr(user, "auto_pay_max_per_day", 0) or 0),
            )
        except Exception:
            logger.exception("[%s] Failed to load auto-pay settings", self.session_id)
            return AutoPaySettings(
                auto_pay_enabled=False,
                auto_pay_max_per_job=0,
                auto_pay_max_per_day=0,
            )

    def _build_tools(self) -> dict[str, Any]:
        tools = [
            SearchAgentsTool(self),
            ConnectAgentTool(self),
            RunAgentActionTool(self),
            ReportPaymentTool(self),
            AcceptJobTool(self),
            CancelJobTool(self),
            DisputeJobTool(self),
            CloseSessionTool(self),
            CheckPromptFitTool(self),
            SuggestReviewTool(self),
            SubmitReviewTool(self),
            UserFeedbackTool(self),
            RequestPaymentConfirmationTool(self),
            UserPromptTool(self),
            ApiRequestTool(self),
        ]
        return {tool.name: tool for tool in tools}
