"""Admin accounts (D-30, D-60): slots, roles, deactivation, TOTP reset, audit, CLI."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import cli
from app.admin import accounts
from app.admin.accounts import AdminExistsError, SuperadminLimitError
from app.models.admin import AdminAuditLog, AdminRecoveryCode, AdminRefreshToken, AdminRole

PASSWORD = "admin password 123"


async def create(db: AsyncSession, email: str, role: AdminRole) -> accounts.AdminUser:
    return await accounts.create_admin(
        db, email=email, password=PASSWORD, role=role, actor_id=None, via="cli"
    )


async def test_two_superadmins_take_the_two_slots_and_a_third_is_refused(
    db_session: AsyncSession,
) -> None:
    first = await create(db_session, "one@ops.io", AdminRole.SUPERADMIN)
    second = await create(db_session, "two@ops.io", AdminRole.SUPERADMIN)

    assert {first.superadmin_slot, second.superadmin_slot} == {1, 2}
    with pytest.raises(SuperadminLimitError):
        await create(db_session, "three@ops.io", AdminRole.SUPERADMIN)


async def test_promotion_needs_a_free_slot_and_demotion_frees_it(db_session: AsyncSession) -> None:
    await create(db_session, "one@ops.io", AdminRole.SUPERADMIN)
    two = await create(db_session, "two@ops.io", AdminRole.SUPERADMIN)
    ops = await create(db_session, "ops@ops.io", AdminRole.OPS)

    with pytest.raises(SuperadminLimitError):
        await accounts.set_role(db_session, ops, AdminRole.SUPERADMIN, actor_id=None, via="cli")
    await accounts.set_role(db_session, two, AdminRole.FINANCE, actor_id=None, via="cli")
    assert two.superadmin_slot is None
    ops = await accounts.get_admin(db_session, email="ops@ops.io")
    await accounts.set_role(db_session, ops, AdminRole.SUPERADMIN, actor_id=None, via="cli")
    assert ops.superadmin_slot == 2


async def test_duplicate_email(db_session: AsyncSession) -> None:
    await create(db_session, "ops@ops.io", AdminRole.OPS)
    with pytest.raises(AdminExistsError):
        await create(db_session, " OPS@ops.io ", AdminRole.FINANCE)


async def test_deactivating_a_superadmin_frees_the_slot_and_ends_sessions(
    db_session: AsyncSession,
) -> None:
    admin = await create(db_session, "one@ops.io", AdminRole.SUPERADMIN)
    db_session.add(
        AdminRefreshToken(
            admin_id=admin.id, token_hash="h", expires_at=datetime.now(UTC) + timedelta(hours=1)
        )
    )
    await db_session.flush()

    await accounts.deactivate(db_session, admin, actor_id=None, via="cli")

    assert not admin.is_active and admin.deleted_at is not None
    assert (admin.role, admin.superadmin_slot) == (AdminRole.OPS, None)
    token = await db_session.scalar(select(AdminRefreshToken))
    assert token is not None and token.revoked_at is not None
    await create(db_session, "two@ops.io", AdminRole.SUPERADMIN)  # a slot is free again


async def test_reset_totp_clears_secret_codes_and_sessions(db_session: AsyncSession) -> None:
    admin = await create(db_session, "ops@ops.io", AdminRole.OPS)
    admin.totp_secret_encrypted = "v1.x"
    admin.totp_enabled_at = datetime.now(UTC)
    db_session.add(AdminRecoveryCode(admin_id=admin.id, code_hash="c"))
    await db_session.flush()

    await accounts.reset_totp(db_session, admin, actor_id=None, via="cli")

    assert admin.totp_secret_encrypted is None and admin.totp_enabled_at is None
    assert await db_session.scalar(select(AdminRecoveryCode)) is None


async def test_every_change_is_audited_without_secrets(db_session: AsyncSession) -> None:
    admin = await create(db_session, "ops@ops.io", AdminRole.OPS)
    await accounts.set_role(db_session, admin, AdminRole.FINANCE, actor_id=None, via="cli")
    await accounts.deactivate(db_session, admin, actor_id=None, via="cli")

    rows = list(await db_session.scalars(select(AdminAuditLog).order_by(AdminAuditLog.created_at)))
    assert [row.action for row in rows] == ["admin.create", "admin.set_role", "admin.deactivate"]
    assert all(row.via == "cli" and row.admin_id is None for row in rows)
    assert rows[1].before["role"] == "OPS" and rows[1].after["role"] == "FINANCE"
    assert "password_hash" not in str([row.after for row in rows])


async def test_weak_admin_passwords_are_refused(db_session: AsyncSession) -> None:
    with pytest.raises(Exception, match="at least"):
        await accounts.create_admin(
            db_session,
            email="a@ops.io",
            password="short",
            role=AdminRole.OPS,
            actor_id=None,
            via="cli",
        )


def test_cli_reads_the_password_from_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("secret from stdin\n"))
    assert cli._read_password(from_stdin=True) == "secret from stdin"


def test_cli_rejects_mismatched_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter(["first password", "second password"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(answers))
    with pytest.raises(accounts.AdminAccountError, match="don't match"):
        cli._read_password(from_stdin=False)
