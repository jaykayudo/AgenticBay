"""Proving an external address is the user's (wallet connect, D-39).

The user signs a challenge message with their wallet:
- Arc: EIP-191 `personal_sign` (secp256k1); the signer is recovered and compared.
- Solana and Stellar: ed25519 over the message bytes, checked with the address's
  public key (Solana: base58; Stellar: the `G…` StrKey). Wallets hand signatures
  over as hex, base64 or base58; all three are accepted.
"""

from __future__ import annotations

import base64
import binascii

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from eth_account import Account
from eth_account.messages import encode_defunct

from app.payments.core.encoding import AddressFormatError, b58decode, normalize_stellar
from app.payments.core.enums import Chain


def ed25519_public_key(chain: Chain, address: str) -> bytes:
    """The 32-byte public key behind a Solana or Stellar address."""
    if chain == Chain.SOLANA:
        key = b58decode(address)
    elif chain == Chain.STELLAR:
        normalize_stellar(address)
        key = base64.b32decode(address + "=" * (-len(address) % 8))[1:33]
    else:
        raise AddressFormatError(f"{chain} addresses aren't ed25519 keys")
    if len(key) != 32:
        raise AddressFormatError("not a 32-byte ed25519 public key")
    return key


def _signature_bytes(signature: str) -> bytes | None:
    text = signature.strip().removeprefix("0x")
    for decode in (bytes.fromhex, base64.b64decode, b58decode):
        try:
            raw = decode(text)
        except (ValueError, binascii.Error, AddressFormatError):
            continue
        if len(raw) == 64:
            return raw
    return None


def verify_wallet_signature(chain: Chain, address: str, message: str, signature: str) -> bool:
    """Whether `address`'s key signed `message` (never raises on bad input)."""
    try:
        if chain == Chain.ARC:
            recovered = Account.recover_message(encode_defunct(text=message), signature=signature)
            return str(recovered).lower() == address.lower()
        raw = _signature_bytes(signature)
        if raw is None:
            return False
        Ed25519PublicKey.from_public_bytes(ed25519_public_key(chain, address)).verify(
            raw, message.encode()
        )
        return True
    except (InvalidSignature, AddressFormatError, ValueError, TypeError, binascii.Error):
        return False
    except Exception:  # noqa: BLE001 - eth_account raises assorted errors on junk input
        return False


__all__ = ["ed25519_public_key", "verify_wallet_signature"]
