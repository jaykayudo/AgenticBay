"""Tools that call the backend directly: new-session routing and reviews."""

from __future__ import annotations

import uuid
from typing import Any

from app.agents.user_agent.tools.base import Tool
from app.agents.user_agent.types import AgentState
from app.core.database import AsyncSessionLocal
from app.models.reviews import ReviewAuthorKind
from app.models.sessions import Session
from app.models.users import User
from app.payments.pay import PaymentActor, PaymentAuthorizationService, PayStatus
from app.payments.platform_wallets import WalletError
from app.sessions.errors import SessionError
from app.sessions.outbound import Outbound
from app.sessions.payment_chain import choose_payment_chain
from app.sessions.review_draft import REVIEW_GUIDANCE
from app.sessions.reviews import submit_review
from app.sessions.routing import check_prompt_fit


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


class CheckPromptFitTool(Tool):
    """Does a new request fit the connected agent? (D-25 routing)"""

    name = "check_prompt_fit"
    description = (
        "When the user asks for something new while an agent is connected, check whether "
        "this agent can do it. If it clearly can't, a new session is created for the "
        "request and the user is sent there (this session stays open). If the result says "
        "ask_user, ask the user whether to continue here or start a new session."
    )
    input_schema = _object({"prompt": {"type": "string", "minLength": 1}}, ["prompt"])

    async def execute(self, input: dict[str, Any]) -> dict[str, Any]:
        """Judge the prompt; redirect the user when it belongs in a new session."""
        async with AsyncSessionLocal() as db:
            session = await db.get(Session, uuid.UUID(self.agent.session_id))
            user = await db.get(User, uuid.UUID(self.agent.user_id))
            if session is None or user is None:
                return {"error": "Session not found."}
            try:
                result = await check_prompt_fit(db, session, user, input["prompt"])
            except SessionError as exc:
                return {"error": exc.message}
            await db.commit()
        if result.redirect_session_id is not None:
            await self.agent.user_ws.send(
                {
                    "type": "SESSION_REDIRECT",
                    "data": {
                        "session_id": str(result.redirect_session_id),
                        "reason": result.reason,
                    },
                }
            )
        return {
            "fits": result.fits,
            "action": result.action,
            "confidence": result.confidence,
            "reason": result.reason,
            "redirected_to": str(result.redirect_session_id)
            if result.redirect_session_id
            else None,
            "ask_user": result.ask_user,
        }


class ChoosePaymentChainTool(Tool):
    """Choose the chain the session pays on (C-1)."""

    name = "choose_payment_chain"
    description = (
        "Set the chain the user pays this agent on, after the user picked it (they need a "
        "wallet with USDC there). Only chains the agent can be paid on are accepted; it can't "
        "change while an invoice is open."
    )
    input_schema = _object(
        {"chain": {"type": "string", "enum": ["ARC", "SOLANA", "STELLAR"]}}, ["chain"]
    )

    async def execute(self, input: dict[str, Any]) -> dict[str, Any]:
        """Store the choice on the session."""
        async with AsyncSessionLocal() as db:
            session = await db.get(Session, uuid.UUID(self.agent.session_id))
            if session is None:
                return {"error": "Session not found."}
            out = Outbound(db)
            try:
                chain = await choose_payment_chain(db, out, session, input["chain"])
            except SessionError as exc:
                return {"error": exc.message}
            await db.commit()
        await out.flush()
        return {"status": "ok", "payment_chain": chain}


