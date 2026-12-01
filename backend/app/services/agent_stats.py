"""Agent stats from live data (GAP-AGT-07): jobs, reviews and confirmed payouts.

- `compute_stats(db, ids)`: the numbers for several agents in a few grouped queries.
- `refresh_agent_stats(db, agent_id)`: writes them onto the agent's denormalised
  columns (`total_jobs`, `success_rate`, `avg_rating`, `total_earned`,
  `avg_duration_sec`), which search sorts and filters on. Called when a job ends,
  and for every agent by the `agents.refresh_stats` beat task.
- `public_stats(db, agent_id)`: what the agent's public page shows, through the
  aggregate cache.

Definitions: completed = accepted, settled or resolved; success rate (percent) =
completed ÷ (completed + failed + disputed); acceptance rate = accepted ÷ delivered;
dispute rate = disputes ÷ delivered; earnings = confirmed service payouts (owner
only, D-91). Demo seed listings keep their seeded numbers.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.aggregate_cache import cached_aggregate
from app.dashboard.common import fmt_decimal, to_units
from app.models.agents import Agent
from app.models.disputes import Dispute
from app.models.invoices import Invoice
from app.models.jobs import Job, JobStatus
from app.models.reviews import Review, ReviewStatus
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.services.demo_seed import is_demo_listing

J = JobStatus
COMPLETED = frozenset({J.ACCEPTED, J.SETTLED, J.RESOLVED})
SERVICE_PAYOUT_KINDS = (TransferKind.ESCROW_RELEASE, TransferKind.DISPUTE_RELEASE)


@dataclass
class AgentStats:
    """One agent's live numbers."""

    jobs: int = 0
    completed: int = 0
    failed: int = 0
    disputed: int = 0
    delivered: int = 0
    accepted: int = 0
    disputes: int = 0
    rating: Decimal | None = None
    reviews: int = 0
    earned: Decimal = field(default_factory=lambda: Decimal(0))
    durations: list[float] = field(default_factory=list)

    @property
    def success_rate(self) -> Decimal:
        """Percent, two places (0 without any ended job)."""
        ended = self.completed + self.failed + self.disputed
        return (
            (Decimal(self.completed) * 100 / ended).quantize(Decimal("0.01"))
            if ended
            else Decimal(0)
        )

    @property
    def acceptance_rate(self) -> float | None:
        """Accepted ÷ delivered (None without a delivery)."""
        return round(self.accepted / self.delivered, 4) if self.delivered else None

    @property
    def dispute_rate(self) -> float | None:
        """Disputes ÷ delivered (None without a delivery)."""
        return round(self.disputes / self.delivered, 4) if self.delivered else None

    @property
    def avg_duration_sec(self) -> Decimal | None:
        """Mean delivered − paid (or created), in seconds."""
        if not self.durations:
            return None
        return Decimal(str(round(sum(self.durations) / len(self.durations), 2)))


async def compute_stats(db: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, AgentStats]:
    """Live stats for these agents (every id gets an entry)."""
    out = {agent_id: AgentStats() for agent_id in ids}
    if not ids:
        return out
    for agent_id, job_status, count in (
        await db.execute(
            select(Job.agent_id, Job.status, func.count(Job.id))
            .where(Job.agent_id.in_(ids))
            .group_by(Job.agent_id, Job.status)
        )
    ).all():
        stats = out[agent_id]
        stats.jobs += int(count)
        if job_status in COMPLETED:
            stats.completed += int(count)
        elif job_status == J.FAILED:
            stats.failed += int(count)
        elif job_status == J.DISPUTED:
            stats.disputed += int(count)
    for agent_id, delivered_at, accepted_at, paid_at, created_at in (
        await db.execute(
            select(
                Job.agent_id, Job.delivered_at, Job.accepted_at, Job.paid_at, Job.created_at
            ).where(Job.agent_id.in_(ids), Job.delivered_at.is_not(None))
        )
    ).all():
        stats = out[agent_id]
        stats.delivered += 1
        stats.accepted += int(accepted_at is not None)
        start = paid_at or created_at
        stats.durations.append(max((delivered_at - start).total_seconds(), 0.0))
    for agent_id, count in (
        await db.execute(
            select(Job.agent_id, func.count(Dispute.id))
            .join(Dispute, Dispute.job_id == Job.id)
            .where(Job.agent_id.in_(ids))
            .group_by(Job.agent_id)
        )
    ).all():
        out[agent_id].disputes = int(count)
    for agent_id, average, count in (
        await db.execute(
            select(Review.agent_id, func.avg(Review.rating), func.count(Review.id))
            .where(Review.agent_id.in_(ids), Review.status == ReviewStatus.PUBLISHED)
            .group_by(Review.agent_id)
        )
    ).all():
        out[agent_id].rating = (
            Decimal(str(round(float(average), 2))) if average is not None else None
        )
        out[agent_id].reviews = int(count)
    for transfer, invoice in (
        await db.execute(
            select(Transfer, Invoice)
            .join(Invoice, Invoice.id == Transfer.invoice_id)
            .where(
                Invoice.agent_id.in_(ids),
                Transfer.kind.in_(SERVICE_PAYOUT_KINDS),
                Transfer.status == TransferStatus.CONFIRMED,
            )
        )
    ).all():
        out[invoice.agent_id].earned += to_units(
            transfer.chain, transfer.token, transfer.amount_base
        )
    return out


async def refresh_agent_stats(db: AsyncSession, agent_ids: list[uuid.UUID]) -> int:
    """Write the live stats onto the agents' columns (demo listings are left alone);
    returns how many were updated."""
    agents = [
        a
        for a in await db.scalars(select(Agent).where(Agent.id.in_(agent_ids)))
        if not is_demo_listing(a.base_url)
    ]
    stats = await compute_stats(db, [a.id for a in agents])
    for agent in agents:
        s = stats[agent.id]
        agent.total_jobs = s.jobs
        agent.success_rate = s.success_rate
        agent.avg_rating = s.rating or Decimal(0)
        agent.total_earned = s.earned
        agent.avg_duration_sec = s.avg_duration_sec
    await db.flush()
    return len(agents)


def owner_card_stats(s: AgentStats) -> dict[str, Any]:
    """The owner's card numbers (earnings included: owner only, D-91)."""
    return {
        "totalJobs": s.jobs,
        "successRate": fmt_decimal(s.success_rate / 100),
        "avgRating": fmt_decimal(s.rating) if s.rating is not None else "0",
        "totalEarned": fmt_decimal(s.earned),
    }


async def public_stats(db: AsyncSession, agent: Agent) -> dict[str, Any]:
    """What anyone may see about the agent's record (cached 20 minutes): no earnings."""

    async def compute() -> dict[str, Any]:
        s = (await compute_stats(db, [agent.id]))[agent.id]
        return {
            "completedJobs": s.completed,
            "acceptanceRate": s.acceptance_rate,
            "disputeRate": s.dispute_rate,
            "reviews": s.reviews,
        }

    if is_demo_listing(agent.base_url):
        return {
            "completedJobs": agent.total_jobs,
            "acceptanceRate": None,
            "disputeRate": None,
            "reviews": 0,
        }
    return await cached_aggregate("agent_public_stats", {"agent": str(agent.id)}, compute)


__all__ = [
    "COMPLETED",
    "AgentStats",
    "compute_stats",
    "owner_card_stats",
    "public_stats",
    "refresh_agent_stats",
]
