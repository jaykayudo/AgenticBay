"""Repositories work against real Postgres types (UUID, JSONB, enums)."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agents import AgentHostingType, AgentStatus
from app.models.users import UserRole, UserStatus
from app.repositories.agent_repo import AgentRepository
from app.repositories.user_repo import UserRepository


async def test_user_and_agent_round_trip(db: AsyncSession) -> None:
    user = await UserRepository(db).create(
        email="smoke@example.com",
        role=UserRole.BUYER,
        status=UserStatus.ACTIVE,
        email_verified=True,
        kyc_verified=False,
        notification_preferences={"email": True},
    )
    agent = await AgentRepository(db).create(
        owner_id=user.id,
        name="Smoke Agent",
        slug="smoke-agent",
        description="Integration smoke test",
        hosting_type=AgentHostingType.EXTERNALLY_HOSTED,
        base_url="https://smoke.example.com",
        status=AgentStatus.DRAFT,
        categories=["research"],
        tags=["smoke"],
        pricing_summary={"currency": "USDC"},
    )
    await db.commit()  # becomes a savepoint release; the outer transaction still rolls back

    loaded = await AgentRepository(db).get_by_id(agent.id)
    assert loaded is not None
    assert loaded.status == AgentStatus.DRAFT
    assert loaded.categories == ["research"]
    assert loaded.orchestrator_api_key
