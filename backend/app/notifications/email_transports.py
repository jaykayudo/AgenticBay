"""Email transports: how a finished email leaves the platform (D-62).

A transport only delivers. Building subjects and bodies belongs to the caller
(and, from Phase 3, to `EmailService`). Pick a transport through
`app.notifications.providers.get_email_transport`, never by constructing one directly.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Protocol, TextIO

import resend

from app.core.config import settings


@dataclass(slots=True)
class EmailMessage:
    """One email, ready to send. `from_address` defaults to `EMAIL_FROM_ADDRESS`."""

    to: list[str]
    subject: str
    text: str
    html: str | None = None
    from_address: str | None = None
    reply_to: str | None = None
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def sender(self) -> str:
        """The From address, falling back to the configured default."""
        return self.from_address or settings.EMAIL_FROM_ADDRESS


class EmailTransport(Protocol):
    """Delivers an `EmailMessage`. Implementations must be safe to share across requests."""

    async def send(self, message: EmailMessage) -> None:
        """Deliver the message, raising on failure."""
        ...


class ConsoleEmailTransport:
    """Writes each email to stdout instead of sending it (`USE_CONSOLE_DELIVERY=true`).

    It writes to stdout rather than through `logging`, so the email is visible
    whatever the logging configuration. The text part is printed in full; the
    HTML part only by length, to keep the output readable.
    """

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream

    async def send(self, message: EmailMessage) -> None:
        """Print the email block and flush."""
        stream = self._stream or sys.stdout
        lines = [
            "",
            "=" * 72,
            "EMAIL (console delivery, not sent)",
            f"From:    {message.sender}",
            f"To:      {', '.join(message.to)}",
        ]
        if message.reply_to:
            lines.append(f"Reply-To: {message.reply_to}")
        lines.append(f"Subject: {message.subject}")
        if message.html is not None:
            lines.append(f"HTML:    {len(message.html)} chars (not shown)")
        lines += ["-" * 72, message.text, "=" * 72, ""]
        stream.write("\n".join(lines))
        stream.flush()


class ResendEmailTransport:
    """Sends email through Resend. The API key is set once, at construction."""

    def __init__(self, api_key: str) -> None:
        if not api_key:
            raise ValueError("ResendEmailTransport needs an API key")
        resend.api_key = api_key

    async def send(self, message: EmailMessage) -> None:
        """Send the message through the Resend API."""
        params: resend.Emails.SendParams = {
            "from": message.sender,
            "to": message.to,
            "subject": message.subject,
            "text": message.text,
        }
        if message.html is not None:
            params["html"] = message.html
        if message.reply_to:
            params["reply_to"] = message.reply_to
        if message.headers:
            params["headers"] = message.headers
        await resend.Emails.send_async(params)
