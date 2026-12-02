"""Email + password routes (D-29): /api/auth/password/*."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_access_token, get_current_user
from app.api.deps import get_session
from app.api.routes.auth.email import _request_metadata
from app.api.routing import CommittingRoute
from app.auth.jwt import AccessTokenPayload
from app.auth.otp_store import OTPError
from app.auth.passwords import PasswordPolicyError
from app.auth.providers.password import (
    AccountLockedError,
    AccountUnavailableError,
    EmailTakenError,
    InvalidCredentialsError,
    InvalidResetTokenError,
    PasswordAlreadySetError,
    PasswordAuthService,
    PasswordNotSetError,
    PasswordSignInResult,
    RegistrationExpiredError,
)
from app.auth.rate_limiter import OTPSendRateLimitError
from app.core.config import settings
from app.core.redis import get_redis
from app.models.users import User
from app.schemas.auth import APIModel, AuthenticatedUserRead, VerifyOTPResponse

router = APIRouter(route_class=CommittingRoute, prefix="/auth/password", tags=["auth"])


class RegisterRequest(APIModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=1024)
    first_name: str | None = Field(default=None, alias="firstName", max_length=80)
    last_name: str | None = Field(default=None, alias="lastName", max_length=80)


class RegisterResponse(APIModel):
    email: str
    expires_in_minutes: int


class VerifyEmailRequest(APIModel):
    email: str
    code: str = Field(min_length=6, max_length=6)


class LoginRequest(APIModel):
    email: str
    password: str = Field(min_length=1, max_length=1024)


class ForgotPasswordRequest(APIModel):
    email: str


class ResetPasswordRequest(APIModel):
    token: str = Field(min_length=16, max_length=256)
    new_password: str = Field(min_length=1, max_length=1024)


class ChangePasswordRequest(APIModel):
    current_password: str | None = None
    new_password: str = Field(min_length=1, max_length=1024)


class SetPasswordRequest(APIModel):
    code: str = Field(min_length=6, max_length=6)
    new_password: str = Field(min_length=1, max_length=1024)


async def get_password_auth(db: AsyncSession = Depends(get_session)) -> PasswordAuthService:
    return PasswordAuthService(db, await get_redis())


def _signed_in(result: PasswordSignInResult) -> VerifyOTPResponse:
    return VerifyOTPResponse(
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


def _taken(exc: Exception) -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT, detail={"code": "EMAIL_TAKEN", "message": str(exc)}
    )


def _too_many(retry_after: int, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"detail": detail, "retry_after": retry_after},
        headers={"Retry-After": str(retry_after)},
    )


@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_202_ACCEPTED)
async def register(
    payload: RegisterRequest, service: PasswordAuthService = Depends(get_password_auth)
) -> RegisterResponse | JSONResponse:
    """Start registration: emails a code; the account exists only after /verify-email."""
    try:
        email = await service.register(
            payload.email,
            payload.password,
            first_name=payload.first_name,
            last_name=payload.last_name,
        )
    except EmailTakenError as exc:
        raise _taken(exc) from exc
    except PasswordPolicyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except OTPSendRateLimitError as exc:
        return _too_many(exc.retry_after, "Too many verification emails. Try again later.")
    return RegisterResponse(email=email, expires_in_minutes=settings.EMAIL_OTP_EXPIRE_SECONDS // 60)


@router.post("/verify-email", response_model=VerifyOTPResponse)
async def verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    service: PasswordAuthService = Depends(get_password_auth),
) -> VerifyOTPResponse:
    """Finish registration with the emailed code; signs the user in."""
    device_info, ip_address = _request_metadata(request)
    try:
        result = await service.verify_email(
            email=payload.email, code=payload.code, device_info=device_info, ip_address=ip_address
        )
    except (OTPError, RegistrationExpiredError) as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    except EmailTakenError as exc:
        raise _taken(exc) from exc
    except AccountUnavailableError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    return _signed_in(result)


@router.post("/login", response_model=VerifyOTPResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    service: PasswordAuthService = Depends(get_password_auth),
) -> VerifyOTPResponse | JSONResponse:
    """Sign in with email and password."""
    device_info, ip_address = _request_metadata(request)
    try:
        result = await service.login(
            email=payload.email,
            password=payload.password,
            device_info=device_info,
            ip_address=ip_address,
        )
    except AccountLockedError as exc:
        return _too_many(exc.retry_after, str(exc))
    except InvalidCredentialsError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    except AccountUnavailableError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    return _signed_in(result)


@router.post("/forgot", status_code=status.HTTP_202_ACCEPTED, response_class=Response)
async def forgot_password(
    payload: ForgotPasswordRequest, service: PasswordAuthService = Depends(get_password_auth)
) -> Response:
    """Email a reset link if the account exists; the answer is the same either way."""
    try:
        await service.request_reset(payload.email)
    except OTPSendRateLimitError:
        pass  # same answer, so the response doesn't reveal the account exists
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post("/reset", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def reset_password(
    payload: ResetPasswordRequest, service: PasswordAuthService = Depends(get_password_auth)
) -> Response:
    """Set a new password from a reset link; every session is signed out."""
    try:
        await service.reset(payload.token, payload.new_password)
    except InvalidResetTokenError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except PasswordPolicyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/change", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def change_password(
    payload: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    token: AccessTokenPayload = Depends(get_current_access_token),
    service: PasswordAuthService = Depends(get_password_auth),
) -> Response:
    """Change (or first set) the password; other sessions are signed out."""
    try:
        await service.change(
            user,
            current_password=payload.current_password,
            new_password=payload.new_password,
            current_session_id=token.sid,
        )
    except InvalidCredentialsError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    except PasswordNotSetError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail={"code": "PASSWORD_NOT_SET", "message": str(exc)}
        ) from exc
    except PasswordPolicyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/set/start", status_code=status.HTTP_202_ACCEPTED, response_class=Response)
async def start_set_password(
    user: User = Depends(get_current_user),
    service: PasswordAuthService = Depends(get_password_auth),
) -> Response:
    """An account without a password: email a code to prove the address (D-95)."""
    try:
        await service.start_set(user)
    except PasswordAlreadySetError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail={"code": "PASSWORD_SET", "message": str(exc)}
        ) from exc
    except OTPSendRateLimitError as exc:
        return _too_many(exc.retry_after, "Too many codes. Try again later.")
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post("/set", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def set_password(
    payload: SetPasswordRequest,
    user: User = Depends(get_current_user),
    token: AccessTokenPayload = Depends(get_current_access_token),
    service: PasswordAuthService = Depends(get_password_auth),
) -> Response:
    """Set the first password with the emailed code; other sessions are signed out."""
    try:
        await service.set_with_code(
            user, code=payload.code, new_password=payload.new_password, current_session_id=token.sid
        )
    except PasswordAlreadySetError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail={"code": "PASSWORD_SET", "message": str(exc)}
        ) from exc
    except OTPError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    except PasswordPolicyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
