"""FastAPI dependencies for admin routes (D-60).

Every admin route depends on `require_admin(...)`. Admin tokens use their own bearer
scheme and secret, so a user token can never reach an admin route.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.auth import (
    AUD_ACCESS,
    AUD_STEP_UP,
    AdminAuthService,
    AdminClaims,
    InvalidAdminTokenError,
    decode_token,
)
from app.api.deps import get_session
from app.core.redis import get_redis
from app.models.admin import AdminRole, AdminUser

admin_bearer = HTTPBearer(auto_error=False, scheme_name="AdminBearer")


class AdminForbiddenError(Exception):
    """The admin's role may not do this (raised by `ensure_role`, used in services)."""


@dataclass(frozen=True)
class AdminContext:
    """The signed-in admin, their session id and the request IP (for audit)."""

    admin: AdminUser
    claims: AdminClaims
    ip: str | None


def client_ip(request: Request) -> str | None:
    """The caller's IP, honouring the proxy's X-Forwarded-For."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


async def get_admin_auth(db: AsyncSession = Depends(get_session)) -> AdminAuthService:
    """The admin auth service for this request."""
    return AdminAuthService(db, await get_redis())


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"}
    )


async def get_admin_context(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(admin_bearer),
    service: AdminAuthService = Depends(get_admin_auth),
) -> AdminContext:
    """The admin behind the bearer token; 401 if the token or its session is no longer valid."""
    if credentials is None:
        raise _unauthorized("Admin sign-in required.")
    try:
        claims = decode_token(credentials.credentials, AUD_ACCESS)
        admin = await service.session_admin(claims)
    except InvalidAdminTokenError as exc:
        raise _unauthorized(str(exc)) from exc
    return AdminContext(admin=admin, claims=claims, ip=client_ip(request))


def require_admin(*roles: AdminRole) -> Callable[..., Awaitable[AdminContext]]:
    """Dependency: a signed-in admin whose role is in `roles` (no roles: any admin)."""
    allowed = frozenset(roles)

    async def dependency(context: AdminContext = Depends(get_admin_context)) -> AdminContext:
        if allowed and context.admin.role not in allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Your admin role can't do this.")
        return context

    return dependency


def ensure_role(admin: AdminUser, *roles: AdminRole) -> None:
    """Re-check the role inside a service (money paths), so a routing mistake can't move money."""
    if admin.role not in roles:
        raise AdminForbiddenError(f"{admin.role.value} may not do this.")


def _step_up_required(message: str) -> HTTPException:
    """403 with `STEP_UP_REQUIRED`: the console asks for a TOTP code and retries."""
    return HTTPException(
        status.HTTP_403_FORBIDDEN, {"code": "STEP_UP_REQUIRED", "message": message}
    )


async def require_step_up(
    context: AdminContext = Depends(get_admin_context),
    step_up: str | None = Header(default=None, alias="X-Admin-Step-Up"),
) -> AdminContext:
    """Dependency: a fresh TOTP check for this session (from POST /admin/auth/step-up)."""
    if not step_up:
        raise _step_up_required("This action needs a fresh TOTP code.")
    try:
        claims = decode_token(step_up, AUD_STEP_UP)
    except InvalidAdminTokenError as exc:
        raise _step_up_required("The TOTP confirmation has expired.") from exc
    if claims.admin_id != context.admin.id or claims.session_id != context.claims.session_id:
        raise _step_up_required("The TOTP confirmation is for another session.")
    return context
