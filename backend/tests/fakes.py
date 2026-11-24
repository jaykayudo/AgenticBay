"""Test doubles shared across test modules."""

from __future__ import annotations

from app.notifications.email_transports import EmailMessage


class RecordingEmailTransport:
    """An `EmailTransport` that keeps every message in memory instead of sending it."""

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.messages.append(message)
