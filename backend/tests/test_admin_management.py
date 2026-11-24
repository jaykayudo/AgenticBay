"""Admin management (D-60): SUPERADMIN manages OPS/FINANCE; superadmins are CLI-only."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.auth import AdminAuthService
from app.admin.deps import AdminForbiddenError, ensure_role
from app.main import app
from app.models.admin import AdminAuditLog, AdminRole
from tests.admin_helpers import admin_client, signed_in_admin
from tests.fakes import FakeRedis


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.mark.parametrize("role", [AdminRole.OPS, AdminRole.FINANCE])
async def test_only_superadmins_manage_admins(db_session: AsyncSession, role: AdminRole) -> None:
    _, headers = await signed_in_admin(db_session, "staff@ops.io", role)
    async with admin_client(db_session) as client:
        listed = await client.get("/api/admin/admins", headers=headers)
        created = await client.post(
            "/api/admin/admins", json={"email": "x@ops.io", "role": "OPS"}, headers=headers
        )
    assert listed.status_code == created.status_code == 403


async def test_superadmin_creates_an_admin_who_can_sign_in(db_session: AsyncSession) -> None:
    root, headers = await signed_in_admin(db_session, "root@ops.io", AdminRole.SUPERADMIN)
    async with admin_client(db_session) as client:
        created = await client.post(
            "/api/admin/admins", json={"email": "fin@ops.io", "role": "FINANCE"}, headers=headers
        )
        superadmin = await client.post(
            "/api/admin/admins", json={"email": "s@ops.io", "role": "SUPERADMIN"}, headers=headers
        )
        duplicate = await client.post(
            "/api/admin/admins", json={"email": "fin@ops.io", "role": "OPS"}, headers=headers
        )

    assert created.status_code == 201 and created.json()["admin"]["role"] == "FINANCE"
    assert superadmin.status_code == 422, "superadmins can't be created through the API"
    assert duplicate.status_code == 409
    _, totp_enrolled = await AdminAuthService(db_session, FakeRedis()).login(
        "fin@ops.io", created.json()["temporaryPassword"]
    )
    assert totp_enrolled is False
    entry = await db_session.scalar(
        select(AdminAuditLog).where(
            AdminAuditLog.action == "admin.create", AdminAuditLog.via == "api"
        )
    )
    assert entry is not None and entry.admin_id == root.id


async def test_role_change_and_deactivation_rules(db_session: AsyncSession) -> None:
    root, headers = await signed_in_admin(db_session, "root@ops.io", AdminRole.SUPERADMIN)
    other_root, _ = await signed_in_admin(db_session, "root2@ops.io", AdminRole.SUPERADMIN)
    ops, ops_headers = await signed_in_admin(db_session, "ops@ops.io", AdminRole.OPS)

    async with admin_client(db_session) as client:
        to_finance = await client.patch(
            f"/api/admin/admins/{ops.id}", json={"role": "FINANCE"}, headers=headers
        )
        to_super = await client.patch(
            f"/api/admin/admins/{ops.id}", json={"role": "SUPERADMIN"}, headers=headers
        )
        touch_root = await client.delete(f"/api/admin/admins/{other_root.id}", headers=headers)
        touch_self = await client.delete(f"/api/admin/admins/{root.id}", headers=headers)
        deactivated = await client.delete(f"/api/admin/admins/{ops.id}", headers=headers)
        again = await client.delete(f"/api/admin/admins/{ops.id}", headers=headers)
        ops_me = await client.get("/api/admin/auth/me", headers=ops_headers)

    assert to_finance.json()["role"] == "FINANCE"
    assert to_super.status_code == 422
    assert touch_root.status_code == 403 and "CLI" in touch_root.json()["detail"]
    assert touch_self.status_code == 403 and "own" in touch_self.json()["detail"]
    assert deactivated.status_code == 204 and again.status_code == 409
    assert ops_me.status_code == 401, "a deactivated admin's session ends at once"


async def test_audit_log_scope(db_session: AsyncSession) -> None:
    root, root_headers = await signed_in_admin(db_session, "root@ops.io", AdminRole.SUPERADMIN)
    ops, ops_headers = await signed_in_admin(db_session, "ops@ops.io", AdminRole.OPS)
    async with admin_client(db_session) as client:
        await client.post(
            "/api/admin/admins",
            json={"email": "fin@ops.io", "role": "FINANCE"},
            headers=root_headers,
        )
        everything = await client.get("/api/admin/audit-log", headers=root_headers)
        own = await client.get("/api/admin/audit-log", headers=ops_headers)

    assert {entry["adminId"] for entry in everything.json()} >= {str(root.id), None}
    assert all(entry["adminId"] == str(ops.id) for entry in own.json())


async def test_ensure_role_guards_services(db_session: AsyncSession) -> None:
    ops, _ = await signed_in_admin(db_session, "ops@ops.io", AdminRole.OPS)
    ensure_role(ops, AdminRole.OPS, AdminRole.SUPERADMIN)
    with pytest.raises(AdminForbiddenError):
        ensure_role(ops, AdminRole.FINANCE, AdminRole.SUPERADMIN)
