from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from app.core.config import settings


class OTPError(Exception):
    """Base exception for email OTP validation failures."""


class OTPExpiredError(OTPError):
    """Raised when an OTP is missing or has expired."""


class OTPInvalidCodeError(OTPError):
    """Raised when an OTP does not match."""


class OTPTooManyAttemptsError(OTPError):
    """Raised when too many invalid attempts invalidate the OTP."""


def normalize_email(email: str) -> str:
    return email.strip().lower()


def generate_otp_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _hash_otp(email: str, code: str, purpose: str = "otp") -> str:
    payload = f"{settings.SECRET_KEY}:{purpose}:{email}:{code}"
    return hashlib.sha256(payload.encode()).hexdigest()


class OTPStore:
    """One-time email codes. `purpose` separates code spaces (sign-in vs verification)."""

    def __init__(self, redis: Any, *, purpose: str = "otp"):
        self.redis = redis
        self.purpose = purpose

    def _key(self, email: str) -> str:
        return f"{self.purpose}:{normalize_email(email)}"

    async def store_code(self, email: str, code: str) -> None:
        normalized_email = normalize_email(email)
        payload = {"code_hash": _hash_otp(normalized_email, code, self.purpose), "attempts": 0}
        await self.redis.set(
            self._key(normalized_email),
            json.dumps(payload),
            ex=settings.EMAIL_OTP_EXPIRE_SECONDS,
        )

    async def verify_code(self, email: str, code: str) -> None:
        normalized_email = normalize_email(email)
        key = self._key(normalized_email)
        raw_payload = await self.redis.get(key)
        if raw_payload is None:
            raise OTPExpiredError("OTP code has expired. Request a new code.")

        payload = json.loads(raw_payload)
        if payload.get("locked"):
            raise OTPTooManyAttemptsError("Too many invalid attempts. Request a new code.")
        provided_hash = _hash_otp(normalized_email, code, self.purpose)
        expected_hash = str(payload["code_hash"])

        if secrets.compare_digest(provided_hash, expected_hash):
            await self.redis.delete(key)
            return

        attempts = int(payload.get("attempts", 0)) + 1
        ttl = await self.redis.ttl(key)
        if attempts >= settings.EMAIL_OTP_MAX_ATTEMPTS:
            # The code is dead, but say so (not "expired") until it would have expired.
            await self.redis.set(
                key,
                json.dumps({"locked": True}),
                ex=ttl if ttl and ttl > 0 else settings.EMAIL_OTP_EXPIRE_SECONDS,
            )
            raise OTPTooManyAttemptsError("Too many invalid attempts. Request a new code.")

        payload["attempts"] = attempts
        await self.redis.set(
            key,
            json.dumps(payload),
            ex=ttl if ttl and ttl > 0 else settings.EMAIL_OTP_EXPIRE_SECONDS,
        )
        remaining = settings.EMAIL_OTP_MAX_ATTEMPTS - attempts
        raise OTPInvalidCodeError(
            f"Invalid OTP code. {remaining} {'attempt' if remaining == 1 else 'attempts'} remaining."
        )

    async def delete_code(self, email: str) -> None:
        await self.redis.delete(self._key(email))

    async def code_exists(self, email: str) -> bool:
        """Whether a usable code is stored (a locked-out one isn't)."""
        raw = await self.redis.get(self._key(email))
        return raw is not None and not json.loads(raw).get("locked")
