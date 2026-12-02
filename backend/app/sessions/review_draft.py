"""Drafting a review for the user (FE-10, D-72): one LLM call, never posted.

The draft comes from the job's request (action and arguments), the deliverable and
how it ended, with the same guidance the user agent follows for `suggest_review`.
Only the job's buyer may ask, only once the job is accepted and not yet reviewed,
and at most once a minute per job.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.llm.factory import get_llm_provider
from app.llm.usage import PURPOSE_USER_AGENT
from app.models.jobs import Job, JobStatus
from app.models.reviews import Review
from app.sessions.errors import InvalidPhaseError, NotFoundError, SessionError

# Shared with the user agent's suggest_review tool
REVIEW_GUIDANCE = (
    "Draft a short, fair review of a completed job from the buyer's point of view. "
    "Rate 1-5: 5 means the result fully met the request, 3 means usable with gaps, "
    "1 means not delivered or wrong. Base it only on the request and the result; don't "
    "invent facts. The comment is one or two plain sentences (at most 300 characters), "
    "specific about what was good or missing, without the agent's name."
)

RATE_SECONDS = 60


class ReviewDraft(BaseModel):
    """A suggested rating and comment the user edits before posting."""

    rating: int = Field(ge=1, le=5)
    comment: str = Field(max_length=600)


class TooSoonError(SessionError):
    """A draft was asked for this job less than a minute ago."""

    code = "RATE_LIMITED"
    http_status = 429


def _excerpt(value: Any, limit: int = 3000) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text[:limit]


async def draft_review(db: AsyncSession, job_id: uuid.UUID, user_id: uuid.UUID) -> ReviewDraft:
    """The draft for the buyer's accepted job (never posts it)."""
    job = await db.get(Job, job_id)
    if job is None or job.buyer_id != user_id:
        raise NotFoundError("Job not found.")
    if job.status not in (JobStatus.ACCEPTED, JobStatus.SETTLED):
        raise InvalidPhaseError("A review can be drafted once the job is accepted.")
    if await db.scalar(select(Review.id).where(Review.job_id == job.id)) is not None:
        raise InvalidPhaseError("This job is already reviewed.")
    redis = await get_redis()
    if not await redis.set(f"review_draft:{job.id}", "1", ex=RATE_SECONDS, nx=True):
        raise TooSoonError("Wait a minute before asking for another draft.")
    deliverable = job.service_response or {}
    prompt = (
        f"Request: action {job.action!r} with arguments {_excerpt(job.arguments or {}, 1500)}\n"
        f"What the user asked in their words: {_excerpt(job.raw_user_request or '', 1000)}\n"
        f"Delivered message: {_excerpt(deliverable.get('message', ''), 1500)}\n"
        f"Delivered details: {_excerpt(deliverable.get('details', {}))}\n"
        f"Outcome: accepted{' automatically after the window' if job.accepted_automatically else ' by the user'}."
    )
    llm = get_llm_provider(purpose=PURPOSE_USER_AGENT, user_id=user_id, session_id=job.session_id)
    try:
        return await llm.complete_structured(
            system=REVIEW_GUIDANCE, prompt=prompt, schema=ReviewDraft, max_tokens=400
        )
    finally:
        await llm.aclose()


__all__ = ["REVIEW_GUIDANCE", "ReviewDraft", "TooSoonError", "draft_review"]
