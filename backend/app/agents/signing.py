"""HMAC signatures between the orchestrator and service agents (GAP-AUTH-03).

The orchestrator signs `POST /connect` with the agent's orchestrator key, so the
agent can tell the call is from us; the agent signs its reconnect request the
same way, so we can tell it's the agent. The signature covers a timestamp and the
exact body bytes:

    X-Agentic-Timestamp: <unix seconds>
    X-Agentic-Signature: sha256=<hex HMAC-SHA256(key, "<timestamp>." + body)>

Requests older than `TOLERANCE_SECONDS` are refused.
"""

from __future__ import annotations

import hashlib
import hmac
import time

TIMESTAMP_HEADER = "X-Agentic-Timestamp"
SIGNATURE_HEADER = "X-Agentic-Signature"
TOLERANCE_SECONDS = 300


def sign(key: str, timestamp: int, body: bytes) -> str:
    """The signature header value for `body` at `timestamp`."""
    digest = hmac.new(key.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def signed_headers(key: str, body: bytes, *, now: float | None = None) -> dict[str, str]:
    """Timestamp and signature headers for a request carrying `body`."""
    timestamp = int(now if now is not None else time.time())
    return {TIMESTAMP_HEADER: str(timestamp), SIGNATURE_HEADER: sign(key, timestamp, body)}


def verify(
    key: str,
    body: bytes,
    timestamp: str | None,
    signature: str | None,
    *,
    now: float | None = None,
) -> bool:
    """Whether the headers sign `body` with `key` within the time tolerance."""
    if not timestamp or not signature:
        return False
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    current = now if now is not None else time.time()
    if abs(current - sent_at) > TOLERANCE_SECONDS:
        return False
    return hmac.compare_digest(sign(key, sent_at, body), signature)
