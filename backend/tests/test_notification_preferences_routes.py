"""GET/PUT /api/notifications/preferences."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.auth.jwt import create_access_token
from app.main import app
from app.models.users import User
from tests.conftest import make_user


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def client_for(db_session: AsyncSession, user: User) -> httpx.AsyncClient:
    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db_session

    app.dependency_overrides[get_session] = get_test_session
    token = create_access_token(
        user_id=user.id, email=user.email, role=user.role, session_id=uuid.uuid4()
    )
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    )


async def test_defaults_then_partial_update(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    async with client_for(db_session, user) as client:
        initial = await client.get("/api/notifications/preferences")
        updated = await client.put(
            "/api/notifications/preferences",
            json={"categories": {"JOBS": {"email": False}, "MARKETING": {"email": True}}},
        )

    assert initial.status_code == 200
    assert initial.json()["categories"]["JOBS"] == {"in_app": True, "email": True, "push": True}
    assert initial.json()["categories"]["MARKETING"]["email"] is False
    body = updated.json()["categories"]
    assert body["JOBS"] == {"in_app": True, "email": False, "push": True}
    assert body["MARKETING"]["email"] is True
    assert user.notification_preferences == {"JOBS": {"email": False}, "MARKETING": {"email": True}}


@pytest.mark.parametrize(
    "payload",
    [
        {"categories": {"BOGUS": {"email": False}}},
        {"categories": {"JOBS": {"fax": True}}},
        {"categories": {"JOBS": {"email": "maybe"}}},
    ],
)
async def test_invalid_updates_are_rejected(db_session: AsyncSession, payload: dict) -> None:
    user = await make_user(db_session)
    async with client_for(db_session, user) as client:
        response = await client.put("/api/notifications/preferences", json=payload)
    assert response.status_code == 422
