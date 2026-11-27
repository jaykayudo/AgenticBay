"""Address formats of the three chains, as pure functions (no network).

- Arc (EVM): `0x` + 20 bytes from keccak256(public key); EIP-55 checksum
- Solana: base58 of the 32-byte ed25519 public key
- Stellar: StrKey `G…` (version byte 6 << 3, the key, CRC16-XModem, base32), and
  muxed `M…` (version byte 12 << 3, the key, then the 64-bit id big-endian)
"""

from __future__ import annotations

import base64
import re

from eth_utils.address import to_checksum_address
from eth_utils.crypto import keccak

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58_ALPHABET)}
_EVM = re.compile(r"^0x[0-9a-fA-F]{40}$")
_STELLAR_ACCOUNT_VERSION = 6 << 3  # "G"
_STELLAR_MUXED_VERSION = 12 << 3  # "M"


class AddressFormatError(ValueError):
    """The string isn't a well-formed address for the chain."""


# ── EVM ───────────────────────────────────────────────────────────────────────


def evm_address(public_key: bytes) -> str:
    """The checksummed address of an uncompressed secp256k1 public key (65 or 64 bytes)."""
    raw = public_key[1:] if len(public_key) == 65 else public_key
    if len(raw) != 64:
        raise AddressFormatError("an uncompressed secp256k1 public key is 64 bytes")
    return str(to_checksum_address(keccak(raw)[-20:]))


def normalize_evm(address: str) -> str:
    """The EIP-55 form of an EVM address. Mixed case must already be a valid checksum."""
    if not _EVM.match(address):
        raise AddressFormatError("an Arc address is 0x followed by 40 hex characters")
    checksummed = str(to_checksum_address(address))
    body = address[2:]
    if body != body.lower() and body != body.upper() and address != checksummed:
        raise AddressFormatError("the address's checksum (letter case) is wrong")
    return checksummed


# ── base58 / Solana ───────────────────────────────────────────────────────────


def b58encode(data: bytes) -> str:
    """Bitcoin-alphabet base58."""
    number = int.from_bytes(data, "big")
    out = ""
    while number:
        number, rem = divmod(number, 58)
        out = _B58_ALPHABET[rem] + out
    pad = len(data) - len(data.lstrip(b"\0"))
    return "1" * pad + out


def b58decode(text: str) -> bytes:
    """Inverse of `b58encode`."""
    number = 0
    for char in text:
        if char not in _B58_INDEX:
            raise AddressFormatError(f"{char!r} is not a base58 character")
        number = number * 58 + _B58_INDEX[char]
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    pad = len(text) - len(text.lstrip("1"))
    return b"\0" * pad + body


def solana_address(public_key: bytes) -> str:
    """The address of a 32-byte ed25519 public key."""
    if len(public_key) != 32:
        raise AddressFormatError("an ed25519 public key is 32 bytes")
    return b58encode(public_key)


def normalize_solana(address: str) -> str:
    """The address itself, if it decodes to 32 bytes."""
    if not 32 <= len(address) <= 44:
        raise AddressFormatError("a Solana address is 32 to 44 base58 characters")
    if len(b58decode(address)) != 32:
        raise AddressFormatError("a Solana address decodes to a 32-byte public key")
    return address


# ── Stellar StrKey ────────────────────────────────────────────────────────────


def crc16_xmodem(data: bytes) -> int:
    """CRC16-XModem, as StrKey uses."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


def stellar_address(public_key: bytes) -> str:
    """The `G…` account id of a 32-byte ed25519 public key."""
    if len(public_key) != 32:
        raise AddressFormatError("an ed25519 public key is 32 bytes")
    payload = bytes([_STELLAR_ACCOUNT_VERSION]) + public_key
    checksum = crc16_xmodem(payload).to_bytes(2, "little")
    return base64.b32encode(payload + checksum).decode().rstrip("=")


def normalize_stellar(address: str) -> str:
    """The account id itself, if its version byte and checksum are right."""
    if len(address) != 56 or not address.startswith("G"):
        raise AddressFormatError("a Stellar account id is 56 characters starting with G")
    try:
        raw = base64.b32decode(address + "=" * (-len(address) % 8))
    except ValueError as exc:
        raise AddressFormatError("a Stellar account id is base32") from exc
    payload, checksum = raw[:-2], raw[-2:]
    if payload[0] != _STELLAR_ACCOUNT_VERSION or len(payload) != 33:
        raise AddressFormatError("not a Stellar account id (wrong version byte)")
    if crc16_xmodem(payload).to_bytes(2, "little") != checksum:
        raise AddressFormatError("the Stellar account id's checksum is wrong")
    return address


def _strkey(version: int, body: bytes) -> str:
    payload = bytes([version]) + body
    checksum = crc16_xmodem(payload).to_bytes(2, "little")
    return base64.b32encode(payload + checksum).decode().rstrip("=")


def stellar_muxed_address(account: str, muxed_id: int) -> str:
    """The `M…` address of account `G…` with a 64-bit muxed id (SEP-23)."""
    normalize_stellar(account)
    if not 0 <= muxed_id < 2**64:
        raise AddressFormatError("a muxed id is an unsigned 64-bit integer")
    key = base64.b32decode(account + "=" * (-len(account) % 8))[1:33]
    return _strkey(_STELLAR_MUXED_VERSION, key + muxed_id.to_bytes(8, "big"))


def parse_stellar_muxed(address: str) -> tuple[str, int]:
    """`M…` → (the `G…` account, the muxed id)."""
    if len(address) != 69 or not address.startswith("M"):
        raise AddressFormatError("a muxed Stellar address is 69 characters starting with M")
    try:
        raw = base64.b32decode(address + "=" * (-len(address) % 8))
    except ValueError as exc:
        raise AddressFormatError("a muxed Stellar address is base32") from exc
    payload, checksum = raw[:-2], raw[-2:]
    if payload[0] != _STELLAR_MUXED_VERSION or len(payload) != 41:
        raise AddressFormatError("not a muxed Stellar address (wrong version byte)")
    if crc16_xmodem(payload).to_bytes(2, "little") != checksum:
        raise AddressFormatError("the muxed address's checksum is wrong")
    return stellar_address(payload[1:33]), int.from_bytes(payload[33:41], "big")
