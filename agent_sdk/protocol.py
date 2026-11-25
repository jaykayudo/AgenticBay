"""Agentic Bay service-agent protocol helpers (Phase 5). Standalone: stdlib + httpx.

What a service agent needs to talk to the orchestrator:

- `verify_connect(key, body, headers)`: check that POST /connect really comes from
  the orchestrator (HMAC-SHA256 with your orchestrator key over "<timestamp>.<body>",
  headers X-Agentic-Timestamp / X-Agentic-Signature, at most 5 minutes old).
- Open `ws_url` from the /connect body. Its token is single use and valid five
  minutes; there is no `key` in the URL any more.
- If the socket drops, `request_reconnect(reconnect_url, agent_id, key)` gets a
  fresh `ws_url` (within `sessions.service_reconnect_minutes` of the drop). Messages
  sent while you were away are replayed in order; every message carries `seq`, so
  `SeqTracker` drops repeats.
- Messages from the orchestrator are either commands
  `{"command", "arguments", "job_id", "seq"}` or notices `{"type", "data", "seq"}`:
  CANCEL {job_id}            stop the job and answer `cancel_ack(job_id)` quickly; in
                             time the user gets the service fee back, otherwise not
  JOB_ACCEPTED {job_id}      the user accepted your delivery (payout follows)
  DISPUTE_OPENED {job_id, dispute_id, reason, description}
                             answer once with `dispute_response(dispute_id, text)`
  SESSION_CLOSED {reason}    the session ended; close the socket
  ERROR {error_type, message}
- Replies: `payment(...)`, `progress(...)`, `job_done(...)` (starts the user's
  acceptance window), `failed(...)` (the service fee is refunded to the user).
  Pass the `job_id` the command carried.

This file is copied into each example agent as `src/agentic_protocol.py`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from typing import Any

TIMESTAMP_HEADER = "X-Agentic-Timestamp"
SIGNATURE_HEADER = "X-Agentic-Signature"
TOLERANCE_SECONDS = 300

NOTICE_TYPES = frozenset({"CANCEL", "JOB_ACCEPTED", "DISPUTE_OPENED", "SESSION_CLOSED", "ERROR"})


# ── Signatures ────────────────────────────────────────────────────────────────


def sign(key: str, timestamp: int, body: bytes) -> str:
    """The signature header value for `body` at `timestamp`."""
    digest = hmac.new(key.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def signed_headers(key: str, body: bytes) -> dict[str, str]:
    """Headers that sign `body` (for the reconnect request)."""
    timestamp = int(time.time())
    return {TIMESTAMP_HEADER: str(timestamp), SIGNATURE_HEADER: sign(key, timestamp, body)}


def _header(headers: Mapping[str, str], name: str) -> str | None:
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def verify_connect(key: str, body: bytes, headers: Mapping[str, str]) -> bool:
    """True if POST /connect was signed by the orchestrator with `key`, recently."""
    timestamp = _header(headers, TIMESTAMP_HEADER)
    signature = _header(headers, SIGNATURE_HEADER)
    if not timestamp or not signature:
        return False
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - sent_at) > TOLERANCE_SECONDS:
        return False
    return hmac.compare_digest(sign(key, sent_at, body), signature)


# ── Reconnecting ──────────────────────────────────────────────────────────────


async def request_reconnect(reconnect_url: str, agent_id: str, key: str) -> str:
    """A fresh `ws_url` after a dropped connection (raises httpx.HTTPStatusError if refused)."""
    import httpx

    body = json.dumps({"agent_id": agent_id}).encode()
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(
            reconnect_url,
            content=body,
            headers={"Content-Type": "application/json", **signed_headers(key, body)},
        )
        response.raise_for_status()
        return str(response.json()["ws_url"])


class SeqTracker:
    """Drops messages already handled (replays after a reconnect repeat them)."""

    def __init__(self) -> None:
        self.last_seq = 0

    def is_new(self, message: Mapping[str, Any]) -> bool:
        seq = message.get("seq")
        if not isinstance(seq, int):
            return True
        if seq <= self.last_seq:
            return False
        self.last_seq = seq
        return True


# ── Messages ──────────────────────────────────────────────────────────────────


def is_notice(message: Mapping[str, Any]) -> bool:
    """A protocol notice ({"type", "data"}) rather than a command."""
    return "command" not in message and str(message.get("type", "")) in NOTICE_TYPES


def _with_job(data: dict[str, Any], job_id: str | None) -> dict[str, Any]:
    return {**data, "job_id": job_id} if job_id else data


def payment(amount: str, description: str, *, address: str | None = None) -> dict[str, Any]:
    """Ask for payment for the current job (becomes an invoice)."""
    return {"type": "PAYMENT", "data": {"amount": amount, "description": description, "address": address}}


def progress(message: str, percent: int | None = None, *, job_id: str | None = None) -> dict[str, Any]:
    """A progress update for the user."""
    return {"type": "PROGRESS", "data": _with_job({"message": message, "progress": percent}, job_id)}


def job_done(
    message: str, details: dict[str, Any] | None = None, *, job_id: str | None = None
) -> dict[str, Any]:
    """The result: the job becomes DELIVERED and the user's acceptance window starts."""
    return {"type": "JOB_DONE", "data": _with_job({"message": message, "details": details or {}}, job_id)}


def failed(reason: str, *, job_id: str | None = None) -> dict[str, Any]:
    """The job failed: the user's service fee is refunded."""
    return {"type": "FAILED", "data": _with_job({"reason": reason[:2000]}, job_id)}


def cancel_ack(job_id: str) -> dict[str, Any]:
    """Confirm a CANCEL (do it quickly: in time, the user gets the service fee back)."""
    return {"type": "CANCEL_ACK", "data": {"job_id": job_id}}


def dispute_response(dispute_id: str, text: str) -> dict[str, Any]:
    """Your one reply to a dispute."""
    return {"type": "DISPUTE_RESPONSE", "data": {"dispute_id": dispute_id, "text": text[:4000]}}
