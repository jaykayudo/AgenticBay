"""Admin account lifecycle. Superadmin changes are CLI-only (D-60); the API layer
enforces that, plus "not yourself" and "OPS/FINANCE only" (see app.admin.deps)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import audit
from app.auth.otp_store import normalize_email
from app.auth.passwords import check_password_policy, hash_password
from app.models.admin import AdminRecoveryCode, AdminRefreshToken, AdminRole, AdminUser

SUPERADMIN_SLOTS = (1, 2)


class AdminAccountError(Exception):
    """Base class for admin account failures."""


class AdminNotFoundError(AdminAccountError):
    """No admin with this id or email."""


class AdminExistsError(AdminAccountError):
    """An admin with this email already exists."""


class SuperadminLimitError(AdminAccountError):
    """Both superadmin slots are taken (D-60: at most two)."""


async def get_admin(
    db: AsyncSession, *, admin_id: uuid.UUID | None = None, email: str | None = None
) -> AdminUser:
    """Load an admin by id or email, or raise AdminNotFoundError."""
    statement = select(AdminUser)
    if admin_id is not None:
        statement = statement.where(AdminUser.id == admin_id)
    elif email is not None:
        statement = statement.where(AdminUser.email == normalize_email(email))
    else:
        raise ValueError("admin_id or email is required")
    admin = await db.scalar(statement)
    if admin is None:
        raise AdminNotFoundError("Admin not found.")
    return admin


async def _free_superadmin_slot(db: AsyncSession) -> int:
    used = set(
        await db.scalars(
            select(AdminUser.superadmin_slot).where(AdminUser.superadmin_slot.is_not(None))
        )
    )
    free = [slot for slot in SUPERADMIN_SLOTS if slot not in used]
    if not free:
        raise SuperadminLimitError("There are already two superadmins.")
    return free[0]


async def _flush(db: AsyncSession, admin: AdminUser, *, new: bool = False) -> None:
    """Write `admin` inside a savepoint, so a constraint failure undoes only this change.

    A new row is added inside the savepoint (its rollback forgets it); a failed update
    is discarded by reloading the row, so the session stays usable either way.
    """
    try:
        async with db.begin_nested():
            if new:
                db.add(admin)
            await db.flush()
    except IntegrityError as exc:
        if not new:
            await db.refresh(admin)
        message = str(exc.orig)
        if "superadmin_slot" in message:
            raise SuperadminLimitError("There are already two superadmins.") from exc
        if "email" in message:
            raise AdminExistsError("An admin with this email already exists.") from exc
        raise


async def revoke_sessions(db: AsyncSession, admin_id: uuid.UUID) -> int:
    """End every session of the admin now (their access tokens stop working too)."""
    result = await db.execute(
        update(AdminRefreshToken)
        .where(AdminRefreshToken.admin_id == admin_id, AdminRefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def create_admin(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    role: AdminRole,
    actor_id: uuid.UUID | None,
    via: str,
    ip: str | None = None,
) -> AdminUser:
    """Create an admin. A SUPERADMIN takes a free slot (none left: SuperadminLimitError)."""
    normalized = normalize_email(email)
    await check_password_policy(password, email=normalized)
    admin = AdminUser(
        email=normalized,
        password_hash=hash_password(password),
        role=role,
        superadmin_slot=await _free_superadmin_slot(db) if role == AdminRole.SUPERADMIN else None,
        is_active=True,
        failed_attempts=0,
    )
    await _flush(db, admin, new=True)
    audit.record(
        db,
        actor_id=actor_id,
        action="admin.create",
        target_type="admin",
        target_id=admin.id,
        after=audit.admin_snapshot(admin),
        ip=ip,
        via=via,
    )
    return admin


async def set_role(
    db: AsyncSession,
    admin: AdminUser,
    role: AdminRole,
    *,
    actor_id: uuid.UUID | None,
    via: str,
    ip: str | None = None,
) -> AdminUser:
    """Change an admin's role; promoting to SUPERADMIN takes a slot, demoting frees it."""
    before = audit.admin_snapshot(admin)
    if role == AdminRole.SUPERADMIN and admin.role != AdminRole.SUPERADMIN:
        admin.superadmin_slot = await _free_superadmin_slot(db)
    elif role != AdminRole.SUPERADMIN:
        admin.superadmin_slot = None
    admin.role = role
    await _flush(db, admin)
    audit.record(
        db,
        actor_id=actor_id,
        action="admin.set_role",
        target_type="admin",
        target_id=admin.id,
        before=before,
        after=audit.admin_snapshot(admin),
        ip=ip,
        via=via,
    )
    return admin


async def deactivate(
    db: AsyncSession,
    admin: AdminUser,
    *,
    actor_id: uuid.UUID | None,
    via: str,
    ip: str | None = None,
) -> AdminUser:
    """Delete means deactivate: the row stays for audit references; sessions end now.

    A deactivated superadmin becomes OPS so their slot is free for a replacement.
    """
    before = audit.admin_snapshot(admin)
    admin.is_active = False
    admin.deleted_at = datetime.now(UTC)
    if admin.role == AdminRole.SUPERADMIN:
        admin.role = AdminRole.OPS
        admin.superadmin_slot = None
    await revoke_sessions(db, admin.id)
    await _flush(db, admin)
    audit.record(
        db,
        actor_id=actor_id,
        action="admin.deactivate",
        target_type="admin",
        target_id=admin.id,
        before=before,
        after=audit.admin_snapshot(admin),
        ip=ip,
        via=via,
    )
    return admin


async def reset_totp(
    db: AsyncSession, admin: AdminUser, *, actor_id: uuid.UUID | None, via: str
) -> AdminUser:
    """Clear TOTP and recovery codes and end all sessions; the admin enrols again at next login."""
    before = audit.admin_snapshot(admin)
    admin.totp_secret_encrypted = None
    admin.totp_enabled_at = None
    await db.execute(delete(AdminRecoveryCode).where(AdminRecoveryCode.admin_id == admin.id))
    await revoke_sessions(db, admin.id)
    await _flush(db, admin)
    audit.record(
        db,
        actor_id=actor_id,
        action="admin.reset_totp",
        target_type="admin",
        target_id=admin.id,
        before=before,
        after=audit.admin_snapshot(admin),
        via=via,
    )
    return admin
