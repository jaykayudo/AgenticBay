from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime

from app.core.database import AsyncSessionLocal
from app.models.agents import AgentStatus
from app.notifications.sender import NotificationSender
from app.repositories.agent_repo import AgentRepository
from app.services.agent_index_service import AgentIndexService
from app.services.demo_seed import is_demo_listing
from app.services.health_client import (
    MAX_CONSECUTIVE_FAILURES_BEFORE_SUSPEND,
    AgentHealthClient,
)
from app.tasks.tracking import tracked_task

logger = logging.getLogger(__name__)

_CONCURRENCY_LIMIT = 20  # max simultaneous health checks


@tracked_task("agents.health_check", lock_seconds=300)
async def health_check_all_agents() -> dict[str, int]:
    """Check every ACTIVE agent's /health; warn owners and auto-suspend chronic failures."""
    async with AsyncSessionLocal() as db:
        repo = AgentRepository(db)
        agents = await repo.get_all_active_for_health_check()
    # The demo seed's listings live on a reserved, unreachable domain: never check them
    agents = [row for row in agents if not is_demo_listing(row[1])]

    if not agents:
        return {"checked": 0}

    logger.info("Health sweep: checking %d active agent(s)", len(agents))
    semaphore = asyncio.Semaphore(_CONCURRENCY_LIMIT)

    async def check_one(agent_id: uuid.UUID, base_url: str, owner_id: uuid.UUID) -> None:
        async with semaphore:
            await _check_and_persist(agent_id, base_url, owner_id)

    await asyncio.gather(*[check_one(a, b, o) for a, b, o in agents])
    return {"checked": len(agents)}


async def _check_and_persist(
    agent_id: uuid.UUID,
    base_url: str,
    owner_id: uuid.UUID,
) -> None:

    client = AgentHealthClient()
    result = await client.check(base_url)
    now = datetime.now(UTC)

    async with AsyncSessionLocal() as db:
        repo = AgentRepository(db)
        agent = await repo.get_by_id(agent_id)
        if agent is None:
            return

        prev_failures = agent.consecutive_health_failures or 0
        is_pass = result.healthy and result.ready

        if is_pass:
            new_failures = 0
        else:
            new_failures = prev_failures + 1

        await repo.update_health_status(
            agent_id,
            status=result.status,
            checked_at=now,
            consecutive_failures=new_failures,
            agent_version=result.agent_version,
        )
        await db.commit()

    # Update Redis cache
    await client.set_cached(str(agent_id), result, new_failures)

    if is_pass:
        logger.debug("Health OK: agent=%s (%.0fms)", agent_id, result.response_time_ms)
        return

    logger.warning(
        "Health FAIL: agent=%s failures=%d reason=%s",
        agent_id,
        new_failures,
        result.reason,
    )

    # First failure — warn owner immediately
    if new_failures == 1:
        await _notify_owner(
            owner_id=owner_id,
            agent_id=agent_id,
            base_url=base_url,
            reason=result.reason or result.status,
        )

    # Threshold reached — auto-suspend
    if new_failures >= MAX_CONSECUTIVE_FAILURES_BEFORE_SUSPEND:
        await _suspend_agent(agent_id, base_url, owner_id, new_failures, result.reason)


async def _suspend_agent(
    agent_id: uuid.UUID,
    base_url: str,
    owner_id: uuid.UUID,
    failure_count: int,
    reason: str | None,
) -> None:

    async with AsyncSessionLocal() as db:
        repo = AgentRepository(db)
        agent = await repo.get_by_id(agent_id)
        if agent is None or agent.status != AgentStatus.ACTIVE:
            return
        agent.status = AgentStatus.SUSPENDED
        await AgentIndexService(db).sync_status(agent)
        # Committed with the suspension: the owner hears about it only if it happened.
        NotificationSender(db).agent_suspended(
            owner_id,
            agent_id=agent_id,
            base_url=base_url,
            reason=reason or "unreachable",
            failure_count=failure_count,
        )
        await db.commit()

    logger.warning(
        "Auto-suspended agent=%s after %d consecutive health failures", agent_id, failure_count
    )


async def _notify_owner(
    *,
    owner_id: uuid.UUID,
    agent_id: uuid.UUID,
    base_url: str,
    reason: str,
) -> None:
    """Tell the owner their agent failed its first health check."""
    try:
        async with AsyncSessionLocal() as db:
            NotificationSender(db).agent_health_degraded(
                owner_id,
                agent_id=agent_id,
                base_url=base_url,
                reason=reason,
                max_failures=MAX_CONSECUTIVE_FAILURES_BEFORE_SUSPEND,
            )
            await db.commit()
    except Exception:
        logger.exception("Failed to notify owner=%s for agent=%s", owner_id, agent_id)


@tracked_task("agents.refresh_stats", lock_seconds=600)
async def refresh_all_agent_stats() -> dict[str, int]:
    """Recompute every listed agent's stats from jobs, reviews and payouts (GAP-AGT-07)."""
    from sqlalchemy import select  # noqa: PLC0415

    from app.models.agents import Agent  # noqa: PLC0415
    from app.services.agent_stats import refresh_agent_stats  # noqa: PLC0415

    async with AsyncSessionLocal() as db:
        ids = list(await db.scalars(select(Agent.id).where(Agent.deleted_at.is_(None))))
        updated = await refresh_agent_stats(db, ids)
        await db.commit()
    return {"updated": updated}
