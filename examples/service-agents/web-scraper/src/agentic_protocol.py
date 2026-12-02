"""Agentic Bay service-agent protocol helpers (protocol v2.1: funded services, Phase
10; forms, Phase 14). Standalone: stdlib + httpx.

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
- GET /capabilities returns `capabilities(message, actions)` (v2): each action
  from `action(...)` declares its price (`fixed_price("2.50")` or `QUOTED`) and the
  chains it accepts (`accepts("ARC", "SOLANA")`), a subset of the chains you have
  payout addresses on. A FIXED price is enforced: a PAYMENT for another amount is
  refused with PRICE_MISMATCH.
- Funded services (the user's money to spend on the job: a purchase, a trade):
  declare `funding=funding("500.00", "purchase")` on the action. Your agent must
  be at tier LEVEL_2 or above (the platform promotes it after review), and
  `max_principal` must be within your tier's cap. Ask for the principal in the
  same PAYMENT as your fee: `payment("2.50", principal="100")`. The platform takes
  no fee on principal; it sends it, minus the chain's network fee, to your payout
  address as soon as the invoice is paid, then sends PRINCIPAL_RELEASED. Do not
  start funded work before that: `FundingGate` makes waiting the default. Your
  fee still waits for the user's acceptance. Need more mid-job? `top_up("50")`
  (a PAYMENT with only principal, allowed while the job runs, same caps).
  Optionally report what you spent: `job_done(..., spend_report=[spend_item(...)])`.
- Forms (v2.1): need details mid-job? Send `input_required(message, fields,
  job_id=...)`, where `fields` is a JSON Schema object (types string, number,
  integer, boolean, array of strings; `format: password` or `secret` for values the
  user's agent must never fill). The user's agent fills what it knows and the user
  completes the rest; you get `INPUT_PROVIDED {request_id, values}`, or
  `INPUT_CANCELLED {request_id, reason}` if the job ends first. `InputGate` waits
  for the answer. At most 50 fields, a 16 KB schema and a 2000-character message.
- CANCEL may carry the user's `reason` (their own words, for your logs).
- Messages from the orchestrator are either commands
  `{"command", "arguments", "job_id", "seq"}` or notices `{"type", "data", "seq"}`:
  PAYMENT_CONFIRMED {invoice_id, job_id}
                             the user's payment arrived on chain: start the work.
                             Sent by the protocol (never guessed by an LLM); there
                             is nothing to verify yourself
  PRINCIPAL_RELEASED {invoice_id, job_id, amount, principal, network_fee,
                      chain, token, to_address, tx_hash, explorer_url}
                             a funded invoice's principal reached your payout
                             address (`amount` = principal − network fee): funded
                             work may start. Feed it to `FundingGate.on_notice`
  INVOICE_EXPIRED {invoice_id, job_id}
                             the invoice wasn't paid in time; the job ended
  CANCEL {job_id}            stop the job and answer `cancel_ack(job_id)` quickly; in
                             time the user gets the service fee back, otherwise not
  JOB_ACCEPTED {job_id}      the user accepted your delivery (payout follows)
  DISPUTE_OPENED {job_id, dispute_id, reason, description}
                             answer once with `dispute_response(dispute_id, text)`
  SESSION_CLOSED {reason}    the session ended; close the socket
  ERROR {error_type, message}   for a refused PAYMENT: PRICE_MISMATCH,
                             CHAIN_NOT_ACCEPTED (the user hasn't picked a chain yet,
                             or picked one this action doesn't accept),
                             AMOUNT_TOO_SMALL, INVALID_AMOUNT, FUNDING_NOT_SUPPORTED
                             (the action has no funding block),
                             PRINCIPAL_CAP_EXCEEDED (above max_principal, your tier
                             cap, the job's cap with earlier principal, or the
                             user's daily limit)
- Replies: `payment(amount)` (PAYMENT v2: decimal-string amounts, no payout address:
  payouts always go to your registered payout address), `progress(...)`,
  `job_done(...)` (starts the user's acceptance window), `failed(...)` (the service
  fee is refunded to the user). Pass the `job_id` the command carried.

This file is copied into each example agent as `src/agentic_protocol.py`.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from typing import Any

TIMESTAMP_HEADER = "X-Agentic-Timestamp"
SIGNATURE_HEADER = "X-Agentic-Signature"
TOLERANCE_SECONDS = 300

NOTICE_TYPES = frozenset(
    {
        "PAYMENT_CONFIRMED",
        "PRINCIPAL_RELEASED",
        "INVOICE_EXPIRED",
        "CANCEL",
        "JOB_ACCEPTED",
        "DISPUTE_OPENED",
        "SESSION_CLOSED",
        "ERROR",
        "INPUT_PROVIDED",
        "INPUT_CANCELLED",
    }
)
PAYMENT_ERRORS = frozenset(
    {
        "PRICE_MISMATCH",
        "CHAIN_NOT_ACCEPTED",
        "AMOUNT_TOO_SMALL",
        "INVALID_AMOUNT",
        "TOKEN_NOT_ACCEPTED",
        "FUNDING_NOT_SUPPORTED",
        "PRINCIPAL_CAP_EXCEEDED",
    }
)


# ── Capabilities (v2) ─────────────────────────────────────────────────────────


def fixed_price(amount: str, token: str = "USDC") -> dict[str, Any]:
    """A FIXED price: PAYMENT must ask for exactly this (a decimal string, e.g. "2.50")."""
    return {"model": "FIXED", "amount": amount, "token": token}


def quoted_price(token: str = "USDC") -> dict[str, Any]:
    """A QUOTED price: you set the amount in each PAYMENT; the invoice is the quote."""
    return {"model": "QUOTED", "token": token}


def accepts(*chains: str, token: str = "USDC") -> list[dict[str, str]]:
    """The chains an action can be paid on (ARC, SOLANA, STELLAR)."""
    return [{"chain": chain.upper(), "token": token} for chain in chains]


def funding(max_principal: str, purpose: str = "", *, required: bool = True) -> dict[str, Any]:
    """A funded action's `funding` block: it takes up to `max_principal` USDC of the
    user's money (a decimal string) for `purpose`. Needs tier LEVEL_2+, within its cap."""
    return {"required": required, "max_principal": max_principal, "purpose": purpose}


