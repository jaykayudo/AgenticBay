"""Admin sign-in routes (D-30): /api/admin/auth/*."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.admin.auth import (
    AUD_ACCESS,
    AdminAuthService,
    AdminLockedError,
    AdminSession,
    InvalidAdminCredentialsError,
    InvalidAdminTokenError,
    InvalidTotpError,
    TotpStateError,
    decode_token,
)
from app.admin.deps import AdminContext, client_ip, get_admin_auth, get_admin_context
from app.api.routing import CommittingRoute
from app.auth.passwords import PasswordPolicyError
from app.core.config import settings
from app.models.admin import AdminRole, AdminUser

router = APIRouter(route_class=CommittingRoute, prefix="/admin/auth", tags=["admin-auth"])

ACCESS_COOKIE = "admin_access"


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class AdminLoginRequest(APIModel):
    email: str
    password: str = Field(min_length=1, max_length=1024)


class MfaPendingResponse(APIModel):
    mfa_token: str = Field(alias="mfaToken")
    totp_enrolled: bool = Field(alias="totpEnrolled")
    expires_in: int = Field(alias="expiresIn")


class MfaTokenRequest(APIModel):
    mfa_token: str = Field(alias="mfaToken")


class TotpSetupResponse(APIModel):
    secret: str
    otpauth_uri: str = Field(alias="otpauthUri")


class TotpCodeRequest(APIModel):
    mfa_token: str = Field(alias="mfaToken")
    code: str = Field(min_length=6, max_length=16)


class AdminRead(APIModel):
    id: UUID
    email: str
    role: AdminRole
    totp_enabled: bool = Field(alias="totpEnabled")
    last_login_at: datetime | None = Field(alias="lastLoginAt")


class AdminSessionResponse(APIModel):
    access_token: str = Field(alias="accessToken")
    refresh_token: str = Field(alias="refreshToken")
    expires_in: int = Field(alias="expiresIn")
    admin: AdminRead
    recovery_codes: list[str] = Field(default_factory=list, alias="recoveryCodes")


class RefreshRequest(APIModel):
    refresh_token: str = Field(alias="refreshToken")


class StepUpRequest(APIModel):
    code: str = Field(min_length=6, max_length=6)


class StepUpResponse(APIModel):
    step_up_token: str = Field(alias="stepUpToken")
    expires_in: int = Field(alias="expiresIn")


class AdminPasswordRequest(APIModel):
    current_password: str = Field(alias="currentPassword")
    new_password: str = Field(alias="newPassword", min_length=1, max_length=1024)


def admin_read(admin: AdminUser) -> AdminRead:
    """Serialize an admin account (no secrets)."""
    return AdminRead(
        id=admin.id,
        email=admin.email,
        role=admin.role,
        totpEnabled=admin.totp_enabled_at is not None,
        lastLoginAt=admin.last_login_at,
    )


def _session_response(session: AdminSession) -> JSONResponse:
    body = AdminSessionResponse(
        accessToken=session.access_token,
        refreshToken=session.refresh_token,
        expiresIn=session.expires_in,
        admin=admin_read(session.admin),
        recoveryCodes=session.recovery_codes,
    )
    response = JSONResponse(body.model_dump(mode="json", by_alias=True))
    # Read only by GET /admin/auth/verify (the Flower proxy); API calls use the bearer token.
    response.set_cookie(
        ACCESS_COOKIE,
        session.access_token,
        max_age=session.expires_in,
        httponly=True,
        secure=settings.ADMIN_COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return response


def _bad_code(exc: Exception) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc))


@router.post("/login", response_model=MfaPendingResponse)
async def admin_login(
    payload: AdminLoginRequest, service: AdminAuthService = Depends(get_admin_auth)
) -> MfaPendingResponse | JSONResponse:
    """Step 1: email and password. Returns an mfa token for the TOTP step."""
    try:
        token, enrolled = await service.login(payload.email, payload.password)
    except AdminLockedError as exc:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"detail": str(exc), "retry_after": exc.retry_after},
            headers={"Retry-After": str(exc.retry_after)},
        )
    except InvalidAdminCredentialsError as exc:
        raise _bad_code(exc) from exc
    return MfaPendingResponse(
        mfaToken=token, totpEnrolled=enrolled, expiresIn=settings.ADMIN_MFA_TOKEN_SECONDS
    )


@router.post("/totp/setup", response_model=TotpSetupResponse)
async def admin_totp_setup(
    payload: MfaTokenRequest, service: AdminAuthService = Depends(get_admin_auth)
) -> TotpSetupResponse:
    """First sign-in only: the secret to add to an authenticator app."""
    try:
        secret, uri = await service.totp_setup(payload.mfa_token)
    except InvalidAdminTokenError as exc:
        raise _bad_code(exc) from exc
    except TotpStateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return TotpSetupResponse(secret=secret, otpauthUri=uri)


@router.post("/totp/verify", response_model=AdminSessionResponse)
async def admin_totp_verify(
    payload: TotpCodeRequest,
    request: Request,
    service: AdminAuthService = Depends(get_admin_auth),
) -> JSONResponse:
    """Step 2: the TOTP code. The first time it also returns the recovery codes, once."""
    try:
        session = await service.totp_verify(
            payload.mfa_token,
            payload.code,
            ip=client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except (InvalidAdminTokenError, InvalidTotpError) as exc:
        raise _bad_code(exc) from exc
    except TotpStateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return _session_response(session)


@router.post("/recovery", response_model=AdminSessionResponse)
async def admin_recovery(
    payload: TotpCodeRequest,
    request: Request,
    service: AdminAuthService = Depends(get_admin_auth),
) -> JSONResponse:
    """Step 2 with a single-use recovery code instead of TOTP."""
    try:
        session = await service.recover(
            payload.mfa_token,
            payload.code,
            ip=client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except (InvalidAdminTokenError, InvalidTotpError) as exc:
        raise _bad_code(exc) from exc
    return _session_response(session)


@router.post("/refresh", response_model=AdminSessionResponse)
async def admin_refresh(
    payload: RefreshRequest,
    request: Request,
    service: AdminAuthService = Depends(get_admin_auth),
) -> JSONResponse:
    """New access and refresh tokens; the old refresh token stops working."""
    try:
        session = await service.refresh(
            payload.refresh_token,
            ip=client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except InvalidAdminTokenError as exc:
        raise _bad_code(exc) from exc
    return _session_response(session)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def admin_logout(
    context: AdminContext = Depends(get_admin_context),
    service: AdminAuthService = Depends(get_admin_auth),
) -> Response:
    """End this session."""
    assert context.claims.session_id is not None
    await service.logout(context.claims.session_id)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(ACCESS_COOKIE, path="/")
    return response


@router.get("/verify", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def admin_verify_for_proxy(
    request: Request,
    service: AdminAuthService = Depends(get_admin_auth),
) -> Response:
    """For the reverse proxy's auth sub-request in front of Flower (D-55).

    204 only for an active SUPERADMIN session (so TOTP was passed); 401 without a valid
    session, 403 for other roles. Reads the `admin_access` cookie a browser sends,
    or a bearer token.
    """
    authorization = request.headers.get("authorization", "")
    token = authorization.removeprefix("Bearer ").strip() or request.cookies.get(ACCESS_COOKIE)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Admin sign-in required.")
    try:
        admin = await service.session_admin(decode_token(token, AUD_ACCESS))
    except InvalidAdminTokenError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    if admin.role != AdminRole.SUPERADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Flower is for superadmins only.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=AdminRead)
async def admin_me(context: AdminContext = Depends(get_admin_context)) -> AdminRead:
    """The signed-in admin."""
    return admin_read(context.admin)


@router.post("/step-up", response_model=StepUpResponse)
async def admin_step_up(
    payload: StepUpRequest,
    context: AdminContext = Depends(get_admin_context),
    service: AdminAuthService = Depends(get_admin_auth),
) -> StepUpResponse:
    """A fresh TOTP check; send the token as X-Admin-Step-Up on the protected request."""
    assert context.claims.session_id is not None
    try:
        token = await service.step_up(context.admin, context.claims.session_id, payload.code)
    except (InvalidTotpError, TotpStateError) as exc:
        raise _bad_code(exc) from exc
    return StepUpResponse(stepUpToken=token, expiresIn=settings.ADMIN_STEP_UP_SECONDS)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def admin_change_password(
    payload: AdminPasswordRequest,
    context: AdminContext = Depends(get_admin_context),
    service: AdminAuthService = Depends(get_admin_auth),
) -> Response:
    """Change your own password; your other sessions end."""
    assert context.claims.session_id is not None
    try:
        await service.change_password(
            context.admin,
            current=payload.current_password,
            new=payload.new_password,
            session_id=context.claims.session_id,
            ip=context.ip,
        )
    except InvalidAdminCredentialsError as exc:
        raise _bad_code(exc) from exc
    except PasswordPolicyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
