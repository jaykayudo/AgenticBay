"""EmailService: renders a catalogue event's email and sends it (D-32, D-62).

The only place emails are built. Templates are `templates/email/<event>.txt`
(first line `Subject: …`) and `<event>.html` (autoescaped, wrapped in `_layout.html`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markupsafe import Markup

from app.core.config import settings
from app.notifications.email_transports import EmailMessage, EmailTransport
from app.notifications.providers import get_email_transport

TEMPLATE_DIR = Path(__file__).parent / "templates" / "email"

_env = Environment(
    loader=FileSystemLoader(TEMPLATE_DIR),
    autoescape=select_autoescape(enabled_extensions=("html",), default_for_string=False),
    undefined=StrictUndefined,
    keep_trailing_newline=True,
)


class TemplateFormatError(ValueError):
    """A text template does not start with a `Subject:` line."""


def base_context() -> dict[str, Any]:
    """Values every template may use."""
    return {"app_name": settings.APP_NAME, "frontend_url": settings.FRONTEND_URL.rstrip("/")}


def render_email(event: str, to: str, data: dict[str, Any]) -> EmailMessage:
    """Build the email for `event` from its templates."""
    context = {**base_context(), **data}
    text = _env.get_template(f"{event}.txt").render(context)
    first_line, _, rest = text.partition("\n")
    if not first_line.startswith("Subject:"):
        raise TemplateFormatError(f"{event}.txt must start with 'Subject: '")
    content = _env.get_template(f"{event}.html").render(context)
    html = _env.get_template("_layout.html").render({**context, "content": Markup(content)})
    return EmailMessage(
        to=[to],
        subject=first_line.removeprefix("Subject:").strip(),
        text=rest.lstrip("\n"),
        html=html,
    )


class EmailService:
    """Renders and sends catalogue emails through the configured transport."""

    def __init__(self, transport: EmailTransport | None = None) -> None:
        self.transport = transport or get_email_transport()

    async def send(self, event: str, to: str, data: dict[str, Any]) -> None:
        """Render `event` for `to` and hand it to the transport."""
        await self.transport.send(render_email(event, to, data))
