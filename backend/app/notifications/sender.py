"""NotificationSender: the only entry point for notifying anyone (D-32).

Two paths:
- `notify(...)` (and the typed methods built on it) writes an outbox event in the
  caller's transaction. If the change rolls back, nobody is notified; once it
  commits, a worker writes the in-app row and sends email or push per preferences.
- Transactional emails (sign-in codes, verification codes, reset links) carry a
  secret and go straight to the `notifications` queue, so the secret is never stored.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic_core import to_jsonable_python
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.outbox import OutboxEvent
from app.notifications import delivery
from app.notifications.events import spec_for
from app.outbox import OutboxWriter

NOTIFICATION_REQUESTED = "notification.requested"


def session_url(session_id: uuid.UUID) -> str:
    """The web app page of a session."""
    return f"{settings.FRONTEND_URL.rstrip('/')}/sessions/{session_id}"


class NotificationSender:
    """Typed notification methods; call them inside the transaction of the change."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    def notify(
        self, event: str, user_id: uuid.UUID, data: dict[str, Any] | None = None
    ) -> OutboxEvent:
        """Queue catalogue event `event` for a user, committed with the caller's transaction."""
        spec = spec_for(event)
        if spec.transactional:
            raise ValueError(f"{event} is transactional; use its email method")
        return OutboxWriter.add(
            self.db,
            NOTIFICATION_REQUESTED,
            aggregate_type="user",
            aggregate_id=user_id,
            payload={"event": event, "data": to_jsonable_python(data or {})},
        )

    # ── Transactional emails (not stored, not subject to preferences) ────────────

    @staticmethod
    def email_sign_in_code(email: str, code: str, expires_minutes: int) -> None:
        """Email a one-time sign-in code."""
        delivery.enqueue_email(
            "email_sign_in_code", email, {"code": code, "expires_minutes": expires_minutes}
        )

    @staticmethod
    def email_verification(email: str, code: str, expires_minutes: int) -> None:
        """Email the code that verifies a new password account's address."""
        delivery.enqueue_email(
            "email_verification", email, {"code": code, "expires_minutes": expires_minutes}
        )

    @staticmethod
    def security_code(email: str, code: str, action: str, expires_minutes: int) -> None:
        """A one-time code confirming an account action ("set a password", "change your email")."""
        delivery.enqueue_email(
            "security_code",
            email,
            {"code": code, "action": action, "expires_minutes": expires_minutes},
        )

    @staticmethod
    def email_changed(old_email: str, new_email: str, support_url: str) -> None:
        """Tell the old address that the account's email was changed (FE-17)."""
        delivery.enqueue_email(
            "email_changed",
            old_email,
            {"old_email": old_email, "new_email": new_email, "support_url": support_url},
        )

    @staticmethod
    def password_reset(email: str, reset_url: str, expires_minutes: int) -> None:
        """Email a one-time password reset link."""
        delivery.enqueue_email(
            "password_reset", email, {"reset_url": reset_url, "expires_minutes": expires_minutes}
        )

    @staticmethod
    def newsletter_confirm(email: str, confirm_url: str, unsubscribe_url: str) -> None:
        """Ask a newsletter sign-up to confirm its address (double opt-in, FE-01)."""
        delivery.enqueue_email(
            "newsletter_confirm",
            email,
            {"confirm_url": confirm_url, "unsubscribe_url": unsubscribe_url},
        )

    # ── Account ──────────────────────────────────────────────────────────────────

    def welcome(self, user_id: uuid.UUID, display_name: str | None = None) -> None:
        """A new account was created."""
        self.notify("welcome", user_id, {"display_name": display_name})

    def password_changed(self, user_id: uuid.UUID) -> None:
        """The account's password was set, changed or reset (security notice)."""
        self.notify(
            "password_changed",
            user_id,
            {"changed_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")},
        )

    def api_key_event(
        self,
        action: str,
        user_id: uuid.UUID,
        *,
        key_name: str,
        key_prefix: str,
        environment: str,
        ip: str | None,
    ) -> None:
        """An API key was created, revoked or rotated (security notice)."""
        if action not in {"created", "revoked", "rotated"}:
            raise ValueError(f"unknown API key action {action}")
        self.notify(
            f"api_key_{action}",
            user_id,
            {
                "key_name": key_name,
                "key_prefix": key_prefix,
                "environment": environment,
                "ip": ip,
                "occurred_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
            },
        )

    # ── Agent owners ─────────────────────────────────────────────────────────────

    def agent_listing_reviewed(
        self,
        owner_id: uuid.UUID,
        *,
        agent_id: uuid.UUID,
        agent_name: str,
        approved: bool,
        reason: str | None = None,
    ) -> None:
        """An admin approved or rejected the owner's listing (GAP-NTF-03)."""
        self.notify(
            "agent_listing_reviewed",
            owner_id,
            {
                "agent_id": agent_id,
                "agent_name": agent_name,
                "approved": approved,
                "reason": reason,
            },
        )

    def agent_health_degraded(
        self,
        owner_id: uuid.UUID,
        *,
        agent_id: uuid.UUID,
        base_url: str,
        reason: str,
        max_failures: int,
    ) -> None:
        """The owner's agent failed its first health check."""
        self.notify(
            "agent_health_degraded",
            owner_id,
            {
                "agent_id": agent_id,
                "base_url": base_url,
                "reason": reason,
                "max_failures": max_failures,
            },
        )

    def agent_suspended(
        self,
        owner_id: uuid.UUID,
        *,
        agent_id: uuid.UUID,
        base_url: str,
        reason: str,
        failure_count: int,
    ) -> None:
        """The owner's agent was suspended after repeated health failures."""
        self.notify(
            "agent_suspended",
            owner_id,
            {
                "agent_id": agent_id,
                "base_url": base_url,
                "reason": reason,
                "failure_count": failure_count,
            },
        )

    def agent_action_required(
        self,
        owner_id: uuid.UUID,
        *,
        agent_id: uuid.UUID,
        agent_name: str,
        action: str,
        detail: str,
    ) -> None:
        """The owner must do something before the agent is listed again."""
        self.notify(
            "agent_action_required",
            owner_id,
            {"agent_id": agent_id, "agent_name": agent_name, "action": action, "detail": detail},
        )

    # ── Jobs and sessions (Phase 5) ──────────────────────────────────────────────

    JOB_EVENTS = frozenset(
        {
            "job_delivered",
            "acceptance_window_ending",
            "job_auto_accepted",
            "job_cancelled",
            "job_failed",
        }
    )

    def job_event(
        self,
        event: str,
        buyer_id: uuid.UUID,
        *,
        job_id: uuid.UUID,
        session_id: uuid.UUID,
        seq: int,
        agent_name: str,
        action: str | None,
        **extra: Any,
    ) -> None:
        """A job the user bought changed: delivered, about to auto-accept, cancelled, failed."""
        if event not in self.JOB_EVENTS:
            raise ValueError(f"{event} is not a job event")
        self.notify(
            event,
            buyer_id,
            {
                "job_id": job_id,
                "session_id": session_id,
                "seq": seq,
                "agent_name": agent_name,
                "action": action or "",
                "session_url": session_url(session_id),
                **extra,
            },
        )

    def session_closed(
        self, user_id: uuid.UUID, *, session_id: uuid.UUID, agent_name: str | None, reason_text: str
    ) -> None:
        """The platform closed the user's session (inactivity or an admin)."""
        self.notify(
            "session_closed",
            user_id,
            {"session_id": session_id, "agent_name": agent_name, "reason_text": reason_text},
        )

    def dispute_opened(
        self,
        owner_id: uuid.UUID,
        *,
        dispute_id: uuid.UUID,
        job_id: uuid.UUID,
        seq: int,
        agent_name: str,
        reason: str,
        description: str,
    ) -> None:
        """A user disputed a delivery of the owner's agent (D-53)."""
        self.notify(
            "dispute_opened",
            owner_id,
            {
                "dispute_id": dispute_id,
                "job_id": job_id,
                "seq": seq,
                "agent_name": agent_name,
                "reason": reason,
                "description": description,
            },
        )

    def review_received(
        self,
        owner_id: uuid.UUID,
        *,
        agent_id: uuid.UUID,
        agent_name: str,
        job_id: uuid.UUID,
        seq: int,
        rating: int,
        comment: str | None,
    ) -> None:
        """A user reviewed a job of the owner's agent (D-33)."""
        self.notify(
            "review_received",
            owner_id,
            {
                "agent_id": agent_id,
                "agent_name": agent_name,
                "job_id": job_id,
                "seq": seq,
                "rating": rating,
                "comment": comment,
            },
        )

    # ── Invoices (Phase 7) ───────────────────────────────────────────────────────

    INVOICE_EVENTS = frozenset(
        {"invoice_generated", "invoice_partially_paid", "invoice_paid", "invoice_expired"}
    )

    def invoice_event(self, event: str, user_id: uuid.UUID, **data: Any) -> None:
        """One of the user's invoices was issued, partly paid, paid or expired."""
        if event not in self.INVOICE_EVENTS:
            raise ValueError(f"{event} is not an invoice event")
        data.setdefault("partial", data.get("received") not in (None, "0"))
        self.notify(event, user_id, data)

    def payment_received(self, owner_id: uuid.UUID, **data: Any) -> None:
        """A user paid an invoice of the owner's agent (held in escrow until acceptance)."""
        self.notify("payment_received", owner_id, data)

    # ── Wallets (Phase 8) ────────────────────────────────────────────────────────

    WALLET_EVENTS = frozenset({"wallet_created", "wallet_activated", "low_native_balance"})
    WITHDRAWAL_EVENTS = frozenset(
        {"withdrawal_requested", "withdrawal_completed", "withdrawal_failed"}
    )

    def wallet_event(self, event: str, user_id: uuid.UUID, **data: Any) -> None:
        """A user platform wallet was created, activated or runs low on gas."""
        if event not in self.WALLET_EVENTS:
            raise ValueError(f"{event} is not a wallet event")
        self.notify(event, user_id, data)

    def withdrawal_event(self, event: str, user_id: uuid.UUID, **data: Any) -> None:
        """A withdrawal was requested, confirmed or failed."""
        if event not in self.WITHDRAWAL_EVENTS:
            raise ValueError(f"{event} is not a withdrawal event")
        self.notify(event, user_id, data)

    def payment_needs_confirmation(self, user_id: uuid.UUID, **data: Any) -> None:
        """The assistant may not pay this one alone: the user confirms it."""
        self.notify("payment_needs_confirmation", user_id, data)

    # ── Payouts, refunds and disputes (Phase 9) ──────────────────────────────────

    PAYOUT_EVENTS = frozenset({"payout_sent", "payout_held"})
    REFUND_EVENTS = frozenset(
        {"refund_issued", "refund_held", "refund_hold_ending", "refund_moved_to_support"}
    )

    def payout_event(self, event: str, owner_id: uuid.UUID, **data: Any) -> None:
        """An agent's payout was sent, or waits for a payout address that can receive it."""
        if event not in self.PAYOUT_EVENTS:
            raise ValueError(f"{event} is not a payout event")
        self.notify(event, owner_id, data)

    def refund_event(self, event: str, user_id: uuid.UUID, **data: Any) -> None:
        """A refund was sent, is held for an address, or moved to support."""
        if event not in self.REFUND_EVENTS:
            raise ValueError(f"{event} is not a refund event")
        self.notify(event, user_id, data)

    def dispute_resolved(self, user_id: uuid.UUID, **data: Any) -> None:
        """An admin resolved a dispute (sent to the user and to the agent's owner)."""
        self.notify("dispute_resolved", user_id, data)

    def principal_released(self, user_id: uuid.UUID, **data: Any) -> None:
        """A funded job's principal reached the agent (Phase 10)."""
        self.notify("principal_released", user_id, data)

    def tier_changed(self, owner_id: uuid.UUID, **data: Any) -> None:
        """An admin promoted or demoted the owner's agent (D-47)."""
        self.notify("tier_changed", owner_id, data)

    def tier_review_rejected(self, owner_id: uuid.UUID, **data: Any) -> None:
        """An admin turned down the owner's tier review (D-64), with a note."""
        self.notify("tier_review_rejected", owner_id, data)

    # ── Admin ────────────────────────────────────────────────────────────────────

    def admin_message(
        self, user_id: uuid.UUID, *, title: str, body: str, data: dict[str, Any]
    ) -> None:
        """Free-text in-app message from an admin."""
        self.notify("admin_message", user_id, {**data, "title": title, "body": body})
