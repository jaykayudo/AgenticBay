"""Tier reviews (FE-23, D-64): an owner asks for a higher tier; FINANCE or SUPERADMIN
approve (the tier changes through `change_tier`, which notifies the owner) or reject
(the owner gets `tier_review_rejected` with the note). One PENDING per agent."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.notifier import MONEY_ROLES, AdminNotifier
from app.core.config import settings
from app.dashboard.common import iso
from app.models.admin import AdminUser
from app.models.agents import Agent, AgentStatus, AgentTier, AgentTierReview, TierReviewStatus
from app.notifications.sender import NotificationSender
from app.payments.tiers import change_tier, dashboard_url

MAX_LINKS = 5
NOT_ONBOARDED = frozenset({AgentStatus.DRAFT, AgentStatus.PENDING, AgentStatus.REJECTED})


class TierReviewError(ValueError):
    """A tier review request or decision was refused; `code` says why."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def admin_tier_reviews_url() -> str:
    """The admin console's tier review queue."""
    return f"{settings.FRONTEND_URL.rstrip('/')}/admin/tier-reviews"


def serialize_tier_review(review: AgentTierReview, agent: Agent | None = None) -> dict[str, Any]:
    """A tier review for the owner or an admin."""
    data: dict[str, Any] = {
        "id": str(review.id),
        "agentId": str(review.agent_id),
        "requestedTier": review.requested_tier.value,
        "note": review.note,
        "links": list(review.links or []),
        "status": review.status.value,
        "decisionNote": review.decision_note,
        "decidedAt": iso(review.decided_at),
        "createdAt": iso(review.created_at),
    }
    if agent is not None:
        data["agent"] = {
            "id": str(agent.id),
            "name": agent.name,
            "tier": agent.tier.value,
            "status": agent.status.value,
        }
    return data


async def latest(db: AsyncSession, agent_id: uuid.UUID) -> AgentTierReview | None:
    """The agent's most recent tier review."""
    review: AgentTierReview | None = await db.scalar(
        select(AgentTierReview)
        .where(AgentTierReview.agent_id == agent_id)
        .order_by(AgentTierReview.created_at.desc(), AgentTierReview.id)
        .limit(1)
    )
    return review


async def request_review(
    db: AsyncSession,
    agent: Agent,
    *,
    requested_tier: AgentTier,
    note: str,
    links: list[str],
) -> AgentTierReview:
    """Open a PENDING review (the agent's owner, checked by the caller)."""
    if agent.status in NOT_ONBOARDED:
        raise TierReviewError(
            "NOT_ONBOARDED", "Finish onboarding (the listing must be approved) first.", 409
        )
    if requested_tier.level <= agent.tier.level:
        raise TierReviewError("TIER_NOT_HIGHER", f"Ask for a tier above {agent.tier.value}.", 422)
    if len(links) > MAX_LINKS:
        raise TierReviewError("TOO_MANY_LINKS", f"Add at most {MAX_LINKS} links.", 422)
    pending = await db.scalar(
        select(AgentTierReview.id).where(
            AgentTierReview.agent_id == agent.id,
            AgentTierReview.status == TierReviewStatus.PENDING,
        )
    )
    if pending is not None:
        raise TierReviewError("REVIEW_PENDING", "A tier review is already waiting.", 409)
    review = AgentTierReview(
        id=uuid.uuid4(),
        agent_id=agent.id,
        requested_tier=requested_tier,
        note=note.strip(),
        links=links,
        status=TierReviewStatus.PENDING,
    )
    try:
        async with db.begin_nested():
            db.add(review)
            await db.flush()
    except IntegrityError as exc:  # another request won the race
        raise TierReviewError("REVIEW_PENDING", "A tier review is already waiting.", 409) from exc
    AdminNotifier.notify(
        db,
        "admin_tier_review_requested",
        MONEY_ROLES,
        {
            "agent_name": agent.name,
            "current_tier": agent.tier.value,
            "requested_tier": requested_tier.value,
            "note": review.note,
            "links": links,
            "admin_url": admin_tier_reviews_url(),
        },
        about=review.id,
    )
    return review


async def withdraw(db: AsyncSession, agent: Agent) -> AgentTierReview:
    """The owner withdraws their pending review."""
    review = await latest(db, agent.id)
    if review is None or review.status != TierReviewStatus.PENDING:
        raise TierReviewError("NO_PENDING_REVIEW", "No tier review is waiting.", 404)
    review.status = TierReviewStatus.WITHDRAWN
    review.decided_at = datetime.now(UTC)
    await db.flush()
    return review


async def list_reviews(
    db: AsyncSession, status: TierReviewStatus | None
) -> list[tuple[AgentTierReview, Agent]]:
    """The admin queue, oldest first (pending first when unfiltered)."""
    query = select(AgentTierReview, Agent).join(Agent, Agent.id == AgentTierReview.agent_id)
    if status is not None:
        query = query.where(AgentTierReview.status == status)
    query = query.order_by(AgentTierReview.created_at)
    rows = [(r, a) for r, a in (await db.execute(query)).all()]
    rows.sort(key=lambda pair: pair[0].status != TierReviewStatus.PENDING)
    return rows


async def decide(
    db: AsyncSession,
    review_id: uuid.UUID,
    admin: AdminUser,
    *,
    approve: bool,
    tier: AgentTier | None,
    note: str,
) -> tuple[AgentTierReview, Agent]:
    """Approve (the tier changes, the owner is told by `tier_changed`) or reject (the
    owner gets `tier_review_rejected` with the note)."""
    review = await db.get(AgentTierReview, review_id, with_for_update=True, populate_existing=True)
    if review is None:
        raise TierReviewError("NOT_FOUND", "Tier review not found.", 404)
    if review.status != TierReviewStatus.PENDING:
        raise TierReviewError("ALREADY_DECIDED", f"This review is {review.status.value}.", 409)
    agent = await db.get(Agent, review.agent_id)
    if agent is None:
        raise TierReviewError("NOT_FOUND", "Agent not found.", 404)
    if approve:
        target = tier or review.requested_tier
        agent, _ = await change_tier(db, agent.id, target, admin, reason=note)
        review.status = TierReviewStatus.APPROVED
    else:
        review.status = TierReviewStatus.REJECTED
        NotificationSender(db).tier_review_rejected(
            agent.owner_id,
            agent_id=agent.id,
            agent_name=agent.name,
            requested_tier=review.requested_tier.value,
            tier=agent.tier.value,
            note=note,
            dashboard_url=dashboard_url(agent.id),
        )
    review.decided_by = admin.id
    review.decided_at = datetime.now(UTC)
    review.decision_note = note or None
    await db.flush()
    return review, agent


__all__ = [
    "MAX_LINKS",
    "TierReviewError",
    "decide",
    "latest",
    "list_reviews",
    "request_review",
    "serialize_tier_review",
    "withdraw",
]
