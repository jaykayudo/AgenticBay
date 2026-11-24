"""Test doubles shared across test modules."""

from __future__ import annotations

from typing import Any

from app.notifications import delivery
from app.notifications.email import render_email
from app.notifications.email_transports import EmailMessage


class RecordingEmailQueue:
    """Stands in for the notifications queue: renders each queued email and keeps it."""

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []
        self.events: list[str] = []

    def enqueue(self, event: str, to: str, data: dict[str, Any]) -> None:
        self.events.append(event)
        self.messages.append(render_email(event, to, data))

    def install(self) -> RecordingEmailQueue:
        """Route `delivery.enqueue_email` here (conftest restores it after each test)."""
        delivery.enqueue_email = self.enqueue  # type: ignore[assignment]
        return self
