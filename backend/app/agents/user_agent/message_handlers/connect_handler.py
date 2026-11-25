from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.agents.user_agent.types import AgentState

if TYPE_CHECKING:
    from app.agents.user_agent.agent import MarketplaceUserAgent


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

        context = (
            f"Successfully connected to service agent (id={agent_id}).\n"
            f"Capability document:\n{capabilities}\n\n"
            "Pick the action that does the user's request and call run_agent_action with "
            "arguments that match its schema."
        )

        await self.agent.memory.add_system_context(context)
        await self.agent.run_llm_turn()
