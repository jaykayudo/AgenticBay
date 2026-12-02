"""Admin settings API (D-46, D-60): money keys for FINANCE, the rest for OPS; audited."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import platform_settings as settings_module
from app.main import app
from app.models.admin import AdminAuditLog, AdminRole
from app.models.platform_settings import PlatformSettingHistory
from tests.admin_helpers import admin_client, signed_in_admin
from tests.fakes import FakeRedis


@pytest.fixture(autouse=True)
def setup(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    fake = FakeRedis()

    async def get_fake_redis() -> FakeRedis:
        return fake

    monkeypatch.setattr(settings_module, "get_redis", get_fake_redis)
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def by_key(items: list[dict]) -> dict[str, dict]:
    return {item["key"]: item for item in items}


@pytest.mark.parametrize(
    ("role", "money", "operations"),
    [
        (AdminRole.SUPERADMIN, True, True),
        (AdminRole.FINANCE, True, False),
        (AdminRole.OPS, False, True),
    ],
)
async def test_everyone_reads_and_can_edit_follows_the_matrix(
    db_session: AsyncSession, role: AdminRole, money: bool, operations: bool
) -> None:
    _, headers = await signed_in_admin(db_session, "a@ops.io", role)
    async with admin_client(db_session) as client:
        listed = by_key((await client.get("/api/admin/settings", headers=headers)).json())

    assert (
        listed["fees.platform_fee_bps"]["value"] == 500
        and listed["fees.platform_fee_bps"]["isDefault"]
    )
    assert listed["fees.platform_fee_bps"]["canEdit"] is money
    assert listed["disputes.reminder_hours"]["canEdit"] is operations


async def test_finance_changes_a_money_setting_with_history_and_audit(
    db_session: AsyncSession,
) -> None:
    finance, headers = await signed_in_admin(db_session, "fin@ops.io", AdminRole.FINANCE)
    async with admin_client(db_session) as client:
        changed = await client.put(
            "/api/admin/settings/fees.platform_fee_bps",
            json={"value": 450, "reason": "launch promotion"},
            headers=headers,
        )
        listed = by_key((await client.get("/api/admin/settings", headers=headers)).json())
        history = await client.get(
            "/api/admin/settings/fees.platform_fee_bps/history", headers=headers
        )

    assert changed.status_code == 200 and changed.json()["value"] == 450
    assert listed["fees.platform_fee_bps"]["value"] == 450, "the next read sees the change"
    assert history.json()[0]["changedBy"] == str(finance.id)
    assert history.json()[0]["reason"] == "launch promotion"
    entry = await db_session.scalar(
        select(AdminAuditLog).where(AdminAuditLog.action == "setting.update")
    )
    assert entry is not None and entry.admin_id == finance.id
    assert (entry.before, entry.after["value"]) == ({"value": 500}, 450)


@pytest.mark.parametrize(
    ("role", "key", "value"),
    [
        (AdminRole.OPS, "fees.platform_fee_bps", 450),
        (AdminRole.FINANCE, "disputes.reminder_hours", 4),
    ],
)
async def test_the_wrong_role_is_refused(
    db_session: AsyncSession, role: AdminRole, key: str, value: int
) -> None:
    _, headers = await signed_in_admin(db_session, "a@ops.io", role)
    async with admin_client(db_session) as client:
        response = await client.put(
            f"/api/admin/settings/{key}", json={"value": value, "reason": "try"}, headers=headers
        )
    assert response.status_code == 403
    assert await db_session.scalar(select(PlatformSettingHistory)) is None


async def test_validation_unknown_keys_and_reasons(db_session: AsyncSession) -> None:
    _, headers = await signed_in_admin(db_session, "root@ops.io", AdminRole.SUPERADMIN)
    async with admin_client(db_session) as client:
        invalid = await client.put(
            "/api/admin/settings/fees.platform_fee_bps",
            json={"value": 20000, "reason": "too much"},
            headers=headers,
        )
        unknown = await client.put(
            "/api/admin/settings/no.such.key", json={"value": 1, "reason": "x" * 5}, headers=headers
        )
        no_reason = await client.put(
            "/api/admin/settings/disputes.reminder_hours", json={"value": 4}, headers=headers
        )
    assert (invalid.status_code, unknown.status_code, no_reason.status_code) == (422, 404, 422)
