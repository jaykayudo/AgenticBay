"""Symmetric encryption for secrets at rest (C-4): AES-256-GCM under KEY_MASTER_KEY.

Used for admin TOTP secrets now and by Phase 6's LocalKeyManager. Every ciphertext
is bound to a context string (for example `admin_totp:<admin id>`) as associated
data, so a value copied into another row or another use fails to decrypt.

Token format: `v1.<base64url(nonce ‖ ciphertext ‖ tag)>`. The version prefix leaves
room for key rotation; a real KMS replaces the env key before mainnet (D-58).
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings

_VERSION = "v1"
_NONCE_BYTES = 12
_KEY_BYTES = 32


class CryptoConfigError(RuntimeError):
    """KEY_MASTER_KEY is missing or not a base64url-encoded 32-byte key."""


class DecryptionError(ValueError):
    """The token is malformed, was encrypted under another key, or for another context."""


def generate_master_key() -> str:
    """A new random master key, base64url-encoded (put it in KEY_MASTER_KEY)."""
    return base64.urlsafe_b64encode(os.urandom(_KEY_BYTES)).decode()


def _key(raw: str | None = None) -> bytes:
    value = settings.KEY_MASTER_KEY if raw is None else raw
    if not value:
        raise CryptoConfigError(
            "KEY_MASTER_KEY is not set; generate one with "
            "`uv run python -m app.cli keys generate-master-key`"
        )
    try:
        key = base64.urlsafe_b64decode(value.encode())
    except (binascii.Error, ValueError) as exc:
        raise CryptoConfigError("KEY_MASTER_KEY is not valid base64url") from exc
    if len(key) != _KEY_BYTES:
        raise CryptoConfigError(f"KEY_MASTER_KEY must decode to {_KEY_BYTES} bytes")
    return key


def check_master_key(raw: str) -> None:
    """Raise CryptoConfigError unless `raw` is a valid master key."""
    _key(raw)


def encrypt(plaintext: bytes, *, context: str, master_key: str | None = None) -> str:
    """Encrypt `plaintext` for `context`; returns a self-describing token string."""
    nonce = os.urandom(_NONCE_BYTES)
    sealed = AESGCM(_key(master_key)).encrypt(nonce, plaintext, context.encode())
    return f"{_VERSION}.{base64.urlsafe_b64encode(nonce + sealed).decode()}"


def decrypt(token: str, *, context: str, master_key: str | None = None) -> bytes:
    """Decrypt a token produced by `encrypt` for the same `context`."""
    version, _, body = token.partition(".")
    if version != _VERSION or not body:
        raise DecryptionError("unknown ciphertext format")
    try:
        raw = base64.urlsafe_b64decode(body.encode())
    except (binascii.Error, ValueError) as exc:
        raise DecryptionError("ciphertext is not valid base64url") from exc
    if len(raw) <= _NONCE_BYTES:
        raise DecryptionError("ciphertext is too short")
    try:
        return AESGCM(_key(master_key)).decrypt(
            raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], context.encode()
        )
    except InvalidTag as exc:
        raise DecryptionError("ciphertext does not match the key or context") from exc