def action(
    command: str,
    description: str,
    *,
    pricing: dict[str, Any] | None,
    accepted_payment: list[dict[str, str]] | None = None,
    input_schema: dict[str, Any] | None = None,
    max_duration_minutes: int | None = None,
    funding: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One action of the capabilities document (pricing None = free; `funding` from
    `funding(...)` for an action that spends the user's principal)."""
    return {
        "command": command,
        "description": description,
        "input_schema": input_schema or {"type": "object"},
        "pricing": pricing,
        "accepted_payment": accepted_payment or [],
        "max_duration_minutes": max_duration_minutes,
        "funding": funding,
    }


def capabilities(message: str, actions: list[dict[str, Any]]) -> dict[str, Any]:
    """The GET /capabilities body (schema v2)."""
    return {"schema_version": 2, "message": message, "actions": actions}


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


def payment(
    amount: str,
    description: str = "",
    *,
    action: str | None = None,
    token: str = "USDC",
    breakdown: dict[str, Any] | None = None,
    principal: str | None = None,
) -> dict[str, Any]:
    """Ask for payment for the current job (PAYMENT v2; becomes an invoice).

    `amount` is a decimal string. For a FIXED action it must equal the declared
    price. `action` defaults to the job's command. The chain is the session's.
    `principal` (funded actions): the user's money for the job, as they stated it;
    it is sent to you as soon as the invoice is paid (wait for PRINCIPAL_RELEASED).
    """
    items = [{"kind": "SERVICE_FEE", "amount": amount, "token": token}]
    if principal is not None:
        items.append({"kind": "PRINCIPAL", "amount": principal, "token": token})
    data: dict[str, Any] = {"items": items, "description": description}
    if action:
        data["action"] = action
    if breakdown:
        data["breakdown"] = breakdown
    return {"type": "PAYMENT", "data": data}


def top_up(
    principal: str, description: str = "", *, action: str | None = None, token: str = "USDC"
) -> dict[str, Any]:
    """More principal for the running job: a PAYMENT with only a PRINCIPAL item (D-49).
    Allowed while the job is in progress; the caps count every principal of the job."""
    data: dict[str, Any] = {
        "items": [{"kind": "PRINCIPAL", "amount": principal, "token": token}],
        "description": description,
    }
    if action:
        data["action"] = action
    return {"type": "PAYMENT", "data": data}


def progress(message: str, percent: int | None = None, *, job_id: str | None = None) -> dict[str, Any]:
    """A progress update for the user."""
    return {"type": "PROGRESS", "data": _with_job({"message": message, "progress": percent}, job_id)}


def spend_item(
    description: str, amount: str, *, tx_hash: str | None = None, receipt_url: str | None = None
) -> dict[str, Any]:
    """One line of a funded job's spend report (amount: a decimal string in USDC)."""
    item: dict[str, Any] = {"description": description, "amount": amount}
    if tx_hash:
        item["tx_hash"] = tx_hash
    if receipt_url:
        item["receipt_url"] = receipt_url
    return item


def job_done(
    message: str,
    details: dict[str, Any] | None = None,
    *,
    job_id: str | None = None,
    spend_report: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The result: the job becomes DELIVERED and the user's acceptance window starts.

    A funded job may add `spend_report` (a list of `spend_item(...)`): where the
    principal went. The user sees it, and so do admins if the job is disputed.
    """
    data: dict[str, Any] = {"message": message, "details": details or {}}
    if spend_report is not None:
        data["spend_report"] = {"items": spend_report}
    return {"type": "JOB_DONE", "data": _with_job(data, job_id)}


def failed(reason: str, *, job_id: str | None = None) -> dict[str, Any]:
    """The job failed: the user's service fee is refunded."""
    return {"type": "FAILED", "data": _with_job({"reason": reason[:2000]}, job_id)}


def cancel_ack(job_id: str) -> dict[str, Any]:
    """Confirm a CANCEL (do it quickly: in time, the user gets the service fee back)."""
    return {"type": "CANCEL_ACK", "data": {"job_id": job_id}}


def dispute_response(dispute_id: str, text: str) -> dict[str, Any]:
    """Your one reply to a dispute."""
    return {"type": "DISPUTE_RESPONSE", "data": {"dispute_id": dispute_id, "text": text[:4000]}}


# ── Funded services ───────────────────────────────────────────────────────────


def input_required(
    message: str,
    fields: dict[str, Any],
    *,
    job_id: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """INPUT_REQUIRED: ask the user for details mid-job (protocol v2.1).

    `fields` is a JSON Schema object; `request_id` defaults to a new random id.
    The answer arrives as INPUT_PROVIDED with the same `request_id`.
    """
    import uuid

    data: dict[str, Any] = {
        "request_id": request_id or uuid.uuid4().hex,
        "message": message,
        "fields": fields,
    }
    return {"type": "INPUT_REQUIRED", "data": _with_job(data, job_id)}


class InputGate:
    """Wait for the answer to an `input_required` form.

        gate = InputGate()
        ...
        if gate.on_notice(message):          # in your notice handler
            return
        ...
        ask = input_required("Which language?", fields, job_id=job_id)
        await ws.send_json(ask)
        values = await gate.wait(ask["data"]["request_id"], timeout=900)

    `wait` raises `InputCancelled` if the job ended before an answer came.
    """

    class InputCancelled(Exception):
        """The form was cancelled (the job ended); `reason` says why."""

        def __init__(self, reason: str) -> None:
            super().__init__(reason)
            self.reason = reason

    def __init__(self) -> None:
        self._answers: dict[str, dict[str, Any]] = {}
        self._cancelled: dict[str, str] = {}
        self._events: dict[str, asyncio.Event] = {}

    def _event(self, request_id: str) -> asyncio.Event:
        return self._events.setdefault(request_id, asyncio.Event())

    def on_notice(self, message: Mapping[str, Any]) -> bool:
        """Record INPUT_PROVIDED or INPUT_CANCELLED; True if it was one."""
        kind = message.get("type")
        if kind not in ("INPUT_PROVIDED", "INPUT_CANCELLED"):
            return False
        data = dict(message.get("data") or {})
        request_id = str(data.get("request_id") or "")
        if kind == "INPUT_PROVIDED":
            self._answers[request_id] = dict(data.get("values") or {})
        else:
            self._cancelled[request_id] = str(data.get("reason") or "cancelled")
        self._event(request_id).set()
        return True

    async def wait(self, request_id: str, timeout: float | None = None) -> dict[str, Any]:
        """The values the user (or their agent) sent (asyncio.TimeoutError after `timeout`)."""
        await asyncio.wait_for(self._event(request_id).wait(), timeout)
        self._events.pop(request_id, None)
        if request_id in self._cancelled:
            raise InputGate.InputCancelled(self._cancelled.pop(request_id))
        return self._answers.pop(request_id)


class FundingGate:
    """Funded work waits for PRINCIPAL_RELEASED: the safe default.

    PAYMENT_CONFIRMED means the user paid; the principal leaves escrow right after
    and PRINCIPAL_RELEASED says it reached your payout address. Feed every notice
    to `on_notice`, then `await gate.wait(job_id)` before spending:

        gate = FundingGate()
        ...
        if gate.on_notice(message):    # in your notice handler
            return
        ...
        released = await gate.wait(job_id, timeout=600)   # in the funded command
        spend(released["amount"])

    A top-up's release arrives the same way; `total(job_id)` adds them up.
    """

    def __init__(self) -> None:
        self._released: dict[str, list[dict[str, Any]]] = {}
        self._events: dict[str, asyncio.Event] = {}

    def _event(self, job_id: str) -> asyncio.Event:
        return self._events.setdefault(job_id, asyncio.Event())

    def on_notice(self, message: Mapping[str, Any]) -> bool:
        """Record a PRINCIPAL_RELEASED notice; True if it was one."""
        if message.get("type") != "PRINCIPAL_RELEASED":
            return False
        data = dict(message.get("data") or {})
        job_id = str(data.get("job_id") or "")
        self._released.setdefault(job_id, []).append(data)
        self._event(job_id).set()
        return True

    def released(self, job_id: str) -> list[dict[str, Any]]:
        """Every release of the job so far (the first invoice, then top-ups)."""
        return list(self._released.get(job_id, []))

    def total(self, job_id: str) -> str:
        """What reached you for the job, as a decimal string (after network fees)."""
        from decimal import Decimal

        return str(sum((Decimal(r.get("amount", "0")) for r in self.released(job_id)), Decimal(0)))

    async def wait(self, job_id: str, timeout: float | None = None) -> dict[str, Any]:
        """The job's first release, once it arrives (asyncio.TimeoutError after `timeout`)."""
        await asyncio.wait_for(self._event(job_id).wait(), timeout)
        return self._released[job_id][0]

    def forget(self, job_id: str) -> None:
        """Drop a finished job."""
        self._released.pop(job_id, None)
        self._events.pop(job_id, None)
