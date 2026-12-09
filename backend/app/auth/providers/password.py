"""Email + password sign-in (D-29): register, verify, login, reset, change, set.

Registration never attaches a password to an account until the email is proven:
the password hash (and the names, D-67) wait in Redis next to a verification code,
and only a correct code creates the user. An email that already belongs to a
verified account is refused with EmailTakenError (D-116): the user signs in instead,
and an account without a password adds one with the email-code "set" flow (D-95).
`change` needs the current password; a signed-in session alone can't set the first
one, so a stolen session can't turn itself into a permanent password.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.accounts import clean_name, create_user, fill_names
from app.auth.otp_store import OTPStore, generate_otp_code, normalize_email
from app.auth.passwords import (
    check_password_policy,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.auth.rate_limiter import OTPSendRateLimiter
from app.auth.session_manager import IssuedTokenPair, SessionManager
from app.core.config import settings
from app.models.auth import AuthProviderType, UserAuthProvider
from app.models.users import User, UserStatus
from app.notifications.sender import NotificationSender

VERIFY_PURPOSE = "pwverify"
SET_PURPOSE = "pwset"
_PENDING_PREFIX = "pwreg"
_RESET_PREFIX = "pwreset"
_FAILS_PREFIX = "login_fail"
_LOCK_PREFIX = "login_lock"
_IP_PREFIX = "login_ip"


class PasswordAuthError(Exception):
    """Base class for password sign-in failures."""


class InvalidCredentialsError(PasswordAuthError):
    """Wrong email or password (deliberately not saying which)."""


class AccountLockedError(PasswordAuthError):
    """Too many failed logins for this email, or from this IP."""

    def __init__(self, retry_after: int) -> None:
        super().__init__("Too many failed sign-in attempts. Try again later.")
        self.retry_after = retry_after


class AccountUnavailableError(PasswordAuthError):
    """The account is suspended, banned or otherwise not active."""


class EmailTakenError(PasswordAuthError):
    """A verified account already uses this email (D-116)."""


class PasswordNotSetError(PasswordAuthError):
    """The account has no password yet: use the email-code "set" flow (D-95)."""


class PasswordAlreadySetError(PasswordAuthError):
    """The account already has a password: change it instead."""


class RegistrationExpiredError(PasswordAuthError):
    """No pending registration for this email (expired or never started)."""


class InvalidResetTokenError(PasswordAuthError):
    """The reset link is unknown, used or expired."""


@dataclass(slots=True)
class PasswordSignInResult:
    tokens: IssuedTokenPair
    user: User
    is_new_user: bool


async def lock_state(redis: Any, email: str) -> dict[str, Any]:
    """Whether password sign-in is locked for this email, and for how long (admin view)."""
    ttl = int(await redis.ttl(f"{_LOCK_PREFIX}:{normalize_email(email)}"))
    failures = await redis.get(f"{_FAILS_PREFIX}:{normalize_email(email)}")
    return {
        "locked": ttl > 0,
        "retryAfter": ttl if ttl > 0 else None,
        "recentFailures": int(failures or 0),
    }


async def unlock(redis: Any, email: str) -> None:
    """Clear the email's failed sign-ins and lock (an admin's unlock)."""
    normalized = normalize_email(email)
    await redis.delete(f"{_LOCK_PREFIX}:{normalized}", f"{_FAILS_PREFIX}:{normalized}")


def _reset_key(token: str) -> str:
    return f"{_RESET_PREFIX}:{hashlib.sha256(token.encode()).hexdigest()}"


class PasswordAuthService:
    def __init__(self, db: AsyncSession, redis: Any) -> None:
        self.db = db
        self.redis = redis
        self.verification_codes = OTPStore(redis, purpose=VERIFY_PURPOSE)
        self.set_codes = OTPStore(redis, purpose=SET_PURPOSE)
        self.verification_limiter = OTPSendRateLimiter(redis, prefix="pwverify_rate")
        self.set_limiter = OTPSendRateLimiter(redis, prefix="pwset_rate")
        self.reset_limiter = OTPSendRateLimiter(redis, prefix="pwreset_rate")

    # ── Registration ─────────────────────────────────────────────────────────────

    async def register(
        self,
        email: str,
        password: str,
        *,
        first_name: str | None = None,
        last_name: str | None = None,
    ) -> str:
        """Check the password, park its hash and the names, and email a verification code."""
        normalized = normalize_email(email)
        existing = await self.db.scalar(select(User).where(User.email == normalized))
        if existing is not None and existing.email_verified:
            raise EmailTakenError("An account with this email exists. Sign in instead.")
        await check_password_policy(password, email=normalized)
        await self.verification_limiter.consume(normalized)
        await self.redis.set(
            f"{_PENDING_PREFIX}:{normalized}",
            json.dumps(
                {
                    "password_hash": hash_password(password),
                    "first_name": clean_name(first_name),
                    "last_name": clean_name(last_name),
                }
            ),
            ex=settings.EMAIL_OTP_EXPIRE_SECONDS,
        )
        code = generate_otp_code()
        await self.verification_codes.store_code(normalized, code)
        NotificationSender.email_verification(
            normalized, code, settings.EMAIL_OTP_EXPIRE_SECONDS // 60
        )
        return normalized

    async def verify_email(
        self, *, email: str, code: str, device_info: str | None, ip_address: str | None
    ) -> PasswordSignInResult:
        """Correct code: create or link the account with the parked password, sign in."""
        normalized = normalize_email(email)
        await self.verification_codes.verify_code(normalized, code)  # raises OTPError
        raw = await self.redis.getdel(f"{_PENDING_PREFIX}:{normalized}")
        if raw is None:
            raise RegistrationExpiredError("Registration expired. Register again.")
        pending = json.loads(raw)
        password_hash = pending["password_hash"]
        first_name, last_name = pending.get("first_name"), pending.get("last_name")

        user = await self.db.scalar(select(User).where(User.email == normalized))
        is_new_user = user is None
        if user is None:
            user = await create_user(
                self.db, email=normalized, first_name=first_name, last_name=last_name
            )
            NotificationSender(self.db).welcome(user.id, user.display_name)
        else:
            if user.email_verified:  # verified since registering: same answer as register
                raise EmailTakenError("An account with this email exists. Sign in instead.")
            self._ensure_active(user)
            user.email_verified = True
            fill_names(user, first_name=first_name, last_name=last_name)
        replaced = await self._set_password_hash(user, password_hash)
        if replaced:
            NotificationSender(self.db).password_changed(user.id)
        tokens = await SessionManager(self.db).issue_tokens(
            user=user, device_info=device_info, ip_address=ip_address
        )
        return PasswordSignInResult(tokens=tokens, user=user, is_new_user=is_new_user)

    # ── Login ────────────────────────────────────────────────────────────────────

    async def login(
        self, *, email: str, password: str, device_info: str | None, ip_address: str | None
    ) -> PasswordSignInResult:
        """Refused for an IP after LOGIN_IP_MAX_ATTEMPTS failed sign-ins in the window, and
        for an email after LOGIN_MAX_FAILURES; successful sign-ins never count."""
        normalized = normalize_email(email)
        await self._check_ip(ip_address)
        lock_ttl = int(await self.redis.ttl(f"{_LOCK_PREFIX}:{normalized}"))
        if lock_ttl > 0:
            raise AccountLockedError(lock_ttl)

        user = await self.db.scalar(select(User).where(User.email == normalized))
        provider = await self._password_provider(user) if user is not None else None
        stored_hash = provider.password_hash if provider is not None else None
        if not verify_password(stored_hash, password):
            await self._record_failure(normalized)
            await self._record_ip_failure(ip_address)
            raise InvalidCredentialsError("Email or password is incorrect.")

        assert user is not None and provider is not None and stored_hash is not None
        await self.redis.delete(f"{_FAILS_PREFIX}:{normalized}")
        self._ensure_active(user)
        if needs_rehash(stored_hash):
            provider.password_hash = hash_password(password)
        tokens = await SessionManager(self.db).issue_tokens(
            user=user, device_info=device_info, ip_address=ip_address
        )
        return PasswordSignInResult(tokens=tokens, user=user, is_new_user=False)

    # ── Reset ────────────────────────────────────────────────────────────────────

    async def request_reset(self, email: str) -> None:
        """Email a one-time reset link if a verified account exists. Never reveals which."""
        normalized = normalize_email(email)
        user = await self.db.scalar(select(User).where(User.email == normalized))
        if user is None or not user.email_verified or user.status != UserStatus.ACTIVE:
            return
        await self.reset_limiter.consume(normalized)
        token = secrets.token_urlsafe(32)
        await self.redis.set(
            _reset_key(token), str(user.id), ex=settings.PASSWORD_RESET_EXPIRE_SECONDS
        )
        reset_url = f"{settings.FRONTEND_URL.rstrip('/')}/reset-password?token={token}"
        NotificationSender.password_reset(
            normalized, reset_url, settings.PASSWORD_RESET_EXPIRE_SECONDS // 60
        )

    async def reset(self, token: str, new_password: str) -> User:
        """Use a reset link: set the password, unlock, sign out everywhere."""
        user_id = await self.redis.getdel(_reset_key(token))
        if user_id is None:
            raise InvalidResetTokenError("This reset link is invalid or has expired.")
        user = await self.db.get(User, uuid.UUID(user_id))
        if user is None:
            raise InvalidResetTokenError("This reset link is invalid or has expired.")
        await check_password_policy(new_password, email=user.email)
        await self._set_password_hash(user, hash_password(new_password))
        await self.redis.delete(f"{_LOCK_PREFIX}:{user.email}", f"{_FAILS_PREFIX}:{user.email}")
        await SessionManager(self.db).revoke_all_user_sessions(user.id, reason="password_reset")
        NotificationSender(self.db).password_changed(user.id)
        return user

    # ── Change ───────────────────────────────────────────────────────────────────

    async def change(
        self,
        user: User,
        *,
        current_password: str | None,
        new_password: str,
        current_session_id: str | None,
    ) -> None:
        """Change the password while signed in; other sessions are signed out.

        An account without a password uses `start_set` / `set_with_code` instead.
        """
        provider = await self._password_provider(user)
        if provider is None or not provider.password_hash:
            raise PasswordNotSetError("This account has no password yet. Set one instead.")
        if not current_password or not verify_password(provider.password_hash, current_password):
            raise InvalidCredentialsError("The current password is incorrect.")
        await check_password_policy(new_password, email=user.email)
        await self._set_password_hash(user, hash_password(new_password))
        await SessionManager(self.db).revoke_all_user_sessions(
            user.id, reason="password_changed", except_session_id=current_session_id
        )
        NotificationSender(self.db).password_changed(user.id)

    # ── Set (accounts without a password, D-95) ───────────────────────────────────

    async def has_password(self, user: User) -> bool:
        """Whether the account can sign in with a password."""
        provider = await self._password_provider(user)
        return provider is not None and bool(provider.password_hash)

    async def start_set(self, user: User) -> None:
        """Email a code that proves the signed-in user owns the address."""
        if await self.has_password(user):
            raise PasswordAlreadySetError("This account has a password. Change it instead.")
        await self.set_limiter.consume(user.email)
        code = generate_otp_code()
        await self.set_codes.store_code(user.email, code)
        NotificationSender.security_code(
            user.email, code, "set a password", settings.EMAIL_OTP_EXPIRE_SECONDS // 60
        )

    async def set_with_code(
        self, user: User, *, code: str, new_password: str, current_session_id: str | None
    ) -> None:
        """Correct code: the first password is set; other sessions are signed out."""
        if await self.has_password(user):
            raise PasswordAlreadySetError("This account has a password. Change it instead.")
        await check_password_policy(new_password, email=user.email)
        await self.set_codes.verify_code(user.email, code)  # raises OTPError
        await self._set_password_hash(user, hash_password(new_password))
        await SessionManager(self.db).revoke_all_user_sessions(
            user.id, reason="password_set", except_session_id=current_session_id
        )
        NotificationSender(self.db).password_changed(user.id)

    # ── Helpers ──────────────────────────────────────────────────────────────────

    async def _password_provider(self, user: User) -> UserAuthProvider | None:
        provider: UserAuthProvider | None = await self.db.scalar(
            select(UserAuthProvider).where(
                UserAuthProvider.user_id == user.id,
                UserAuthProvider.provider == AuthProviderType.PASSWORD,
            )
        )
        return provider

    async def _set_password_hash(self, user: User, password_hash: str) -> bool:
        """Store the hash on the PASSWORD provider; True if one was replaced."""
        provider = await self._password_provider(user)
        if provider is None:
            self.db.add(
                UserAuthProvider(
                    user_id=user.id,
                    provider=AuthProviderType.PASSWORD,
                    provider_user_id=user.email,
                    provider_email=user.email,
                    password_hash=password_hash,
                    provider_data={},
                )
            )
            await self.db.flush()
            return False
        replaced = provider.password_hash is not None
        provider.password_hash = password_hash
        await self.db.flush()
        return replaced

    async def _record_failure(self, email: str) -> None:
        key = f"{_FAILS_PREFIX}:{email}"
        failures = int(await self.redis.incr(key))
        if failures == 1:
            await self.redis.expire(key, settings.LOGIN_LOCKOUT_SECONDS)
        if failures >= settings.LOGIN_MAX_FAILURES:
            await self.redis.set(f"{_LOCK_PREFIX}:{email}", "1", ex=settings.LOGIN_LOCKOUT_SECONDS)
            await self.redis.delete(key)

    async def _check_ip(self, ip_address: str | None) -> None:
        """Refuse an IP that already failed LOGIN_IP_MAX_ATTEMPTS times in the window."""
        if not ip_address:
            return
        key = f"{_IP_PREFIX}:{ip_address}"
        failures = int(await self.redis.get(key) or 0)
        if failures >= settings.LOGIN_IP_MAX_ATTEMPTS:
            raise AccountLockedError(
                int(await self.redis.ttl(key)) or settings.LOGIN_IP_WINDOW_SECONDS
            )

    async def _record_ip_failure(self, ip_address: str | None) -> None:
        if not ip_address:
            return
        key = f"{_IP_PREFIX}:{ip_address}"
        if int(await self.redis.incr(key)) == 1:
            await self.redis.expire(key, settings.LOGIN_IP_WINDOW_SECONDS)

    @staticmethod
    def _ensure_active(user: User) -> None:
        if user.status != UserStatus.ACTIVE:
            raise AccountUnavailableError("This account is not active.")
