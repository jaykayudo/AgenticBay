"""The demo marketplace seed (Phase 13): LOCAL and DEMO only, idempotent."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agents import Agent, AgentStatus
from app.models.payments import AgentPayoutAddress
from app.services import demo_seed
from app.services.demo_seed import AGENTS, SeedRefusedError, is_demo_listing, seed_marketplace


async def test_seed_adds_active_payable_agents_once(db_session: AsyncSession) -> None:
    assert await seed_marketplace(db_session) == len(AGENTS)
    assert await seed_marketplace(db_session) == 0
    active = await db_session.scalar(
        select(func.count(Agent.id)).where(Agent.status == AgentStatus.ACTIVE)
    )
    assert active == len(AGENTS)
    addresses = await db_session.scalar(select(func.count(AgentPayoutAddress.id)))
    assert addresses == sum(len(a.chains) for a in AGENTS)


async def test_seed_is_refused_where_money_is_real(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(demo_seed, "simulation_enabled", lambda: False)
    with pytest.raises(SeedRefusedError):
        await seed_marketplace(db_session)


def test_demo_listings_are_recognised() -> None:
    assert is_demo_listing("https://doc-summarizer.agents.example")
    assert is_demo_listing("https://x.agents.example:8443/api")
    assert not is_demo_listing("https://agents.example.com")
    assert not is_demo_listing("http://localhost:5000")


async def test_seeding_again_puts_suspended_demo_agents_back(db_session: AsyncSession) -> None:
    await seed_marketplace(db_session)
    agent = await db_session.scalar(select(Agent).limit(1))
    assert agent is not None
    agent.status = AgentStatus.SUSPENDED
    agent.consecutive_health_failures = 5
    await db_session.flush()

    assert await seed_marketplace(db_session) == 0
    await db_session.refresh(agent)
    assert (agent.status, agent.consecutive_health_failures) == (AgentStatus.ACTIVE, 0)
