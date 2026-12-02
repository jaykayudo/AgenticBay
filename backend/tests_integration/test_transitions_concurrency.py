"""Two concurrent transitions of the same row produce exactly one change (GAP-DATA-07)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator

import pytest
from sqlalchemy import delete

from app.core.database import AsyncSessionLocal
from app.core.transitions import StateMachine, transition
from app.models.agents import Agent, AgentHostingType, AgentStatus
from app.models.users import User, UserRole, UserStatus

MACHINE = StateMachine("agent", {AgentStatus.PENDING: {AgentStatus.ACTIVE, AgentStatus.REJECTED}})


@pytest.fixture
async def pending_agent() -> AsyncGenerator[uuid.UUID, None]:
    async with AsyncSessionLocal() as db:
        user = User(
            email=f"{uuid.uuid4().hex[:8]}@example.com",
            role=UserRole.BUYER,
            status=UserStatus.ACTIVE,
        )
        db.add(user)
        await db.flush()
        agent = Agent(
            owner_id=user.id,
            name="Race",
            slug=f"race-{uuid.uuid4().hex[:8]}",
            description="race",
            hosting_type=AgentHostingType.EXTERNALLY_HOSTED,
            base_url=f"https://{uuid.uuid4().hex[:8]}.example.com",
            status=AgentStatus.PENDING,
            categories=[],
            tags=[],
            pricing_summary={},
        )
        db.add(agent)
        await db.commit()
        agent_id, user_id = agent.id, user.id
    yield agent_id
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Agent).where(Agent.id == agent_id))
        await db.execute(delete(User).where(User.id == user_id))
        await db.commit()


async def _attempt(agent_id: uuid.UUID, target: AgentStatus, delay: float) -> bool:
    async with AsyncSessionLocal() as db:
        changed = await transition(db, Agent, agent_id, target, machine=MACHINE)
        await asyncio.sleep(delay)  # hold the row lock so the other attempt has to wait
        await db.commit()
        return changed


async def test_concurrent_transitions_change_the_row_once(pending_agent: uuid.UUID) -> None:
    results = await asyncio.gather(
        _attempt(pending_agent, AgentStatus.ACTIVE, 0.3),
        _attempt(pending_agent, AgentStatus.REJECTED, 0.0),
    )

    assert sorted(results) == [False, True]
    async with AsyncSessionLocal() as db:
        agent = await db.get(Agent, pending_agent)
        assert agent is not None
        expected = AgentStatus.ACTIVE if results[0] else AgentStatus.REJECTED
        assert agent.status == expected
