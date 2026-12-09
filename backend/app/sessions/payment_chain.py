"""The chain a session pays on (C-1, D-03, D-45, GAP-UA-05, GAP-ORC-14).

Options are the agent's payable chains (a READY payout address on an enabled
chain) that its actions accept (`accepted_payment`). The user picks one with
`PUT /sessions/{id}/payment-chain` or the user agent's `choose_payment_chain`
tool; it can change only while no invoice of the session is open. A PAYMENT on
any other chain is refused with CHAIN_NOT_ACCEPTED.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agents import AgentAction
from app.models.invoices import OPEN_INVOICE_STATUSES, Invoice
from app.models.sessions import Session
from app.payments.core.enums import Chain
from app.payments.payout import buyable_chains
from app.sessions.errors import InvalidPhaseError, SessionError
from app.sessions.outbound import Outbound


class ChainNotAcceptedError(SessionError):
    """The chain isn't one the agent can be paid on for this action."""

    code = "CHAIN_NOT_ACCEPTED"
    http_status = 422


def action_chains(action: AgentAction | None, payable: set[Chain]) -> set[Chain]:
    """Payable chains the action accepts (an unlisted or free action: every payable one)."""
    if action is None or not action.accepted_payment:
        return set(payable)
    return payable & {Chain(entry["chain"]) for entry in action.accepted_payment}


async def payment_options(db: AsyncSession, session: Session) -> dict[str, Any]:
    """Chains the session can pay on, overall and per action, and the current choice."""
    if session.agent_id is None:
        return {"chains": [], "actions": {}, "selected": session.payment_chain}
    payable = set(await buyable_chains(db, session.agent_id))
    actions = list(
        await db.scalars(
            select(AgentAction).where(
                AgentAction.agent_id == session.agent_id, AgentAction.is_active.is_(True)
            )
        )
    )
    per_action = {a.name: sorted(c.value for c in action_chains(a, payable)) for a in actions}
    priced = [set(per_action[a.name]) for a in actions if a.pricing]
    chains = sorted(set().union(*priced)) if priced else sorted(c.value for c in payable)
    return {"chains": chains, "actions": per_action, "selected": session.payment_chain}


async def has_open_invoice(db: AsyncSession, session_id: uuid.UUID) -> bool:
    """Whether an invoice of the session can still be paid."""
    found = await db.scalar(
        select(Invoice.id)
        .where(Invoice.session_id == session_id, Invoice.status.in_(OPEN_INVOICE_STATUSES))
        .limit(1)
    )
    return found is not None


async def choose_payment_chain(
    db: AsyncSession, out: Outbound, session: Session, chain: str
) -> str:
    """Set the session's payment chain (only while no invoice is open)."""
    options = await payment_options(db, session)
    wanted = chain.strip().upper()
    if wanted not in options["chains"]:
        raise ChainNotAcceptedError(
            f"{wanted or 'That chain'} isn't available for this agent; choose one of "
            f"{', '.join(options['chains']) or 'none (the agent has no payable chain)'}."
        )
    if session.payment_chain != wanted and await has_open_invoice(db, session.id):
        raise InvalidPhaseError(
            "The payment chain can't change while an invoice is open: pay it or let it expire."
        )
    await db.execute(
        update(Session)
        .where(Session.id == session.id)
        .values(payment_chain=wanted)
        .execution_options(synchronize_session=False)
    )
    out.session_changed(session.id)
    return wanted


__all__ = [
    "ChainNotAcceptedError",
    "action_chains",
    "choose_payment_chain",
    "has_open_invoice",
    "payment_options",
]
