"""AES-256-GCM secrets at rest (C-4)."""

from __future__ import annotations

import pytest

from app.core.crypto import (
    CryptoConfigError,
    DecryptionError,
    decrypt,
    encrypt,
    generate_master_key,
)

KEY = generate_master_key()


def test_round_trip_for_the_same_context() -> None:
    token = encrypt(b"JBSWY3DPEHPK3PXP", context="admin_totp:1", master_key=KEY)
    assert token.startswith("v1.")
    assert decrypt(token, context="admin_totp:1", master_key=KEY) == b"JBSWY3DPEHPK3PXP"


def test_each_encryption_uses_a_fresh_nonce() -> None:
    assert encrypt(b"x", context="c", master_key=KEY) != encrypt(b"x", context="c", master_key=KEY)


def test_another_context_cannot_decrypt() -> None:
    token = encrypt(b"secret", context="admin_totp:1", master_key=KEY)
    with pytest.raises(DecryptionError):
        decrypt(token, context="admin_totp:2", master_key=KEY)


def test_another_key_cannot_decrypt() -> None:
    token = encrypt(b"secret", context="c", master_key=KEY)
    with pytest.raises(DecryptionError):
        decrypt(token, context="c", master_key=generate_master_key())


@pytest.mark.parametrize("token", ["", "v2.abc", "v1.", "v1.!!!", "v1.AAAA"])
def test_malformed_tokens_are_rejected(token: str) -> None:
    with pytest.raises(DecryptionError):
        decrypt(token, context="c", master_key=KEY)


@pytest.mark.parametrize("bad_key", ["", "not-base64!", "c2hvcnQ="])
def test_bad_master_keys_are_configuration_errors(bad_key: str) -> None:
    with pytest.raises(CryptoConfigError):
        encrypt(b"x", context="c", master_key=bad_key)
