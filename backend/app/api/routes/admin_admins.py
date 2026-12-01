"""Admin account management (D-60) and the audit log.

SUPERADMIN only: create, re-role and deactivate OPS and FINANCE admins. Superadmins
are changed only from the server CLI, and nobody changes their own account here.
"""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import accounts
from app.admin.deps import AdminContext, require_admin
from app.admin.queries import audit_query
from app.api.deps import get_session
from app.api.routes.admin_auth import AdminRead, admin_read
from app.api.routing import CommittingRoute
from app.models.admin import AdminRole, AdminUser

router = APIRouter(route_class=CommittingRoute, prefix="/admin", tags=["admin"])

ManagedRole = Literal["OPS", "FINANCE"]
superadmin_only = require_admin(AdminRole.SUPERADMIN)


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class AdminListItem(AdminRead):
    is_active: bool = Field(alias="isActive")
    created_at: datetime = Field(alias="createdAt")


class AdminCreateRequest(APIModel):
    email: str = Field(min_length=3, max_length=255)
    role: ManagedRole


class AdminCreateResponse(APIModel):
    admin: AdminRead
    temporary_password: str = Field(alias="temporaryPassword")


class AdminRoleRequest(APIModel):
    role: ManagedRole


class AuditEntryRead(APIModel):
    id: UUID
    admin_id: UUID | None = Field(alias="adminId")
    via: str
    action: str
    target_type: str = Field(alias="targetType")
    target_id: str | None = Field(alias="targetId")
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    ip: str | None
    created_at: datetime = Field(alias="createdAt")


def _list_item(admin: AdminUser) -> AdminListItem:
    return AdminListItem(
        **admin_read(admin).model_dump(by_alias=True),
        isActive=admin.is_active,
        createdAt=admin.created_at,
    )


async def _manageable(db: AsyncSession, context: AdminContext, admin_id: UUID) -> AdminUser:
    """The target admin, if this superadmin may change it through the API."""
    try:
        target = await accounts.get_admin(db, admin_id=admin_id)
    except accounts.AdminNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    if target.id == context.admin.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't change your own admin account.")
    if target.role == AdminRole.SUPERADMIN:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Superadmins are managed only from the server CLI."
        )
    if not target.is_active:
        raise HTTPException(status.HTTP_409_CONFLICT, "This admin is already deactivated.")
    return target


@router.get("/admins", response_model=list[AdminListItem])
async def list_admins(
    context: AdminContext = Depends(superadmin_only),
    db: AsyncSession = Depends(get_session),
) -> list[AdminListItem]:
    """Every admin account, newest first."""
    del context
    admins = await db.scalars(select(AdminUser).order_by(AdminUser.created_at.desc()))
    return [_list_item(admin) for admin in admins]


@router.post("/admins", response_model=AdminCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_admin(
    payload: AdminCreateRequest,
    context: AdminContext = Depends(superadmin_only),
    db: AsyncSession = Depends(get_session),
) -> AdminCreateResponse:
    """Create an OPS or FINANCE admin with a temporary password, shown once.

    They sign in with it, enrol TOTP, and should change it at once.
    """
    temporary_password = secrets.token_urlsafe(18)
    try:
        admin = await accounts.create_admin(
            db,
            email=payload.email,
            password=temporary_password,
            role=AdminRole(payload.role),
            actor_id=context.admin.id,
            via="api",
            ip=context.ip,
        )
    except accounts.AdminExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return AdminCreateResponse(admin=admin_read(admin), temporaryPassword=temporary_password)


@router.patch("/admins/{admin_id}", response_model=AdminListItem)
async def change_admin_role(
    admin_id: UUID,
    payload: AdminRoleRequest,
    context: AdminContext = Depends(superadmin_only),
    db: AsyncSession = Depends(get_session),
) -> AdminListItem:
    """Move an admin between OPS and FINANCE."""
    target = await _manageable(db, context, admin_id)
    await accounts.set_role(
        db, target, AdminRole(payload.role), actor_id=context.admin.id, via="api", ip=context.ip
    )
    return _list_item(target)


@router.post("/admins/{admin_id}/reset-totp", response_model=AdminListItem)
async def reset_admin_totp(
    admin_id: UUID,
    context: AdminContext = Depends(superadmin_only),
    db: AsyncSession = Depends(get_session),
) -> AdminListItem:
    """Clear an OPS or FINANCE admin's TOTP and recovery codes and end their sessions;
    they enrol again at their next sign-in (a superadmin's: CLI only)."""
    target = await _manageable(db, context, admin_id)
    await accounts.reset_totp(db, target, actor_id=context.admin.id, via="api")
    await db.commit()
    return _list_item(target)


@router.delete(
    "/admins/{admin_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response
)
async def deactivate_admin(
    admin_id: UUID,
    context: AdminContext = Depends(superadmin_only),
    db: AsyncSession = Depends(get_session),
) -> Response:
    """Deactivate an OPS or FINANCE admin; their sessions end at once."""
    target = await _manageable(db, context, admin_id)
    await accounts.deactivate(db, target, actor_id=context.admin.id, via="api", ip=context.ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/audit-log", response_model=list[AuditEntryRead])
async def read_audit_log(
    admin_id: UUID | None = Query(default=None, alias="adminId"),
    action: str | None = Query(default=None, max_length=100, description="A prefix: agent."),
    target_type: str | None = Query(default=None, alias="targetType", max_length=50),
    target_id: str | None = Query(default=None, alias="targetId", max_length=100),
    via: Literal["api", "cli"] | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200, description="Action, target id or IP"),
    start: datetime | None = Query(default=None, alias="from"),
    end: datetime | None = Query(default=None, alias="to"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: AdminContext = Depends(require_admin()),
    db: AsyncSession = Depends(get_session),
) -> list[AuditEntryRead]:
    """Search the audit log. SUPERADMIN reads every entry (optionally one admin's);
    others read their own."""
    if context.admin.role != AdminRole.SUPERADMIN:
        admin_id = context.admin.id
    statement = audit_query(
        admin_id=admin_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        via=via,
        q=q,
        start=start,
        end=end,
    )
    rows = await db.scalars(statement.offset(offset).limit(limit))
    return [
        AuditEntryRead(
            id=row.id,
            adminId=row.admin_id,
            via=row.via,
            action=row.action,
            targetType=row.target_type,
            targetId=row.target_id,
            before=row.before,
            after=row.after,
            ip=row.ip,
            createdAt=row.created_at,
        )
        for row in rows
    ]
