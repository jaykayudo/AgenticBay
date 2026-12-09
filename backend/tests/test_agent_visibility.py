"""Who sees what of an agent listing: the orchestrator key only when it's issued, the
full listing only for its owner, a limited view of live agents for everyone else, and
semantic search only for signed-in users."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.auth.jwt import create_access_token
from app.main import app
from app.models.agents import AgentStatus
from app.models.users import User
from tests.conftest import make_agent, make_user

PRIVATE_FIELDS = {"ownerId", "baseUrl", "orchestratorApiKey", "totalEarned", "capabilitiesCache"}


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def client_for(db_session: AsyncSession, user: User | None) -> httpx.AsyncClient:
    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db_session

    app.dependency_overrides[get_session] = get_test_session
    headers = {}
    if user is not None:
        token = create_access_token(
            user_id=user.id, email=user.email, role=user.role, session_id=uuid.uuid4()
        )
        headers["Authorization"] = f"Bearer {token}"
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers
    )


async def test_the_key_is_returned_only_when_issued(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.DRAFT)
    await db_session.commit()

    async with client_for(db_session, owner) as client:
        mine = (await client.get("/api/agents/mine")).json()
        detail = (await client.get(f"/api/agents/{agent.id}")).json()
        rotated = (await client.post(f"/api/agents/{agent.id}/orchestrator-key/rotate")).json()

    assert mine[0]["orchestratorApiKey"] is None
    assert detail["orchestratorApiKey"] is None
    assert rotated["orchestratorApiKey"]


async def test_the_owner_sees_the_full_listing_in_any_status(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    draft = await make_agent(db_session, owner.id, status=AgentStatus.DRAFT)
    await db_session.commit()

    async with client_for(db_session, owner) as client:
        response = await client.get(f"/api/agents/{draft.id}")

    assert response.status_code == 200
    assert response.json()["baseUrl"] == "https://agent.example.com"


@pytest.mark.parametrize("signed_in", [False, True])
async def test_others_see_only_live_agents_and_only_public_fields(
    db_session: AsyncSession, signed_in: bool
) -> None:
    owner = await make_user(db_session)
    other = await make_user(db_session)
    live = await make_agent(db_session, owner.id, base_url="https://live.example.com")
    draft = await make_agent(
        db_session, owner.id, status=AgentStatus.DRAFT, base_url="https://draft.example.com"
    )
    suspended = await make_agent(
        db_session, owner.id, status=AgentStatus.SUSPENDED, base_url="https://s.example.com"
    )
    await db_session.commit()

    async with client_for(db_session, other if signed_in else None) as client:
        shown = await client.get(f"/api/agents/{live.id}")
        hidden = [
            (await client.get(f"/api/agents/{agent.id}")).status_code
            for agent in (draft, suspended)
        ]

    assert shown.status_code == 200
    body = shown.json()
    assert body["name"] == live.name and body["status"] == "ACTIVE"
    assert PRIVATE_FIELDS.isdisjoint(body)
    assert hidden == [404, 404]


async def test_semantic_search_needs_a_signed_in_user(db_session: AsyncSession) -> None:
    async with client_for(db_session, None) as client:
        response = await client.get("/api/marketplace/search", params={"q": "summarize"})

    assert response.status_code == 401


async def test_the_marketplace_detail_has_no_base_url(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    live = await make_agent(db_session, owner.id, base_url="https://live.example.com")
    await db_session.commit()

    async with client_for(db_session, None) as client:
        response = await client.get(f"/api/marketplace/agents/{live.id}")

    assert response.status_code == 200
    assert "baseUrl" not in response.json()
