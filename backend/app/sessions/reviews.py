"""Reviews of jobs (D-33): one per job, by the job's user, after acceptance.

The user agent may submit one on the user's behalf only after the user confirmed
it (`author_kind = USER_AGENT_ON_BEHALF`). A review can be edited for
`reviews.edit_days`. Writing one stages `review.submitted`; its handler recomputes
the agent's average rating and copies it to the search index.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.platform_settings import REVIEWS_EDIT_DAYS, platform_settings
from app.models.agents import Agent
from app.models.jobs import Job, JobStatus
from app.models.outbox import OutboxEvent
from app.models.reviews import Review, ReviewAuthorKind, ReviewStatus
from app.notifications.sender import NotificationSender
from app.outbox import OutboxWriter, outbox_handler
from app.sessions.errors import InvalidPhaseError, NotFoundError

REVIEW_SUBMITTED = "review.submitted"
REVIEWABLE = frozenset({JobStatus.ACCEPTED, JobStatus.SETTLED})


def serialize_review(review: Review) -> dict[str, Any]:
    """A review for API responses."""
    return {
        "id": str(review.id),
        "jobId": str(review.job_id),
        "agentId": str(review.agent_id),
        "rating": review.rating,
        "comment": review.body,
        "authorKind": review.author_kind.value,
        "editableUntil": review.editable_until,
        "createdAt": review.created_at,
        "updatedAt": review.updated_at,
    }


async def for_job(db: AsyncSession, job_id: uuid.UUID) -> Review | None:
    """The job's review, if any."""
    review: Review | None = await db.scalar(select(Review).where(Review.job_id == job_id))
    return review


async def submit_review(
    db: AsyncSession,
    job_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    rating: int,
    comment: str | None,
    author_kind: ReviewAuthorKind = ReviewAuthorKind.USER,
) -> Review:
    """Write the job's review, or edit it while it's editable."""
    job = await db.get(Job, job_id, populate_existing=True)
    if job is None or job.buyer_id != user_id:
        raise NotFoundError("Job not found.")
    if job.status not in REVIEWABLE:
        raise InvalidPhaseError("A job can be reviewed once it is accepted.")
    if not 1 <= rating <= 5:
        raise InvalidPhaseError("Rating must be 1 to 5.")
    now = datetime.now(UTC)
    review = await for_job(db, job_id)
    created = review is None
    if review is None:
        days = await platform_settings.get(db, REVIEWS_EDIT_DAYS)
        review = Review(
            job_id=job_id,
            reviewer_id=user_id,
            agent_id=job.agent_id,
            rating=rating,
            body=comment,
            verified_purchase=True,
            status=ReviewStatus.PUBLISHED,
            author_kind=author_kind,
            editable_until=now + timedelta(days=days),
        )
        db.add(review)
    else:
        until = review.editable_until
        if until is not None and until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        if until is None or until < now:
            raise InvalidPhaseError("This review can't be edited any more.")
        review.rating = rating
        review.body = comment
        review.author_kind = author_kind
    await db.flush()
    OutboxWriter.add(
        db,
        REVIEW_SUBMITTED,
        aggregate_type="agent",
        aggregate_id=job.agent_id,
        payload={"agent_id": str(job.agent_id), "review_id": str(review.id)},
    )
    if created:
        agent = await db.get(Agent, job.agent_id)
        if agent is not None:
            NotificationSender(db).review_received(
                agent.owner_id,
                agent_id=agent.id,
                agent_name=agent.name,
                job_id=job.id,
                seq=job.seq,
                rating=rating,
                comment=comment,
            )
    return review


async def recompute_rating(db: AsyncSession, agent_id: uuid.UUID) -> Decimal:
    """Average the agent's published reviews into `avg_rating` and its search row."""
    average = await db.scalar(
        select(func.avg(Review.rating)).where(
            Review.agent_id == agent_id, Review.status == ReviewStatus.PUBLISHED
        )
    )
    rating = Decimal(str(round(float(average or 0), 2)))
    agent = await db.get(Agent, agent_id)
    if agent is not None:
        agent.avg_rating = rating
    await db.execute(
        text(
            "UPDATE agent_embeddings SET rating = :rating, updated_at = CURRENT_TIMESTAMP "
            "WHERE agent_id = :agent_id"
        ),
        {"rating": float(rating), "agent_id": str(agent_id)},
    )
    return rating


@outbox_handler(REVIEW_SUBMITTED)
async def handle_review_submitted(db: AsyncSession, event: OutboxEvent) -> None:
    """Recompute the reviewed agent's rating (idempotent)."""
    await recompute_rating(db, uuid.UUID(event.payload["agent_id"]))
