"""Changing the account's email (FE-17).

1. The user confirms it's them: the current password, or (an account without one) a
   code sent to the current address (`send_confirm_code`).
2. `start` checks the new address is free, parks it for the user, and sends a code to
   the **new** address.
3. `verify` checks that code, swaps the email (and the sign-in providers that carry
   it), and emails the **old** address a security notice.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.otp_store import OTPError, OTPStore, generate_otp_code, normalize_email
from app.auth.passwords import verify_password
from app.auth.rate_limiter import OTPSendRateLimiter
from app.core.config import settings
from app.models.auth import AuthProviderType, UserAuthProvider
from app.models.users import User
from app.notifications.sender import NotificationSender

CHANGE_PURPOSE = "emailchange"  # the code sent to the new address
CONFIRM_PURPOSE = "emailconfirm"  # the code sent to the current address (no password)
_PENDING_PREFIX = "email_change"


class EmailChangeError(Exception):
    """The change was refused; `code` and `status` say why."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


class EmailChangeService:
    def __init__(self, db: AsyncSession, redis: Any) -> None:
        self.db = db
        self.redis = redis
        self.change_codes = OTPStore(redis, purpose=CHANGE_PURPOSE)
        self.confirm_codes = OTPStore(redis, purpose=CONFIRM_PURPOSE)
        self.limiter = OTPSendRateLimiter(redis, prefix="emailchange_rate")

    async def _password_hash(self, user: User) -> str | None:
        provider = await self.db.scalar(
            select(UserAuthProvider).where(
                UserAuthProvider.user_id == user.id,
                UserAuthProvider.provider == AuthProviderType.PASSWORD,
            )
        )
        return provider.password_hash if provider is not None else None

    async def send_confirm_code(self, user: User) -> None:
        """An account without a password confirms with a code to its current address."""
        await self.limiter.consume(user.email)
        code = generate_otp_code()
        await self.confirm_codes.store_code(user.email, code)
        NotificationSender.security_code(
            user.email, code, "confirm your email change", settings.EMAIL_OTP_EXPIRE_SECONDS // 60
        )

    async def start(
        self, user: User, new_email: str, *, password: str | None, code: str | None
    ) -> str:
        """Confirm the user, then send a code to the new address; returns it normalized."""
        new = normalize_email(new_email)
        if "@" not in new or len(new) > 255:
            raise EmailChangeError("INVALID_EMAIL", "Enter a valid email address.", 422)
        if new == user.email:
            raise EmailChangeError("SAME_EMAIL", "That's already your email.", 422)
        if await self.db.scalar(select(User.id).where(User.email == new)) is not None:
            raise EmailChangeError("EMAIL_TAKEN", "Another account uses that email.", 409)
        stored = await self._password_hash(user)
        if stored:
            if not password or not verify_password(stored, password):
                raise EmailChangeError("INVALID_CREDENTIALS", "The password is incorrect.", 401)
        else:
            if not code:
                raise EmailChangeError("CODE_REQUIRED", "Enter the code we emailed you.", 401)
            try:
                await self.confirm_codes.verify_code(user.email, code)
            except OTPError as exc:
                raise EmailChangeError("INVALID_CODE", str(exc), 401) from exc
        await self.limiter.consume(new)
        await self.redis.set(
            f"{_PENDING_PREFIX}:{user.id}", new, ex=settings.EMAIL_OTP_EXPIRE_SECONDS
        )
        new_code = generate_otp_code()
        await self.change_codes.store_code(new, new_code)
        NotificationSender.security_code(
            new, new_code, "change your email", settings.EMAIL_OTP_EXPIRE_SECONDS // 60
        )
        return new

    async def verify(self, user: User, new_email: str, code: str) -> User:
        """The new address's code: swap the email and tell the old address."""
        new = normalize_email(new_email)
        pending = await self.redis.get(f"{_PENDING_PREFIX}:{user.id}")
        if isinstance(pending, bytes):
            pending = pending.decode()
        if pending != new:
            raise EmailChangeError("NO_PENDING_CHANGE", "Start the email change again.", 400)
        try:
            await self.change_codes.verify_code(new, code)
        except OTPError as exc:
            raise EmailChangeError("INVALID_CODE", str(exc), 401) from exc
        if await self.db.scalar(select(User.id).where(User.email == new)) is not None:
            raise EmailChangeError("EMAIL_TAKEN", "Another account uses that email.", 409)
        old = user.email
        user.email = new
        user.email_verified = True
        providers = await self.db.scalars(
            select(UserAuthProvider).where(
                UserAuthProvider.user_id == user.id,
                UserAuthProvider.provider.in_((AuthProviderType.PASSWORD, AuthProviderType.EMAIL)),
            )
        )
        for provider in providers:
            provider.provider_user_id = new
            provider.provider_email = new
        await self.db.flush()
        await self.redis.delete(f"{_PENDING_PREFIX}:{user.id}")
        NotificationSender.email_changed(
            old, new, f"{settings.FRONTEND_URL.rstrip('/')}/docs/use/support"
        )
        return user


__all__ = ["EmailChangeError", "EmailChangeService"]
