"""Google sign-in and linking (D-68, FE-18); Facebook is kept but not offered.

- `GET /api/auth/google?intent=signin|link&next=/path` → `{authUrl}`. Linking needs
  the signed-in user's bearer token.
- `POST /api/auth/google/callback {code, state}` (from the frontend's
  `/auth/callback`): sign-in answers like the other sign-in routes (tokens + user);
  linking answers `{linked: true}`.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_optional_user
from app.api.deps import get_session
from app.api.routes.auth.email import _request_metadata
from app.api.routing import CommittingRoute
from app.auth.providers.google import GoogleAuthError, GoogleAuthService
from app.core.config import settings
from app.core.redis import get_redis
from app.models.users import User
from app.schemas.auth import (
    APIModel,
    AuthenticatedUserRead,
    OAuthAuthorizationURLResponse,
)

router = APIRouter(route_class=CommittingRoute, prefix="/auth", tags=["auth"])


class GoogleCallbackRequest(APIModel):
    code: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=16, max_length=256)


class GoogleCallbackResponse(APIModel):
    intent: Literal["signin", "link"]
    next: str | None = None
    linked: bool = False
    access_token: str | None = None
    refresh_token: str | None = None
    token_type: str | None = None
    expires_in: int | None = None
    user: AuthenticatedUserRead | None = None


async def get_google_auth(db: AsyncSession = Depends(get_session)) -> GoogleAuthService:
    return GoogleAuthService(db, await get_redis())


def _http(exc: GoogleAuthError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": str(exc)})


@router.get("/google", response_model=OAuthAuthorizationURLResponse)
async def google_auth_url(
    intent: Literal["signin", "link"] = Query(default="signin"),
    next_path: str | None = Query(default=None, alias="next", max_length=500),
    user: User | None = Depends(get_optional_user),
    service: GoogleAuthService = Depends(get_google_auth),
) -> OAuthAuthorizationURLResponse:
    """Google's authorization URL for this sign-in (or link) attempt."""
    try:
        url = await service.start(intent=intent, next_path=next_path, user=user)
    except GoogleAuthError as exc:
        raise _http(exc) from exc
    return OAuthAuthorizationURLResponse(auth_url=url)


@router.post("/google/callback", response_model=GoogleCallbackResponse)
async def google_callback(
    payload: GoogleCallbackRequest,
    request: Request,
    user: User | None = Depends(get_optional_user),
    service: GoogleAuthService = Depends(get_google_auth),
) -> GoogleCallbackResponse:
    """Finish Google sign-in or linking with the code Google returned."""
    device_info, ip_address = _request_metadata(request)
    try:
        result = await service.finish(
            code=payload.code,
            state=payload.state,
            caller=user,
            device_info=device_info,
            ip_address=ip_address,
        )
    except GoogleAuthError as exc:
        raise _http(exc) from exc
    if result.intent == "link" or result.tokens is None:
        return GoogleCallbackResponse(intent="link", next=result.next, linked=True)
    return GoogleCallbackResponse(
        intent="signin",
        next=result.next,
        access_token=result.tokens.access_token,
        refresh_token=result.tokens.refresh_token,
        token_type="bearer",
        expires_in=result.tokens.expires_in,
        user=AuthenticatedUserRead(
            id=result.user.id,
            email=result.user.email,
            display_name=result.user.display_name,
            first_name=result.user.first_name,
            last_name=result.user.last_name,
            role=result.user.role,
            is_new_user=result.is_new_user,
        ),
    )


@router.get("/facebook", response_model=OAuthAuthorizationURLResponse)
async def facebook_auth_url() -> OAuthAuthorizationURLResponse:
    """Not offered in the app (D-68); answers only when a URL is configured."""
    if not settings.FACEBOOK_AUTH_URL:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Facebook sign-in is not configured.",
        )
    return OAuthAuthorizationURLResponse(auth_url=settings.FACEBOOK_AUTH_URL)
