"""The caller's own payment limits (D-26, GAP-AUTH-05), enforced in code by `pay_invoice`.

- `per_job_limit`, `daily_limit`: payments above them are refused.
- `auto_pay_enabled`, `auto_pay_max_per_job`, `auto_pay_max_per_day`, `confirm_above`:
  above these the assistant can't pay alone; the user confirms in the app.

Amounts are USDC decimal strings; null removes a limit.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.models.users import User

router = APIRouter(prefix="/me", tags=["me"])

_USDC = r"^(0|[1-9]\d{0,13})(\.\d{1,6})?$"
_FIELDS = (
    "per_job_limit",
    "daily_limit",
    "confirm_above",
    "auto_pay_max_per_job",
    "auto_pay_max_per_day",
)


class LimitsUpdate(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    per_job_limit: str | None = Field(default=None, alias="perJobLimit", pattern=_USDC)
    daily_limit: str | None = Field(default=None, alias="dailyLimit", pattern=_USDC)
    confirm_above: str | None = Field(default=None, alias="confirmAbove", pattern=_USDC)
    auto_pay_enabled: bool | None = Field(default=None, alias="autoPayEnabled")
    auto_pay_max_per_job: str | None = Field(default=None, alias="autoPayMaxPerJob", pattern=_USDC)
    auto_pay_max_per_day: str | None = Field(default=None, alias="autoPayMaxPerDay", pattern=_USDC)


def serialize_limits(user: User) -> dict[str, Any]:
    """The user's limits as decimal strings (null: no limit)."""

    def text(value: Decimal | None) -> str | None:
        return None if value is None else format(value.normalize(), "f")

    return {
        "perJobLimit": text(user.per_job_limit),
        "dailyLimit": text(user.daily_limit),
        "confirmAbove": text(user.confirm_above),
        "autoPayEnabled": user.auto_pay_enabled,
        "autoPayMaxPerJob": text(user.auto_pay_max_per_job),
        "autoPayMaxPerDay": text(user.auto_pay_max_per_day),
    }


@router.get("/limits")
async def get_limits(user: User = Depends(get_caller_user)) -> dict[str, Any]:
    """The caller's payment limits."""
    return serialize_limits(user)


@router.patch("/limits")
async def update_limits(
    payload: LimitsUpdate,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Change some limits (fields left out keep their value; null removes a limit)."""
    changes = payload.model_dump(exclude_unset=True)
    row = await db.get(User, user.id)
    assert row is not None
    if "auto_pay_enabled" in changes and changes["auto_pay_enabled"] is not None:
        row.auto_pay_enabled = bool(changes["auto_pay_enabled"])
    for name in _FIELDS:
        if name in changes:
            value = changes[name]
            setattr(row, name, None if value is None else Decimal(value))
    await db.commit()
    return serialize_limits(row)
