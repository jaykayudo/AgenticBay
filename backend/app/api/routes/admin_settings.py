"""Platform settings for admins (D-46, D-60).

Every role reads. Money settings change only by FINANCE or SUPERADMIN; the rest
by OPS or SUPERADMIN. Every change is validated, kept in history and audited.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import audit
from app.admin.deps import AdminContext, require_admin
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.core.platform_settings import (
    INVOICE_MIN_AMOUNT,
    Setting,
    SettingScope,
    SettingValidationError,
    UnknownSettingError,
    platform_settings,
)
from app.models.admin import AdminRole
from app.models.platform_settings import PlatformSetting, PlatformSettingHistory
from app.payments.network_fees import NetworkFeeError, active_fees, check_minimums

router = APIRouter(route_class=CommittingRoute, prefix="/admin/settings", tags=["admin"])

WRITERS: dict[SettingScope, frozenset[AdminRole]] = {
    SettingScope.MONEY: frozenset({AdminRole.FINANCE, AdminRole.SUPERADMIN}),
    SettingScope.OPERATIONS: frozenset({AdminRole.OPS, AdminRole.SUPERADMIN}),
}


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class SettingRead(APIModel):
    key: str
    value: Any
    default: Any
    is_default: bool = Field(alias="isDefault")
    description: str
    scope: SettingScope
    can_edit: bool = Field(alias="canEdit")
    updated_by: UUID | None = Field(alias="updatedBy")
    updated_at: datetime | None = Field(alias="updatedAt")


class SettingUpdate(APIModel):
    value: Any
    reason: str = Field(min_length=3, max_length=500)


class SettingHistoryRead(APIModel):
    old_value: Any = Field(alias="oldValue")
    new_value: Any = Field(alias="newValue")
    changed_by: UUID | None = Field(alias="changedBy")
    changed_at: datetime = Field(alias="changedAt")
    reason: str | None


def _lookup(key: str) -> Setting[Any]:
    try:
        return platform_settings.lookup(key)
    except UnknownSettingError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown setting {key}.") from exc


def _read(setting: Setting[Any], row: PlatformSetting | None, role: AdminRole) -> SettingRead:
    return SettingRead(
        key=setting.key,
        value=setting.default if row is None else row.value,
        default=setting.default,
        isDefault=row is None,
        description=setting.description,
        scope=setting.scope,
        canEdit=role in WRITERS[setting.scope],
        updatedBy=row.updated_by if row else None,
        updatedAt=row.updated_at if row else None,
    )


@router.get("", response_model=list[SettingRead])
async def list_settings(
    context: AdminContext = Depends(require_admin()),
    db: AsyncSession = Depends(get_session),
) -> list[SettingRead]:
    """Every declared setting with its current value; `canEdit` reflects your role."""
    rows = {row.key: row for row in await db.scalars(select(PlatformSetting))}
    return [
        _read(setting, rows.get(setting.key), context.admin.role)
        for setting in platform_settings.declared()
    ]


@router.put("/{key}", response_model=SettingRead)
async def update_setting(
    key: str,
    payload: SettingUpdate,
    context: AdminContext = Depends(require_admin()),
    db: AsyncSession = Depends(get_session),
) -> SettingRead:
    """Change one setting (role rules by scope); the reason is kept in history."""
    setting = _lookup(key)
    if context.admin.role not in WRITERS[setting.scope]:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"{context.admin.role.value} can't change {setting.scope.value} settings.",
        )
    before = await platform_settings.get(db, setting)
    try:
        validated = setting.validate(payload.value)
    except SettingValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    if setting is INVOICE_MIN_AMOUNT:
        try:  # every minimum must stay above its network fee (D-46)
            check_minimums(validated, await active_fees(db))
        except NetworkFeeError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    # Staged before set(), which commits: the audit row and the change land together.
    audit.record(
        db,
        actor_id=context.admin.id,
        action="setting.update",
        target_type="setting",
        target_id=key,
        before={"value": before},
        after={"value": validated, "reason": payload.reason},
        ip=context.ip,
    )
    await platform_settings.set(db, setting, validated, by=context.admin.id, reason=payload.reason)
    row = await db.get(PlatformSetting, key)
    return _read(setting, row, context.admin.role)


@router.get("/{key}/history", response_model=list[SettingHistoryRead])
async def setting_history(
    key: str,
    limit: int = Query(default=50, ge=1, le=200),
    context: AdminContext = Depends(require_admin()),
    db: AsyncSession = Depends(get_session),
) -> list[SettingHistoryRead]:
    """Changes to one setting, newest first."""
    del context
    _lookup(key)
    rows = await db.scalars(
        select(PlatformSettingHistory)
        .where(PlatformSettingHistory.key == key)
        .order_by(PlatformSettingHistory.changed_at.desc())
        .limit(limit)
    )
    return [
        SettingHistoryRead(
            oldValue=row.old_value,
            newValue=row.new_value,
            changedBy=row.changed_by,
            changedAt=row.changed_at,
            reason=row.reason,
        )
        for row in rows
    ]
