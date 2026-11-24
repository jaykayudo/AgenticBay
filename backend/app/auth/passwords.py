"""Password hashing (argon2id), policy and the breached-password check (D-29)."""

from __future__ import annotations

import hashlib
import logging

import httpx
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import settings

logger = logging.getLogger(__name__)

_hasher = PasswordHasher()  # argon2id with the library's current recommended parameters
# Verified when the account has no password, so a missing account takes as long as a wrong one.
_DUMMY_HASH = _hasher.hash("agentic-bay-timing-equaliser")
MAX_LENGTH = 128
HIBP_RANGE_URL = "https://api.pwnedpasswords.com/range/"


class PasswordPolicyError(ValueError):
    """The password is too short, too long, the email itself, or known to be breached."""


def hash_password(password: str) -> str:
    """argon2id hash of the password."""
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Constant-effort check; a missing hash still costs one verification."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """True when the hash uses older parameters and should be replaced at next login."""
    return _hasher.check_needs_rehash(password_hash)


async def is_breached(password: str) -> bool:
    """HIBP k-anonymity lookup: only the first 5 hex chars of the SHA-1 leave the server.

    Fails open (returns False) if the API can't be reached, so an outage never blocks sign-up.
    """
    digest = hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(HIBP_RANGE_URL + prefix, headers={"Add-Padding": "true"})
            response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("Breached-password check unavailable: %s", exc)
        return False
    for line in response.text.splitlines():
        candidate, _, count = line.partition(":")
        if candidate.strip() == suffix and int(count or 0) > 0:
            return True
    return False


async def check_password_policy(password: str, *, email: str) -> None:
    """Raise PasswordPolicyError unless the password is acceptable for this account."""
    if len(password) < settings.PASSWORD_MIN_LENGTH:
        raise PasswordPolicyError(f"Use at least {settings.PASSWORD_MIN_LENGTH} characters.")
    if len(password) > MAX_LENGTH:
        raise PasswordPolicyError(f"Use at most {MAX_LENGTH} characters.")
    if password.strip().lower() == email.strip().lower():
        raise PasswordPolicyError("The password can't be your email address.")
    if settings.PASSWORD_BREACH_CHECK_ENABLED and await is_breached(password):
        raise PasswordPolicyError(
            "This password appears in a known data breach. Choose a different one."
        )
