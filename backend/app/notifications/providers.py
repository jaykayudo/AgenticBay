"""Shared, resolve-once providers for the notification layer."""

from __future__ import annotations

import logging
from functools import lru_cache

from app.core.config import Settings, settings
from app.core.modes import NetworkMode
from app.notifications.email_transports import (
    ConsoleEmailTransport,
    EmailTransport,
    ResendEmailTransport,
)

logger = logging.getLogger(__name__)


class EmailConfigurationError(RuntimeError):
    """Email delivery is not configured; the process must not start."""


def build_email_transport(config: Settings) -> EmailTransport:
    """Pick the email transport from settings (D-62).

    - `USE_CONSOLE_DELIVERY=true`: console, even when a Resend key is set.
    - otherwise `RESEND_API_KEY` set: Resend.
    - otherwise: `EmailConfigurationError`. There is no silent fallback to the console.
    - console in MAINNET: `EmailConfigurationError`.
    """
    if config.USE_CONSOLE_DELIVERY:
        if config.NETWORK_MODE == NetworkMode.MAINNET:
            raise EmailConfigurationError(
                "USE_CONSOLE_DELIVERY=true is not allowed when NETWORK_MODE=MAINNET"
            )
        logger.warning("Email delivery: CONSOLE — emails are not sent")
        return ConsoleEmailTransport()
    if config.RESEND_API_KEY:
        return ResendEmailTransport(config.RESEND_API_KEY)
    raise EmailConfigurationError(
        "No email delivery configured: set RESEND_API_KEY or USE_CONSOLE_DELIVERY=true"
    )


@lru_cache(maxsize=1)
def get_email_transport() -> EmailTransport:
    """The process-wide email transport, built once from `settings`.

    Called at startup so a misconfiguration fails the process immediately.
    Also usable as a FastAPI dependency.
    """
    return build_email_transport(settings)
