"""Money as integer base units (D-07). No floats anywhere in app/payments.

`Money(amount_base, token)`: `amount_base` is an `int` of the token's smallest
unit (6 decimals for USDC: 1 USDC = 1_000_000). Amounts cross the wire as decimal
strings (`format_amount` / `parse_amount`); columns are NUMERIC(78,0).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from app.payments.core.tokens import TokenRef

_AMOUNT = re.compile(r"^(0|[1-9]\d*)(\.\d+)?$")


class MoneyError(ValueError):
    """An amount is malformed, negative, too precise, or mixes tokens."""


@dataclass(frozen=True)
class Money:
    """An exact amount of one token."""

    amount_base: int
    token: TokenRef

    def __post_init__(self) -> None:
        if isinstance(self.amount_base, bool) or not isinstance(self.amount_base, int):
            raise MoneyError(f"amount_base must be an int, got {type(self.amount_base).__name__}")
        if self.amount_base < 0:
            raise MoneyError("amounts are never negative")

    def _same(self, other: Money) -> None:
        if other.token != self.token:
            raise MoneyError(f"can't combine {self.token} with {other.token}")

    def __add__(self, other: Money) -> Money:
        self._same(other)
        return Money(self.amount_base + other.amount_base, self.token)

    def __sub__(self, other: Money) -> Money:
        self._same(other)
        return Money(self.amount_base - other.amount_base, self.token)

    def __lt__(self, other: Money) -> bool:
        self._same(other)
        return self.amount_base < other.amount_base

    def __le__(self, other: Money) -> bool:
        self._same(other)
        return self.amount_base <= other.amount_base

    @classmethod
    def zero(cls, token: TokenRef) -> Money:
        """No money of `token`."""
        return cls(0, token)

    def __str__(self) -> str:
        return f"{format_amount(self)} {self.token.symbol.value}"


def format_amount(money: Money) -> str:
    """The amount as a decimal string without trailing zeros: 1500000 (6 dp) → "1.5"."""
    decimals = money.token.decimals
    if decimals == 0:
        return str(money.amount_base)
    whole, frac = divmod(money.amount_base, 10**decimals)
    frac_text = str(frac).rjust(decimals, "0").rstrip("0")
    return f"{whole}.{frac_text}" if frac_text else str(whole)


def parse_amount(text: str, token: TokenRef) -> Money:
    """A decimal string as Money. Refuses floats, signs, exponents and extra precision."""
    if not isinstance(text, str):
        raise MoneyError("amounts are decimal strings, never numbers")
    value = text.strip()
    if not _AMOUNT.match(value):
        raise MoneyError(f"{text!r} is not a plain decimal amount")
    whole, _, frac = value.partition(".")
    if len(frac) > token.decimals:
        raise MoneyError(f"{token} has {token.decimals} decimals; {text!r} has more")
    return Money(int(whole) * 10**token.decimals + int(frac.ljust(token.decimals, "0") or 0), token)


def from_decimal(value: Decimal, token: TokenRef) -> Money:
    """A database NUMERIC(78,0) value of base units as Money."""
    if value != value.to_integral_value():
        raise MoneyError(f"base units are whole numbers, got {value}")
    return Money(int(value), token)
