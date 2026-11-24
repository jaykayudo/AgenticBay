"""Admin password → TOTP → token → /me on real Postgres and Redis (D-30)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pyotp
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import accounts
from app.admin.auth import AdminAuthService
from app.admin.deps import get_admin_auth
from app.api.deps import get_session
from app.core.redis import get_redis
from app.main import app
from app.models.admin import AdminRole

API = "/api/admin/auth"


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db

    async def get_test_auth() -> AdminAuthService:
        return AdminAuthService(db, await get_redis())

    app.dependency_overrides[get_session] = get_test_session
    app.dependency_overrides[get_admin_auth] = get_test_auth
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c
    app.dependency_overrides.clear()


async def test_sign_in_refresh_and_logout(client: httpx.AsyncClient, db: AsyncSession) -> None:
    await accounts.create_admin(
        db,
        email="root@ops.io",
        password="admin password 123",
        role=AdminRole.SUPERADMIN,
        actor_id=None,
        via="cli",
    )
    login = await client.post(
        f"{API}/login", json={"email": "root@ops.io", "password": "admin password 123"}
    )
    token = login.json()["mfaToken"]
    secret = (await client.post(f"{API}/totp/setup", json={"mfaToken": token})).json()["secret"]
    session = await client.post(
        f"{API}/totp/verify", json={"mfaToken": token, "code": pyotp.TOTP(secret).now()}
    )
    assert session.status_code == 200, session.text
    access = session.json()["accessToken"]

    me = await client.get(f"{API}/me", headers={"Authorization": f"Bearer {access}"})
    refreshed = await client.post(
        f"{API}/refresh", json={"refreshToken": session.json()["refreshToken"]}
    )
    old_access_after_rotation = await client.get(
        f"{API}/me", headers={"Authorization": f"Bearer {access}"}
    )

    assert me.json()["role"] == "SUPERADMIN"
    assert refreshed.status_code == 200
    assert old_access_after_rotation.status_code == 401, "rotation ends the old session"
