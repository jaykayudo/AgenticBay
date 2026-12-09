from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from app.agents.user_agent.types import AgentState

if TYPE_CHECKING:
    from app.agents.user_agent.agent import MarketplaceUserAgent


def _price(pricing: dict[str, Any] | None) -> str:
    if not pricing:
        return "free"
    if pricing.get("model") == "QUOTED":
        return "quoted by the agent per job"
    return f"{pricing.get('amount')} {pricing.get('token', 'USDC')}"


def _funding(funding: dict[str, Any] | None) -> str:
    if not funding:
        return ""
    purpose = f" for {funding['purpose']}" if funding.get("purpose") else ""
    return (
        f"; funded: takes up to {funding.get('max_principal')} USDC of the user's money"
        f"{purpose} (principal)"
    )


def _actions(actions: list[dict[str, Any]]) -> str:
    """Each action with its arguments schema, for run_agent_action (its tool
    definition stays fixed for the session, so the schemas travel here)."""
    return "\n".join(
        f"  - {a.get('name')}: {a.get('description', '')}\n"
        f"    arguments schema: {json.dumps(a.get('input_schema') or {}, sort_keys=True)}"
        for a in actions
    )


class ConnectHandler:
    """Handles CONNECT: the service agent is connected."""

    def __init__(self, agent: MarketplaceUserAgent) -> None:
        self.agent = agent

    async def handle(self, message: dict[str, Any]) -> None:
        """Remember the agent's actions (they type run_agent_action) and tell the LLM."""
        data = message.get("data", {})
        capabilities: str = data.get("capabilities", "")
        agent_id: str = data.get("agent_id", "")
        self.agent.connected_actions = list(data.get("actions") or [])
        self.agent.state = AgentState.CONNECTED

        options = data.get("payment_options") or {}
        prices = "\n".join(
            f"  - {a.get('name')}: {_price(a.get('pricing'))}{_funding(a.get('funding'))}"
            for a in self.agent.connected_actions
        )
        funded = any(a.get("funding") for a in self.agent.connected_actions)
        chains = ", ".join(options.get("chains") or []) or "none"
        selected = options.get("selected")
        context = (
            f"Successfully connected to service agent (id={agent_id}).\n"
            f"Capability document:\n{capabilities}\n\n"
            f"Actions (call run_agent_action with one of these names):\n"
            f"{_actions(self.agent.connected_actions) or '  (none listed: use the capability document)'}\n\n"
            f"Prices:\n{prices or '  (none listed)'}\n"
            f"Payable on: {chains}"
            + (f" (the user chose {selected})" if selected else "")
            + "\n\nPick the action that does the user's request and call run_agent_action with "
            "arguments that match its schema."
            + (
                " A funded action needs the user's principal: ask how much they want to "
                "commit (within the limit) and put it in the arguments. The agent invoices it "
                "with its fee; the principal is sent to the agent as soon as it's paid, to "
                "spend on the job, and can't be refunded after that."
                if funded
                else ""
            )
            + (
                " The agent can be paid on several chains: ask the user which one and call "
                "choose_payment_chain before starting a paid action."
                if not selected and len(options.get("chains") or []) > 1
                else ""
            )
        )

        await self.agent.memory.add_system_context(context)
        await self.agent.run_llm_turn()
