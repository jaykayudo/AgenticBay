"""Verifying Circle webhook notifications (v2), per Circle's current docs:

- `X-Circle-Signature`: the base64 ECDSA_SHA_256 signature (DER) of the **raw**
  request body; never re-serialise the JSON before checking it.
- `X-Circle-Key-Id`: the id of the public key that signed it, fetched from
  `GET /v2/notifications/publicKey/{id}` (base64 DER SubjectPublicKeyInfo) with our
  API key. A key never changes for its id, so it is cached in memory.

Fails closed: a missing header, an unknown key or a bad signature is refused.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Awaitable, Callable

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

Fetch = Callable[[str], Awaitable[str]]

_KEYS: dict[str, ec.EllipticCurvePublicKey] = {}


class CircleWebhookSignatureError(Exception):
    """The notification isn't signed by Circle (or can't be checked)."""


async def _public_key(key_id: str, fetch: Fetch) -> ec.EllipticCurvePublicKey:
    cached = _KEYS.get(key_id)
    if cached is not None:
        return cached
    try:
        der = base64.b64decode(await fetch(key_id))
        key = serialization.load_der_public_key(der)
    except (ValueError, binascii.Error, UnsupportedAlgorithm) as exc:
        raise CircleWebhookSignatureError("Circle's public key couldn't be read.") from exc
    except Exception as exc:  # noqa: BLE001 - network or HTTP errors from the fetch
        raise CircleWebhookSignatureError(f"Circle's public key {key_id} is unavailable.") from exc
    if not isinstance(key, ec.EllipticCurvePublicKey):
        raise CircleWebhookSignatureError("Circle's notification key isn't an ECDSA key.")
    _KEYS[key_id] = key
    return key


async def verify_signature(
    body: bytes, signature: str | None, key_id: str | None, *, fetch: Fetch | None = None
) -> None:
    """Raise unless `signature` is Circle's ECDSA-SHA256 signature of `body`."""
    if not signature or not key_id:
        raise CircleWebhookSignatureError("Missing X-Circle-Signature or X-Circle-Key-Id.")
    if fetch is None:
        from app.payments.providers.circle.client import CircleClient  # noqa: PLC0415

        fetch = CircleClient().notification_public_key
    key = await _public_key(key_id.strip(), fetch)
    try:
        key.verify(base64.b64decode(signature.strip()), body, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError, binascii.Error) as exc:
        raise CircleWebhookSignatureError("Invalid Circle webhook signature.") from exc


def forget_keys() -> None:
    """Drop cached keys (tests)."""
    _KEYS.clear()


__all__ = ["CircleWebhookSignatureError", "forget_keys", "verify_signature"]
