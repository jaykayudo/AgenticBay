"""The demo marketplace seed (Phase 13): LOCAL and DEMO only, idempotent."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agents import Agent, AgentStatus
from app.models.payments import AgentPayoutAddress
from app.services import demo_seed
from app.services.demo_seed import AGENTS, SeedRefusedError, seed_marketplace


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
