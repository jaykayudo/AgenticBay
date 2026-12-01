"""Reviewing a job (D-33)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.models.reviews import ReviewAuthorKind
from app.models.users import User
from app.sessions.errors import SessionError
from app.sessions.jobs import JobService
from app.sessions.reviews import for_job, serialize_review, submit_review

router = APIRouter(route_class=CommittingRoute, tags=["reviews"])


class ReviewRequest(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=4000)


@router.post("/jobs/{job_id}/review")
async def review_job(
    job_id: uuid.UUID,
    payload: ReviewRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Review your accepted job, or edit your review while it is editable."""
    try:
        review = await submit_review(
            db,
            job_id,
            user.id,
            rating=payload.rating,
            comment=payload.comment,
            author_kind=ReviewAuthorKind.USER,
        )
    except SessionError as exc:
        raise HTTPException(
            status_code=exc.http_status, detail={"code": exc.code, "message": exc.message}
        ) from exc
    # Committed before answering: the session dependency commits only after the response
    # is sent, and the page reads the job (with its review) right away
    await db.commit()
    return serialize_review(review)


@router.get("/jobs/{job_id}/review")
async def get_job_review(
    job_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any] | None:
    """Your review of the job, or null."""
    try:
        await JobService(db).load_for_user(job_id, user.id)
    except SessionError as exc:
        raise HTTPException(
            status_code=exc.http_status, detail={"code": exc.code, "message": exc.message}
        ) from exc
    review = await for_job(db, job_id)
    return serialize_review(review) if review else None
