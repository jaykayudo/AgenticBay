"""admin_audit_log: every admin write records who did what, with before and after."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic_core import to_jsonable_python
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin import AdminAuditLog, AdminUser


def admin_snapshot(admin: AdminUser) -> dict[str, Any]:
    """The audited fields of an admin account (never secrets)."""
    return {
        "email": admin.email,
        "role": admin.role.value,
        "superadmin_slot": admin.superadmin_slot,
        "is_active": admin.is_active,
        "totp_enabled": admin.totp_enabled_at is not None,
    }


def record(
    db: AsyncSession,
    *,
    actor_id: uuid.UUID | None,
    action: str,
    target_type: str,
    target_id: Any = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    ip: str | None = None,
    via: str = "api",
) -> AdminAuditLog:
    """Stage an audit row in the caller's transaction (`actor_id` None means the CLI)."""
    entry = AdminAuditLog(
        admin_id=actor_id,
        via=via,
        action=action,
        target_type=target_type,
        target_id=None if target_id is None else str(target_id),
        before=to_jsonable_python(before) if before is not None else None,
        after=to_jsonable_python(after) if after is not None else None,
        ip=ip,
    )
    db.add(entry)
    return entry
