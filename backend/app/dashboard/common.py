"""Shared helpers: amounts in token units, date windows, pagination."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Case, case
from sqlalchemy.sql.elements import ColumnElement

from app.models.agents import Agent
from app.payments.core.enums import Chain
from app.payments.core.money import Money, format_amount
from app.payments.registry import chain_config, configured_chains


def decimals(chain: Chain | str, token: str) -> int:
    """The token's decimals on the chain (configured chains, enabled or not)."""
    return chain_config(Chain(chain)).token(token).decimals


def to_units(chain: Chain | str, token: str, base: int | Decimal) -> Decimal:
    """Base units as a Decimal of whole tokens (2500000 → 2.5 for USDC on Arc)."""
    return Decimal(int(base)).scaleb(-decimals(chain, token))


def fmt_units(chain: Chain | str, token: str, base: int | Decimal) -> str:
    """Base units as the API's decimal string."""
    return format_amount(Money(int(base), chain_config(Chain(chain)).token(token)))


def fmt_decimal(value: Decimal) -> str:
    """A Decimal as a plain string without trailing zeros ("2.5", "0")."""
    if value == 0:
        return "0"
    text = format(value.normalize(), "f")
    return text


def usdc_amount_expr(chain_col: Any, base_col: Any) -> Case[Any]:
    """`base_col` in whole USDC for SQL filters: one CASE branch per configured chain."""
    whens = [
        (chain_col == chain, base_col * Decimal(1).scaleb(-decimals(chain, "USDC")))
        for chain in configured_chains()
    ]
    return case(*whens, else_=base_col * Decimal("0.000001"))


def day_start(value: date) -> datetime:
    """Midnight UTC of the day."""
    return datetime.combine(value, time.min, tzinfo=UTC)


def date_window(
    where: list[ColumnElement[bool]], column: Any, start: date | None, end: date | None
) -> None:
    """Add `start ≤ column < end + 1 day` (dates inclusive, UTC)."""
    if start is not None:
        where.append(column >= day_start(start))
    if end is not None:
        where.append(column < day_start(end) + timedelta(days=1))


def agent_summary(agent: Agent | None) -> dict[str, Any] | None:
    """`{id, name, avatarUrl, tier}` or None."""
    if agent is None:
        return None
    return {
        "id": str(agent.id),
        "name": agent.name,
        "avatarUrl": agent.profile_image_url,
        "tier": agent.tier.value if agent.tier else None,
    }


def iso(value: datetime | None) -> str | None:
    """ISO 8601 in UTC (naive values are UTC), or None."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)  # SQLite returns naive values
    return value.isoformat()


def aware(value: datetime | None) -> datetime | None:
    """The value with UTC attached when it has no time zone."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


@dataclass(frozen=True)
class Page:
    """Page-number pagination."""

    page: int
    page_size: int

    @property
    def offset(self) -> int:
        """Rows to skip."""
        return (self.page - 1) * self.page_size

    def meta(self, total: int, **extra: Any) -> dict[str, Any]:
        """The list response's `meta`."""
        return {
            "total": total,
            "page": self.page,
            "pageSize": self.page_size,
            "hasNext": self.page * self.page_size < total,
            **extra,
        }
