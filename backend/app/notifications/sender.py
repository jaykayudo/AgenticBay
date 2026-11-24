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

from app.models.outbox import OutboxEvent
from app.notifications import delivery
from app.notifications.events import spec_for
from app.outbox import OutboxWriter

NOTIFICATION_REQUESTED = "notification.requested"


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
    def password_reset(email: str, reset_url: str, expires_minutes: int) -> None:
        """Email a one-time password reset link."""
        delivery.enqueue_email(
            "password_reset", email, {"reset_url": reset_url, "expires_minutes": expires_minutes}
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

    # ── Admin ────────────────────────────────────────────────────────────────────

    def admin_message(
        self, user_id: uuid.UUID, *, title: str, body: str, data: dict[str, Any]
    ) -> None:
        """Free-text in-app message from an admin."""
        self.notify("admin_message", user_id, {**data, "title": title, "body": body})