class PayInvoiceTool(Tool):
    """Pay an invoice from the user's platform wallet (D-26, GAP-UA-01/02)."""

    name = "pay_invoice"
    description = (
        "Pay an invoice from the user's platform wallet on the invoice's chain. Pass only "
        "the invoice id: the amount, wallet and address come from the invoice. The platform "
        "enforces the user's limits: if it needs the user's confirmation, a confirmation is "
        "shown and you wait. PAYMENT_CONFIRMED arrives once the payment lands."
    )
    input_schema = _object({"invoice_id": {"type": "string", "minLength": 1}}, ["invoice_id"])

    async def execute(self, input: dict[str, Any]) -> dict[str, Any]:
        """Ask the payment service; show a confirmation when the limits require one."""
        try:
            invoice_id = uuid.UUID(str(input["invoice_id"]))
        except ValueError:
            return {"error": "That isn't an invoice id."}
        async with AsyncSessionLocal() as db:
            user = await db.get(User, uuid.UUID(self.agent.user_id))
            if user is None:
                return {"error": "User not found."}
            try:
                result = await PaymentAuthorizationService(db).pay_invoice(
                    user, invoice_id, PaymentActor.USER_AGENT_LLM
                )
            except WalletError as exc:
                return {"error": exc.message, "code": exc.code}
            await db.commit()
        if result.status == PayStatus.NEEDS_USER_CONFIRMATION:
            await self.agent.user_ws.send(
                {
                    "type": "PAYMENT_CONFIRMATION_REQUIRED",
                    "data": {
                        "invoice_id": str(invoice_id),
                        "amount": result.amount,
                        "token": result.token,
                        "reason": result.reason,
                        "requires_response": True,
                    },
                }
            )
            self.agent.state = AgentState.AWAITING_USER
            return {
                "status": "needs_user_confirmation",
                "reason": result.reason,
                "message": "Shown to the user to confirm in the app; wait for PAYMENT_CONFIRMED.",
            }
        self.agent.state = AgentState.ACTIVE
        return {
            "status": "submitted",
            "amount": result.amount,
            "token": result.token,
            "message": "Payment sent from the platform wallet; PAYMENT_CONFIRMED follows.",
        }


class SuggestReviewTool(Tool):
    """Ask the user to review an accepted job."""

    name = "suggest_review"
    description = (
        "After a job is accepted, offer the user to rate it (1-5) with an optional comment. "
        "Shows a review prompt; the user's answer arrives as a MODAL_RESPONSE. You may "
        "propose a rating and comment from the conversation, but the user decides. "
        + REVIEW_GUIDANCE
    )
    input_schema = _object(
        {
            "job_id": {"type": "string"},
            "suggested_rating": {"type": "integer", "minimum": 1, "maximum": 5},
            "suggested_comment": {"type": "string"},
        },
        ["job_id"],
    )

    async def execute(self, input: dict[str, Any]) -> dict[str, Any]:
        """Show the review prompt."""
        await self.agent.user_ws.send(
            {
                "type": "REVIEW_PROMPT_MODAL",
                "data": {
                    "job_id": input["job_id"],
                    "suggested_rating": input.get("suggested_rating"),
                    "suggested_comment": input.get("suggested_comment"),
                    "requires_response": True,
                },
            }
        )
        self.agent.state = AgentState.AWAITING_USER
        return {"status": "awaiting_user", "message": "Review prompt shown."}


class SubmitReviewTool(Tool):
    """Submit the review the user confirmed (D-33: never without confirmation)."""

    name = "submit_review"
    description = (
        "Submit a job review on the user's behalf. Only with the exact rating and comment "
        "the user confirmed in the review prompt; anything else is refused."
    )
    input_schema = _object(
        {
            "job_id": {"type": "string"},
            "rating": {"type": "integer", "minimum": 1, "maximum": 5},
            "comment": {"type": "string"},
        },
        ["job_id", "rating"],
    )

    async def execute(self, input: dict[str, Any]) -> dict[str, Any]:
        """Submit if the user confirmed exactly this review."""
        confirmed = self.agent.review_confirmations.get(str(input["job_id"]))
        wanted = (int(input["rating"]), input.get("comment") or None)
        if confirmed is None or confirmed != wanted:
            return {
                "error": "The user hasn't confirmed this review. Use suggest_review and wait "
                "for their answer."
            }
        async with AsyncSessionLocal() as db:
            try:
                review = await submit_review(
                    db,
                    uuid.UUID(str(input["job_id"])),
                    uuid.UUID(self.agent.user_id),
                    rating=wanted[0],
                    comment=wanted[1],
                    author_kind=ReviewAuthorKind.USER_AGENT_ON_BEHALF,
                )
            except SessionError as exc:
                return {"error": exc.message}
            await db.commit()
        self.agent.review_confirmations.pop(str(input["job_id"]), None)
        return {"status": "submitted", "review_id": str(review.id)}
