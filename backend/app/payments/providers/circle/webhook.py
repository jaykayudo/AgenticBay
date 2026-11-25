"""Verifying Circle webhook signatures (the route is rebuilt in Phase 11)."""

from __future__ import annotations

import base64
import hashlib
import hmac

from app.core.config import settings


class CircleWebhookSignatureError(Exception):
    """The webhook isn't signed with our secret (or no secret is configured)."""


def verify_signature(body: bytes, signature: str | None) -> None:
    """Raise unless `signature` is HMAC-SHA256 of `body` with CIRCLE_WEBHOOK_SECRET.

    Fails closed: without a configured secret nothing is accepted.
    """
    secret = settings.CIRCLE_WEBHOOK_SECRET
    if not signature or not secret:
        raise CircleWebhookSignatureError("Missing Circle webhook signature or secret.")
    digest = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    candidates = {digest.hex(), base64.b64encode(digest).decode()}
    incoming = signature.strip()
    if "=" in incoming and "," in incoming:
        incoming = incoming.split(",", 1)[0].split("=", 1)[1].strip()
    if not any(hmac.compare_digest(incoming, candidate) for candidate in candidates):
        raise CircleWebhookSignatureError("Invalid Circle webhook signature.")
