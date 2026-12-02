"""Newsletter sign-up, confirm and unsubscribe (FE-01, D-69). Public routes."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.core.redis import get_redis
from app.newsletter.service import NewsletterError, NewsletterService

router = APIRouter(route_class=CommittingRoute, prefix="/newsletter", tags=["newsletter"])


class SubscribeRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    source: str = Field(default="home", max_length=32)


class ConfirmRead(BaseModel):
    status: Literal["confirmed", "already"]


class UnsubscribeRequest(BaseModel):
    token: str = Field(min_length=16, max_length=256)


class UnsubscribeRead(BaseModel):
    status: Literal["unsubscribed"]


async def get_newsletter(db: AsyncSession = Depends(get_session)) -> NewsletterService:
    return NewsletterService(db, await get_redis())


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _raise(exc: NewsletterError) -> None:
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    raise HTTPException(
        exc.status, detail={"code": exc.code, "message": str(exc)}, headers=headers
    ) from exc


@router.post("/subscribe", status_code=status.HTTP_202_ACCEPTED, response_class=Response)
async def subscribe(
    payload: SubscribeRequest,
    request: Request,
    service: NewsletterService = Depends(get_newsletter),
) -> Response:
    """Ask for the confirm email. The answer is the same whether or not the address
    is already on the list."""
    try:
        await service.subscribe(payload.email, source=payload.source, ip=_client_ip(request))
    except NewsletterError as exc:
        _raise(exc)
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.get("/confirm", response_model=ConfirmRead)
async def confirm(
    token: str = Query(min_length=16, max_length=256),
    service: NewsletterService = Depends(get_newsletter),
) -> ConfirmRead:
    """Use the link from the confirm email."""
    try:
        result = await service.confirm(token)
    except NewsletterError as exc:
        _raise(exc)
    return ConfirmRead(status=result.status)


@router.post("/unsubscribe", response_model=UnsubscribeRead)
async def unsubscribe(
    payload: UnsubscribeRequest,
    service: NewsletterService = Depends(get_newsletter),
) -> UnsubscribeRead:
    """Use the unsubscribe link in any newsletter email."""
    try:
        await service.unsubscribe(payload.token)
    except NewsletterError as exc:
        _raise(exc)
    return UnsubscribeRead(status="unsubscribed")
