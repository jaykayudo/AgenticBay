"""Admins with ready-made sessions for route tests (TOTP is tested in test_admin_auth)."""

from __future__ import annotations

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import accounts
from app.admin.auth import AdminAuthService
from app.admin.deps import get_admin_auth
from app.api.deps import get_session
from app.main import app
from app.models.admin import AdminRole, AdminUser
from tests.fakes import FakeRedis

PASSWORD = "admin password 123"


async def signed_in_admin(
    db: AsyncSession, email: str, role: AdminRole, redis: FakeRedis | None = None
) -> tuple[AdminUser, dict[str, str]]:
    """Create an admin and a session; returns the admin and its bearer header."""
    admin = await accounts.create_admin(
        db, email=email, password=PASSWORD, role=role, actor_id=None, via="cli"
    )
    session = await AdminAuthService(db, redis or FakeRedis())._issue_session(
        admin, ip=None, user_agent=None
    )
    return admin, {"Authorization": f"Bearer {session.access_token}"}


def admin_client(db: AsyncSession, redis: FakeRedis | None = None) -> httpx.AsyncClient:
    """An ASGI client whose requests use `db` (and a fake Redis for admin auth)."""
    fake = redis or FakeRedis()

    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db

    app.dependency_overrides[get_session] = get_test_session
    app.dependency_overrides[get_admin_auth] = lambda: AdminAuthService(db, fake)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
