"""Existing admin routes on admin accounts with the D-60 role matrix, audited."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.jwt import create_access_token
from app.main import app
from app.models.admin import AdminAuditLog, AdminRole
from app.models.agents import AgentStatus
from app.models.users import UserStatus
from tests.admin_helpers import admin_client, signed_in_admin
from tests.conftest import make_agent, make_user


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.mark.parametrize("role", list(AdminRole))
async def test_every_role_reads(db_session: AsyncSession, role: AdminRole) -> None:
    _, headers = await signed_in_admin(db_session, "a@ops.io", role)
    async with admin_client(db_session) as client:
        for path in ("/api/admin/agents/pending", "/api/admin/users", "/api/admin/jobs"):
            assert (await client.get(path, headers=headers)).status_code == 200, path


async def test_a_user_token_is_not_an_admin(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    token = create_access_token(
        user_id=user.id, email=user.email, role=user.role, session_id=uuid.uuid4()
    )
    async with admin_client(db_session) as client:
        response = await client.get(
            "/api/admin/agents/pending", headers={"Authorization": f"Bearer {token}"}
        )
    assert response.status_code == 401


async def test_finance_cannot_review_agents_or_suspend_users(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.PENDING)
    _, headers = await signed_in_admin(db_session, "fin@ops.io", AdminRole.FINANCE)
    async with admin_client(db_session) as client:
        reject = await client.patch(
            f"/api/admin/agents/{agent.id}/reject", json={"reason": "no"}, headers=headers
        )
        suspend = await client.patch(
            f"/api/admin/users/{owner.id}/status", json={"status": "SUSPENDED"}, headers=headers
        )
        message = await client.post(
            "/api/notifications/send",
            json={"userId": str(owner.id), "title": "t", "body": "b"},
            headers=headers,
        )
    assert reject.status_code == suspend.status_code == message.status_code == 403


async def test_ops_writes_are_audited_with_before_and_after(
    db_session: AsyncSession, agent_embeddings: AsyncSession
) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.PENDING)
    ops, headers = await signed_in_admin(db_session, "ops@ops.io", AdminRole.OPS)
    async with admin_client(db_session) as client:
        reject = await client.patch(
            f"/api/admin/agents/{agent.id}/reject", json={"reason": "Missing docs"}, headers=headers
        )
        suspend = await client.patch(
            f"/api/admin/users/{owner.id}/status", json={"status": "SUSPENDED"}, headers=headers
        )
        message = await client.post(
            "/api/notifications/send",
            json={"userId": str(owner.id), "title": "Heads up", "body": "b"},
            headers=headers,
        )

    assert (
        reject.json()["status"] == "REJECTED" and suspend.json()["status"] == UserStatus.SUSPENDED
    )
    assert message.status_code == 202
    entries = {
        row.action: row
        for row in await db_session.scalars(
            select(AdminAuditLog).where(AdminAuditLog.admin_id == ops.id)
        )
    }
    assert set(entries) == {"agent.reject", "user.set_status", "notification.send"}
    assert entries["agent.reject"].before == {"status": "PENDING"}
    assert entries["agent.reject"].after["status"] == "REJECTED"
    assert entries["user.set_status"].before == {"status": "ACTIVE"}
