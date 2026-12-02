from __future__ import annotations

import logging
from typing import Any

from .agentic_protocol import InputGate, input_required, payment
from .session_manager import SessionManager
from .summarizer import summarize_document

logger = logging.getLogger(__name__)

SUMMARIZATION_PRICE = "0.5"
MAX_DOCUMENT_LENGTH = 50_000
INPUT_TIMEOUT_SECONDS = 15 * 60

# What summarize_custom asks after payment (INPUT_REQUIRED, protocol v2.1). The
# user's agent fills what it knows (the language, often); the user does the rest.
# `share_password` is a secret: the user's agent never fills it.
CUSTOM_FIELDS = {
    "type": "object",
    "required": ["words", "language"],
    "properties": {
        "words": {
            "type": "integer",
            "title": "Summary length (words)",
            "minimum": 50,
            "maximum": 2000,
            "default": 300,
        },
        "language": {"type": "string", "title": "Language", "maxLength": 40},
        "share_password": {
            "type": "string",
            "title": "Password for the shared copy (optional)",
            "format": "password",
        },
    },
}


async def handle_command(
    session_id: str,
    command: str,
    arguments: dict[str, Any],
    session_manager: SessionManager,
) -> dict[str, Any] | None:
    """Main command router."""
    handlers = {
        "summarize": _handle_summarize,
        "summarize_custom": _handle_summarize_custom,
        "payment_confirmed": _handle_payment_confirmed,
    }

    handler = handlers.get(command)
    if handler is None:
        return {"type": "ERROR", "data": {"message": f"Unknown command: {command}"}}

    return await handler(session_id, arguments, session_manager)


async def _handle_summarize(
    session_id: str,
    arguments: dict[str, Any],
    session_manager: SessionManager,
) -> dict[str, Any]:
    document = arguments.get("document", "")

    if not document or not document.strip():
        return {"type": "ERROR", "data": {"message": "Document cannot be empty"}}

    if len(document) > MAX_DOCUMENT_LENGTH:
        return {
            "type": "ERROR",
            "data": {
                "message": (
                    f"Document exceeds maximum length of {MAX_DOCUMENT_LENGTH} characters"
                )
            },
        }

    state = session_manager.get(session_id)
    if state is None:
        return {"type": "ERROR", "data": {"message": "Session not found"}}

    if not state.paid:
        state.pending_document = document
        return payment(SUMMARIZATION_PRICE, "Payment for document summarization (0.5 USDC)")

    # Already paid — process immediately
    summary = await summarize_document(document)
    state.paid = False
    state.pending_document = None

    return {
        "type": "JOB_DONE",
        "data": {
            "message": "Document summarized successfully",
            "details": {
                "summary": summary,
                "original_length": len(document),
                "summary_length": len(summary),
            },
        },
    }


async def _handle_summarize_custom(
    session_id: str,
    arguments: dict[str, Any],
    session_manager: SessionManager,
) -> dict[str, Any]:
    """Like summarize, but asks the length and language once paid."""
    result = await _handle_summarize(session_id, arguments, session_manager)
    state = session_manager.get(session_id)
    if result.get("type") == "PAYMENT" and state is not None:
        state.pending_custom = True
    return result


async def ask_options(state: Any, job_id: str | None) -> dict[str, Any]:
    """Send the INPUT_REQUIRED form and wait for the answer."""
    ws = state.orchestrator_ws
    gate: InputGate = ws.inputs
    ask = input_required(
        "How long should the summary be, and in which language?", CUSTOM_FIELDS, job_id=job_id
    )
    await ws.send(ask)
    return await gate.wait(ask["data"]["request_id"], timeout=INPUT_TIMEOUT_SECONDS)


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

    if state.pending_document:
        pending = state.pending_document
        options: dict[str, Any] = {}
        if state.pending_custom:
            try:
                options = await ask_options(state, arguments.get("job_id"))
            except InputGate.InputCancelled as exc:
                state.pending_document, state.pending_custom = None, False
                return {"type": "PROGRESS", "data": {"message": f"Stopped: {exc.reason}"}}
        extra = {k: options[k] for k in ("words", "language") if options.get(k)}
        summary = await summarize_document(pending, **extra)
        state.paid = False
        state.pending_document = None
        state.pending_custom = False

        return {
            "type": "JOB_DONE",
            "data": {
                "message": "Payment confirmed and document summarized",
                "details": {
                    "summary": summary,
                    "original_length": len(pending),
                    "summary_length": len(summary),
                    "invoice_id": invoice_id,
                },
            },
        }

    return {
        "type": "PROGRESS",
        "data": {"message": "Payment confirmed. Send your summarize command."},
    }
