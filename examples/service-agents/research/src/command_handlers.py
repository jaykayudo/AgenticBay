from __future__ import annotations

import logging
from typing import Any

from .agentic_protocol import job_done, payment, progress
from .capabilities import PURCHASE_FEE
from .config import settings
from .purchases import PurchaseError, simulate_purchase, validate_purchase
from .researcher import ResearchError, run_research, validate_research_request
from .session_manager import SessionManager

logger = logging.getLogger(__name__)

RESEARCH_PRICE = "1.0"
# How long a paid purchase waits for its principal before giving up
PRINCIPAL_WAIT_SECONDS = 600.0


async def handle_command(
    session_id: str,
    command: str,
    arguments: dict[str, Any],
    session_manager: SessionManager,
) -> dict[str, Any] | None:
    """Main command router."""
    handlers = {
        "research_topic": _handle_research_topic,
        "payment_confirmed": _handle_payment_confirmed,
    }
    if settings.FUNDED_ACTIONS:
        handlers["buy_dataset"] = _handle_buy_dataset

    handler = handlers.get(command)
    if handler is None:
        return {"type": "ERROR", "data": {"message": f"Unknown command: {command}"}}

    return await handler(session_id, arguments, session_manager)


async def _handle_research_topic(
    session_id: str,
    arguments: dict[str, Any],
    session_manager: SessionManager,
) -> dict[str, Any]:
    request_or_error = _build_research_request(arguments)
    if "error" in request_or_error:
        return {"type": "ERROR", "data": {"message": request_or_error["error"]}}

    state = session_manager.get(session_id)
    if state is None:
        return {"type": "ERROR", "data": {"message": "Session not found"}}

    if not state.paid:
        state.pending_research = request_or_error
        return payment(RESEARCH_PRICE, "Payment for AI research report (1.0 USDC)")

    result = await _execute_research(request_or_error)
    if "error" in result:
        return {"type": "ERROR", "data": {"message": result["error"]}}

    state.paid = False
    state.pending_research = None

    return {
        "type": "JOB_DONE",
        "data": {
            "message": "Research report completed successfully",
            "details": result,
        },
    }


async def _handle_payment_confirmed(
    session_id: str,
    arguments: dict[str, Any],
    session_manager: SessionManager,
) -> dict[str, Any]:
    invoice_id = arguments.get("invoice_id")
    if not invoice_id:
        return {"type": "ERROR", "data": {"message": "Missing invoice_id"}}

    state = session_manager.get(session_id)
    if state is None:
        return {"type": "ERROR", "data": {"message": "Session not found"}}


    session_manager.mark_paid(session_id, invoice_id)

    if state.pending_purchase:
        return await _complete_purchase(state, arguments.get("job_id"))

    if state.pending_research:
        pending = state.pending_research
        result = await _execute_research(pending)
        if "error" in result:
            return {"type": "ERROR", "data": {"message": result["error"]}}

        result["invoice_id"] = invoice_id
        state.paid = False
        state.pending_research = None

        return {
            "type": "JOB_DONE",
            "data": {
                "message": "Payment confirmed and research report completed",
                "details": result,
            },
        }

    return {
        "type": "PROGRESS",
        "data": {"message": "Payment confirmed. Send your research_topic command."},
    }


async def _handle_buy_dataset(
    session_id: str,
    arguments: dict[str, Any],
    session_manager: SessionManager,
) -> dict[str, Any]:
    """A funded action: invoice the fee plus the user's budget as principal."""
    state = session_manager.get(session_id)
    if state is None:
        return {"type": "ERROR", "data": {"message": "Session not found"}}
    try:
        purchase = validate_purchase(arguments, settings.PURCHASE_MAX_PRINCIPAL)
    except PurchaseError as exc:
        return {"type": "ERROR", "data": {"message": str(exc)}}
    state.pending_purchase = purchase
    return payment(
        PURCHASE_FEE,
        f"Buy {purchase['dataset']}: {PURCHASE_FEE} USDC fee + {purchase['budget']} USDC budget",
        action="buy_dataset",
        principal=purchase["budget"],
    )


async def _complete_purchase(state: Any, job_id: str | None) -> dict[str, Any]:
    """Paid: wait until the principal has reached us (never spend before), then buy."""
    purchase = state.pending_purchase
    if not job_id:
        return {"type": "ERROR", "data": {"message": "Missing job_id for the purchase"}}
    try:
        released = await state.funding.wait(job_id, timeout=PRINCIPAL_WAIT_SECONDS)
    except TimeoutError:
        # Still nothing to spend: say so and keep waiting for PRINCIPAL_RELEASED
        return progress("Paid. Waiting for the budget to reach me before buying.", job_id=job_id)
    order = simulate_purchase(purchase["dataset"], released)
    state.pending_purchase = None
    state.paid = False
    report = order.pop("spend_report")
    return job_done(
        f"Bought {purchase['dataset']} for {order['spent']} {order['token']}",
        order,
        job_id=job_id,
        spend_report=report,
    )


def _build_research_request(arguments: dict[str, Any]) -> dict[str, Any]:
    topic = str(arguments.get("topic", "")).strip()
    sources = arguments.get("sources", [])
    depth = str(arguments.get("depth", "standard")).strip().lower()
    max_sources = arguments.get("max_sources", 5)

    if not isinstance(sources, list):
        return {"error": "sources must be a list of URLs"}

    try:
        max_sources = int(max_sources)
    except (TypeError, ValueError):
        return {"error": "max_sources must be a number"}

    try:
        return validate_research_request(topic, sources, depth, max_sources)
    except ResearchError as exc:
        return {"error": str(exc)}


async def _execute_research(request: dict[str, Any]) -> dict[str, Any]:
    try:
        return await run_research(**request)
    except ResearchError as exc:
        logger.info("Research request failed: %s", exc)
        return {"error": str(exc)}
