"""Newsletter sign-up with double opt-in (FE-01, D-69).

- `subscribe`: a new, pending or unsubscribed address gets a confirm email; a confirmed
  one gets nothing. The answer never says which, so the list can't be probed.
- `confirm`: the token from that email marks the address CONFIRMED.
- `unsubscribe`: the token in every newsletter email marks it UNSUBSCRIBED.

Confirm tokens are random and replaced on every confirm email. The unsubscribe
token is an HMAC of the subscriber id, so the link in every email keeps working;
only SHA-256 hashes of either token are stored.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.otp_store import normalize_email
from app.auth.rate_limiter import OTPSendRateLimiter, OTPSendRateLimitError
from app.core.config import settings
from app.models.newsletter import NewsletterStatus, NewsletterSubscriber
from app.notifications.sender import NotificationSender

IP_LIMIT = 10  # subscribe requests per IP per window
IP_WINDOW_SECONDS = 3600


class NewsletterError(Exception):
    """A refused request; `code` and `status` say why."""

    def __init__(self, code: str, message: str, status: int = 400, retry_after: int | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retry_after = retry_after


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def unsubscribe_token(subscriber_id: uuid.UUID) -> str:
    """The stable unsubscribe token for a subscriber."""
    key = f"newsletter-unsubscribe:{settings.SECRET_KEY}".encode()
    return hmac.new(key, subscriber_id.bytes, hashlib.sha256).hexdigest()


def _frontend(path: str, token: str) -> str:
    return f"{settings.FRONTEND_URL.rstrip('/')}{path}?token={token}"


@dataclass(frozen=True)
class ConfirmResult:
    """ "confirmed" the first time; "already" when the address was confirmed before."""

    status: Literal["confirmed", "already"]


class NewsletterService:
    """Subscribe, confirm and unsubscribe, in the caller's transaction."""

    def __init__(self, db: AsyncSession, redis: Any) -> None:
        self.db = db
        self.redis = redis
        self.email_limiter = OTPSendRateLimiter(redis, prefix="newsletter_rate")

    async def _check_ip(self, ip: str | None) -> None:
        if not ip:
            return
        key = f"newsletter_ip:{ip}"
        count = int(await self.redis.incr(key))
        ttl = int(await self.redis.ttl(key))
        if ttl <= 0:
            await self.redis.expire(key, IP_WINDOW_SECONDS)
            ttl = IP_WINDOW_SECONDS
        if count > IP_LIMIT:
            raise NewsletterError(
                "RATE_LIMITED", "Too many sign-ups from here. Try again later.", 429, ttl
            )

    async def subscribe(self, email: str, *, source: str = "home", ip: str | None = None) -> None:
        """Send a confirm email unless the address is already confirmed."""
        address = normalize_email(email)
        if "@" not in address or len(address) > 255 or address.startswith("@"):
            raise NewsletterError("INVALID_EMAIL", "Enter a valid email address.", 422)
        await self._check_ip(ip)
        subscriber = await self.db.scalar(
            select(NewsletterSubscriber).where(NewsletterSubscriber.email == address)
        )
        if subscriber is not None and subscriber.status == NewsletterStatus.CONFIRMED:
            return
        try:
            await self.email_limiter.consume(address)
        except OTPSendRateLimitError:
            return  # same answer: the caller can't tell a throttled address apart
        if subscriber is None:
            subscriber_id = uuid.uuid4()
            subscriber = NewsletterSubscriber(
                id=subscriber_id,
                email=address,
                source=(source or "home")[:32],
                unsubscribe_token_hash=_hash(unsubscribe_token(subscriber_id)),
            )
            self.db.add(subscriber)
        subscriber.status = NewsletterStatus.PENDING
        subscriber.unsubscribed_at = None
        token = secrets.token_urlsafe(32)
        subscriber.confirm_token_hash = _hash(token)
        await self.db.flush()
        NotificationSender.newsletter_confirm(
            address,
            _frontend("/newsletter/confirm", token),
            _frontend("/newsletter/unsubscribe", unsubscribe_token(subscriber.id)),
        )

    async def confirm(self, token: str) -> ConfirmResult:
        """Use a confirm link: the address becomes CONFIRMED."""
        subscriber = await self.db.scalar(
            select(NewsletterSubscriber).where(
                NewsletterSubscriber.confirm_token_hash == _hash(token)
            )
        )
        if subscriber is None:
            raise NewsletterError("INVALID_TOKEN", "This link is invalid or was already used.")
        already = subscriber.status == NewsletterStatus.CONFIRMED
        subscriber.status = NewsletterStatus.CONFIRMED
        subscriber.confirm_token_hash = None
        subscriber.confirmed_at = subscriber.confirmed_at or datetime.now(UTC)
        subscriber.unsubscribed_at = None
        await self.db.flush()
        return ConfirmResult("already" if already else "confirmed")

    async def unsubscribe(self, token: str) -> None:
        """Use an unsubscribe link (idempotent)."""
        subscriber = await self.db.scalar(
            select(NewsletterSubscriber).where(
                NewsletterSubscriber.unsubscribe_token_hash == _hash(token)
            )
        )
        if subscriber is None:
            raise NewsletterError("INVALID_TOKEN", "This unsubscribe link is invalid.")
        if subscriber.status != NewsletterStatus.UNSUBSCRIBED:
            subscriber.status = NewsletterStatus.UNSUBSCRIBED
            subscriber.unsubscribed_at = datetime.now(UTC)
            subscriber.confirm_token_hash = None
            await self.db.flush()


__all__ = ["ConfirmResult", "NewsletterError", "NewsletterService", "unsubscribe_token"]
