"""Money (D-07) and address formats. No floats anywhere in app/payments."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from hypothesis import given
from hypothesis import strategies as st

from app.payments.core.encoding import (
    AddressFormatError,
    b58decode,
    b58encode,
    evm_address,
    normalize_evm,
    normalize_solana,
    normalize_stellar,
    solana_address,
    stellar_address,
)
from app.payments.core.enums import Chain, TokenSymbol
from app.payments.core.money import Money, MoneyError, format_amount, parse_amount
from app.payments.core.tokens import TokenRef

PAYMENTS = Path(__file__).resolve().parents[2] / "app" / "payments"


def token(decimals: int) -> TokenRef:
    return TokenRef(Chain.ARC, TokenSymbol.USDC, decimals)


# ── Money ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("decimals", [6, 7, 9, 18])
@given(amount=st.integers(min_value=0, max_value=10**40))
def test_format_and_parse_round_trip(decimals: int, amount: int) -> None:
    money = Money(amount, token(decimals))
    assert parse_amount(format_amount(money), money.token) == money


@pytest.mark.parametrize("decimals", [6, 7, 9, 18])
@given(whole=st.integers(0, 10**12), frac=st.integers(0, 10**6 - 1))
def test_parse_matches_the_decimal_meaning(decimals: int, whole: int, frac: int) -> None:
    text = f"{whole}.{str(frac).rjust(6, '0')}"
    money = parse_amount(text, token(decimals))
    assert money.amount_base == whole * 10**decimals + frac * 10 ** (decimals - 6)


@pytest.mark.parametrize(
    "bad", ["1e6", "-1", "+1", "1.", ".5", "01", "1,5", "abc", "", " ", "1.1234567"]
)
def test_parse_refuses_anything_but_plain_decimals(bad: str) -> None:
    with pytest.raises(MoneyError):
        parse_amount(bad, token(6))


def test_parse_refuses_numbers() -> None:
    with pytest.raises(MoneyError):
        parse_amount(1.5, token(6))  # type: ignore[arg-type]


def test_money_refuses_floats_negatives_and_mixed_tokens() -> None:
    with pytest.raises(MoneyError):
        Money(1.0, token(6))  # type: ignore[arg-type]
    with pytest.raises(MoneyError):
        Money(-1, token(6))
    with pytest.raises(MoneyError):
        Money(1, token(6)) + Money(1, token(7))
    assert format_amount(Money(1_500_000, token(6))) == "1.5"
    assert format_amount(Money(7, token(0))) == "7"


def test_no_float_is_used_for_amounts_in_app_payments() -> None:
    """No float literal and no float() call anywhere in app/payments (D-07)."""
    offenders = []
    for path in PAYMENTS.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, float):
                offenders.append(f"{path.name}:{node.lineno} float literal")
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "float":
                offenders.append(f"{path.name}:{node.lineno} float()")
    assert offenders == []


# ── Address formats ───────────────────────────────────────────────────────────


def test_evm_address_of_private_key_one() -> None:
    public = (
        ec.derive_private_key(1, ec.SECP256K1())
        .public_key()
        .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )
    assert evm_address(public) == "0x7E5F4552091A69125d5DfCb7b8C2659029395Bdf"


def test_evm_checksums() -> None:
    good = "0x7E5F4552091A69125d5DfCb7b8C2659029395Bdf"
    assert normalize_evm(good.lower()) == good
    with pytest.raises(AddressFormatError, match="checksum"):
        normalize_evm("0x7e5F4552091A69125d5DfCb7b8C2659029395Bdf")
    with pytest.raises(AddressFormatError):
        normalize_evm("0x1234")


@given(st.binary(min_size=0, max_size=64))
def test_base58_round_trip(data: bytes) -> None:
    assert b58decode(b58encode(data)) == data


def test_solana_addresses() -> None:
    assert solana_address(bytes(32)) == "11111111111111111111111111111111"
    assert normalize_solana("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v")
    with pytest.raises(AddressFormatError):
        normalize_solana("0OIl" * 9)


def test_stellar_strkey() -> None:
    assert stellar_address(bytes(32)) == "GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAWHF"
    issuer = "GA5ZSEJYB37JRC5AVCIA5MOP4RHTM335X2KGX3IHOJAPP5RE34K4KZVN"
    assert normalize_stellar(issuer) == issuer
    broken = issuer[:-1] + ("A" if issuer[-1] != "A" else "B")
    with pytest.raises(AddressFormatError):
        normalize_stellar(broken)


@given(st.binary(min_size=32, max_size=32))
def test_stellar_addresses_validate(public: bytes) -> None:
    assert normalize_stellar(stellar_address(public))
