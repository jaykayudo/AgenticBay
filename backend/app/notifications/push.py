"""PushService: Web Push with VAPID (D-32). Enabled when the VAPID keys are set.

A 404 or 410 from the push service means the browser dropped the subscription,
so it is deleted. Other failures count up on the row.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid01, b64urlencode
from pywebpush import WebPushException, webpush
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.push_subscriptions import PushSubscription

logger = logging.getLogger(__name__)

PUSH_TTL_SECONDS = 24 * 60 * 60
_GONE = {404, 410}


def push_enabled() -> bool:
    """True when VAPID keys and subject are configured."""
    return bool(settings.VAPID_PUBLIC_KEY and settings.VAPID_PRIVATE_KEY and settings.VAPID_SUBJECT)


def generate_vapid_keys() -> tuple[str, str]:
    """A new VAPID key pair as (public, private), both base64url (for env settings)."""
    vapid = Vapid01()
    vapid.generate_keys()
    private = vapid.private_key.private_numbers().private_value.to_bytes(32, "big")
    public = vapid.public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return b64urlencode(public), b64urlencode(private)


@dataclass
class PushReport:
    """What one push fan-out did."""

    sent: int = 0
    removed: int = 0
    failed: int = 0


def _send_one(subscription: PushSubscription, payload: dict[str, Any]) -> None:
    webpush(
        subscription_info={
            "endpoint": subscription.endpoint,
            "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth},
        },
        data=json.dumps(payload),
        vapid_private_key=settings.VAPID_PRIVATE_KEY,
        vapid_claims={"sub": settings.VAPID_SUBJECT},
        ttl=PUSH_TTL_SECONDS,
    )


class PushService:
    """Sends one payload to every subscription of a user."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def send(self, user_id: uuid.UUID, payload: dict[str, Any]) -> PushReport:
        """Push to each of the user's subscriptions; prune the ones the browser dropped."""
        report = PushReport()
        if not push_enabled():
            return report
        subscriptions = list(
            await self.db.scalars(
                select(PushSubscription).where(PushSubscription.user_id == user_id)
            )
        )
        for subscription in subscriptions:
            try:
                # pywebpush is synchronous (requests); keep the event loop free.
                await asyncio.to_thread(_send_one, subscription, payload)
            except WebPushException as exc:
                status = exc.response.status_code if exc.response is not None else None
                if status in _GONE:
                    await self.db.delete(subscription)
                    report.removed += 1
                else:
                    subscription.failed_count += 1
                    report.failed += 1
                    logger.warning("Push to %s failed: %s", subscription.id, exc)
                continue
            subscription.last_success_at = datetime.now(UTC)
            subscription.failed_count = 0
            report.sent += 1
        await self.db.commit()
        return report
