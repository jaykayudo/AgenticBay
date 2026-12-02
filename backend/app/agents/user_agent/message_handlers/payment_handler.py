"""Payment messages from the orchestrator (protocol v2).

The user pays from their platform wallet (the `pay_invoice` tool; the platform
enforces their limits) or from their own wallet. Each handler forwards a card to the chat so the web app can
show the invoice, and tells the LLM what happened. Payment is confirmed by the
orchestrator when the deposit arrives on chain; nobody reports it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.agents.user_agent.types import AgentState

if TYPE_CHECKING:
    from app.agents.user_agent.agent import MarketplaceUserAgent


class _Handler:
    def __init__(self, agent: MarketplaceUserAgent) -> None:
        self.agent = agent

    async def _forward(self, message: dict[str, Any]) -> None:
        await self.agent.user_ws.send(
            {"type": message.get("type"), "data": message.get("data", {})}
        )

    async def _tell(self, context: str) -> None:
        await self.agent.memory.add_system_context(context)
        await self.agent.run_llm_turn()


class PaymentRequiredHandler(_Handler):
    """PAYMENT_REQUIRED: the agent asked for payment; an invoice exists."""

    async def handle(self, message: dict[str, Any]) -> None:
        """Show the invoice to the user and tell the LLM how payment works."""
        data = message.get("data", {})
        await self._forward(message)
        self.agent.state = AgentState.AWAITING_USER
        target = data.get("deposit_target") or {}
        ref = f" with memo/reference {target['to_ref']}" if target.get("to_ref") else ""
        principal = data.get("principal")
        funded = (
            f"  Principal: {principal} {data.get('token')} of it goes to the agent to spend on "
            "the job as soon as it's paid (not refundable after that); the service fee stays "
            "in escrow until the user accepts.\n"
            if principal and principal not in ("0", "0.0")
            else ""
        )
        await self._tell(
            "The service agent asked for payment; an invoice was issued and shown to the user:\n"
            f"  Invoice: {data.get('invoice_id')} (job {data.get('job_id')})\n"
            f"  Amount: {data.get('total')} {data.get('token')} on {data.get('chain')}"
            f" (network fee included: {data.get('network_fee')})\n"
            f"  Pay to: {target.get('address')}{ref}\n"
            f"  Expires: {data.get('expires_at')}\n"
            f"  What it's for: {data.get('description') or '-'}\n{funded}\n"
            "If the user wants it paid from their platform wallet, call pay_invoice with the "
            "invoice id (the platform applies their limits and asks them to confirm when "
            "needed). Otherwise tell them the amount and that they pay it from their own "
            f"wallet to that address on {data.get('chain')}"
            f"{' including the reference' if ref else ''}. Payment is confirmed automatically "
            "once it arrives; you don't report it. If they pay part of it, they'll be told "
            "what's left."
        )


class PaymentConfirmedHandler(_Handler):
    """PAYMENT_CONFIRMED: the invoice is paid; the agent starts work."""

    async def handle(self, message: dict[str, Any]) -> None:
        """Tell the user the payment arrived."""
        data = message.get("data", {})
        await self._forward(message)
        self.agent.state = AgentState.ACTIVE
        await self._tell(
            f"The payment for invoice {data.get('invoice_id')} arrived (job {data.get('job_id')}). "
            "The service agent now starts the work. Tell the user and wait for the result."
        )


class InvoicePartiallyPaidHandler(_Handler):
    """INVOICE_PARTIALLY_PAID: part of the invoice arrived."""

    async def handle(self, message: dict[str, Any]) -> None:
        """Tell the user how much is still due."""
        data = message.get("data", {})
        await self._forward(message)
        until = f" (it stays payable until {data['expires_at']})" if data.get("expires_at") else ""
        await self._tell(
            f"Part of invoice {data.get('invoice_id')} arrived: {data.get('received')} "
            f"{data.get('token')}. {data.get('remaining')} {data.get('token')} is still due, to "
            f"the same address and reference{until}. Tell the user to complete the payment "
            "to proceed."
        )


class InvoiceUpdateHandler(_Handler):
    """INVOICE_UPDATE: the invoice card's new state; shown, no model turn."""

    async def handle(self, message: dict[str, Any]) -> None:
        """Forward to the chat; INVOICE_PARTIALLY_PAID or PAYMENT_CONFIRMED explain it."""
        await self._forward(message)


class PrincipalReleasedHandler(_Handler):
    """PRINCIPAL_RELEASED: a funded job's principal reached the agent; shown, no model turn."""

    async def handle(self, message: dict[str, Any]) -> None:
        """Forward to the chat (the job timeline shows it; the user is notified too)."""
        await self._forward(message)


class InvoiceExpiredHandler(_Handler):
    """INVOICE_EXPIRED: the invoice wasn't paid in time."""

    async def handle(self, message: dict[str, Any]) -> None:
        """Tell the user the invoice expired (anything that arrived is refunded)."""
        data = message.get("data", {})
        await self._forward(message)
        self.agent.state = AgentState.ACTIVE
        await self._tell(
            f"Invoice {data.get('invoice_id')} expired before it was paid in full, so the job "
            "ended. Anything that arrived is refunded. Tell the user; they may start the job "
            "again."
        )


class PaymentChainRequiredHandler(_Handler):
    """PAYMENT_CHAIN_REQUIRED: the agent wants payment but no chain is chosen yet."""

    async def handle(self, message: dict[str, Any]) -> None:
        """Ask the user which chain to pay on."""
        data = message.get("data", {})
        await self._forward(message)
        chains = ", ".join(data.get("chains") or [])
        await self._tell(
            f"The agent asked for payment, but the user hasn't chosen a chain to pay on. "
            f"Options: {chains}. Ask the user which one (they need a wallet with USDC there), "
            "then call choose_payment_chain. Then ask the agent to continue with "
            "run_agent_action if it doesn't on its own."
        )
