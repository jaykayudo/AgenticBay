"""GET /api/admin/auth/verify for the Flower proxy (D-55): superadmin sessions only."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import accounts
from app.main import app
from app.models.admin import AdminRole
from tests.admin_helpers import admin_client, signed_in_admin

VERIFY = "/api/admin/auth/verify"


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def as_cookie(headers: dict[str, str]) -> dict[str, str]:
    return {"Cookie": f"admin_access={headers['Authorization'].removeprefix('Bearer ')}"}


async def test_only_an_active_superadmin_session_passes(db_session: AsyncSession) -> None:
    root, root_headers = await signed_in_admin(db_session, "root@ops.io", AdminRole.SUPERADMIN)
    _, ops_headers = await signed_in_admin(db_session, "ops@ops.io", AdminRole.OPS)
    _, finance_headers = await signed_in_admin(db_session, "fin@ops.io", AdminRole.FINANCE)

    async with admin_client(db_session) as client:
        anonymous = await client.get(VERIFY)
        garbage = await client.get(VERIFY, headers={"Cookie": "admin_access=nope"})
        ops = await client.get(VERIFY, headers=as_cookie(ops_headers))
        finance = await client.get(VERIFY, headers=as_cookie(finance_headers))
        superadmin_cookie = await client.get(VERIFY, headers=as_cookie(root_headers))
        superadmin_bearer = await client.get(VERIFY, headers=root_headers)
        await accounts.deactivate(db_session, root, actor_id=None, via="cli")
        after_deactivation = await client.get(VERIFY, headers=as_cookie(root_headers))

    assert anonymous.status_code == garbage.status_code == 401
    assert ops.status_code == finance.status_code == 403
    assert superadmin_cookie.status_code == superadmin_bearer.status_code == 204
    assert after_deactivation.status_code == 401
