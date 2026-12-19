"""The signed-in user's own account (Phase 12): profile, email, sign-in methods, limits.

- `GET/PATCH /api/me`: names, display name, the private username (D-67, D-117).
- `POST /api/me/email/change/code`, `/email/change`, `/email/verify`: changing the
  email (FE-17).
- `GET /api/me/auth-providers`, `DELETE /api/me/auth-providers/{google,github}` (FE-18).
- `GET/PATCH /api/me/limits`: spending limits and auto-pay, enforced in code by
  `pay_invoice` (D-26). Amounts are USDC decimal strings; null removes a limit. The
  auto-pay caps may not exceed the matching limits (FE-19).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.auth.accounts import USERNAME_PATTERN, UsernameTakenError, clean_name, set_username
from app.auth.email_change import EmailChangeError, EmailChangeService
from app.auth.rate_limiter import OTPSendRateLimitError
from app.core.redis import get_redis
from app.models.auth import AuthProviderType, UserAuthProvider
from app.models.users import User

router = APIRouter(route_class=CommittingRoute, prefix="/me", tags=["me"])

_USDC = r"^(0|[1-9]\d{0,13})(\.\d{1,6})?$"
_FIELDS = (
    "per_job_limit",
    "daily_limit",
    "confirm_above",
    "auto_pay_max_per_job",
    "auto_pay_max_per_day",
)


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


# ── Profile ───────────────────────────────────────────────────────────────────


class MeRead(APIModel):
    id: UUID
    email: str
    first_name: str | None = Field(alias="firstName")
    last_name: str | None = Field(alias="lastName")
    display_name: str | None = Field(alias="displayName")
    username: str | None
    avatar_url: str | None = Field(alias="avatarUrl")
    role: str
    status: str
    email_verified: bool = Field(alias="emailVerified")
    has_password: bool = Field(alias="hasPassword")
    created_at: datetime = Field(alias="createdAt")


class ProfileUpdate(APIModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    first_name: str | None = Field(default=None, alias="firstName", max_length=80)
    last_name: str | None = Field(default=None, alias="lastName", max_length=80)
    display_name: str | None = Field(default=None, alias="displayName", max_length=100)
    username: str | None = Field(default=None, min_length=3, max_length=30)


async def _has_password(db: AsyncSession, user: User) -> bool:
    provider = await db.scalar(
        select(UserAuthProvider).where(
            UserAuthProvider.user_id == user.id,
            UserAuthProvider.provider == AuthProviderType.PASSWORD,
        )
    )
    return provider is not None and bool(provider.password_hash)


async def serialize_me(db: AsyncSession, user: User) -> MeRead:
    return MeRead(
        id=user.id,
        email=user.email,
        firstName=user.first_name,
        lastName=user.last_name,
        displayName=user.display_name,
        username=user.username,
        avatarUrl=user.avatar_url,
        role=user.role.value,
        status=user.status.value,
        emailVerified=user.email_verified,
        hasPassword=await _has_password(db, user),
        createdAt=user.created_at,
    )


@router.get("", response_model=MeRead)
async def get_me(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_session)
) -> MeRead:
    """The signed-in user's profile (the username is private: only here)."""
    return await serialize_me(db, user)


@router.patch("", response_model=MeRead)
async def update_me(
    payload: ProfileUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> MeRead:
    """Change names, the display name or the username (fields left out are kept)."""
    changes = payload.model_dump(exclude_unset=True)
    if "first_name" in changes:
        first = clean_name(changes["first_name"])
        if first is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={"code": "FIRST_NAME_REQUIRED", "message": "Enter your first name."},
            )
        user.first_name = first
    if "last_name" in changes:
        user.last_name = clean_name(changes["last_name"])
    if "display_name" in changes:
        user.display_name = clean_name(changes["display_name"])
    if "username" in changes and changes["username"] is not None:
        username = changes["username"].strip().lower()
        if not USERNAME_PATTERN.match(username):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "code": "INVALID_USERNAME",
                    "message": "3–30 characters: lower-case letters, digits and _.",
                },
            )
        try:
            await set_username(db, user, username)
        except UsernameTakenError as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail={"code": "USERNAME_TAKEN", "message": "That username is taken."},
            ) from exc
    if not user.display_name and user.first_name:
        user.display_name = " ".join(p for p in (user.first_name, user.last_name) if p)
    await db.commit()
    return await serialize_me(db, user)


# ── Email change (FE-17) ──────────────────────────────────────────────────────


class EmailChangeRequest(APIModel):
    new_email: str = Field(alias="newEmail", min_length=3, max_length=255)
    password: str | None = Field(default=None, max_length=1024)
    code: str | None = Field(default=None, min_length=6, max_length=6)


class EmailVerifyRequest(APIModel):
    new_email: str = Field(alias="newEmail", min_length=3, max_length=255)
    code: str = Field(min_length=6, max_length=6)


class EmailChangeStarted(APIModel):
    new_email: str = Field(alias="newEmail")


async def get_email_change(db: AsyncSession = Depends(get_session)) -> EmailChangeService:
    return EmailChangeService(db, await get_redis())


def _email_error(exc: EmailChangeError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)})


def _too_many(exc: OTPSendRateLimitError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"detail": "Too many codes. Try again later.", "retry_after": exc.retry_after},
        headers={"Retry-After": str(exc.retry_after)},
    )


@router.post("/email/change/code", status_code=202, response_class=Response)
async def send_email_change_code(
    user: User = Depends(get_current_user),
    service: EmailChangeService = Depends(get_email_change),
) -> Response:
    """An account without a password: a code to the current address confirms the change."""
    try:
        await service.send_confirm_code(user)
    except OTPSendRateLimitError as exc:
        return _too_many(exc)
    return Response(status_code=202)


@router.post("/email/change", response_model=EmailChangeStarted, status_code=202)
async def start_email_change(
    payload: EmailChangeRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
    service: EmailChangeService = Depends(get_email_change),
) -> EmailChangeStarted | JSONResponse:
    """Confirm it's you (password, or the code), then a code goes to the new address."""
    try:
        new = await service.start(
            user, payload.new_email, password=payload.password, code=payload.code
        )
    except EmailChangeError as exc:
        raise _email_error(exc) from exc
    except OTPSendRateLimitError as exc:
        return _too_many(exc)
    await db.commit()
    return EmailChangeStarted(newEmail=new)


@router.post("/email/verify", response_model=MeRead)
async def verify_email_change(
    payload: EmailVerifyRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
    service: EmailChangeService = Depends(get_email_change),
) -> MeRead:
    """The new address's code: the email changes, and the old address is told."""
    try:
        await service.verify(user, payload.new_email, payload.code)
    except EmailChangeError as exc:
        raise _email_error(exc) from exc
    await db.commit()
    return await serialize_me(db, user)


# ── Sign-in methods (FE-18) ───────────────────────────────────────────────────


SocialSlug = Literal["google", "github"]
_SOCIAL: dict[str, tuple[AuthProviderType, str]] = {
    "google": (AuthProviderType.GOOGLE, "Google"),
    "github": (AuthProviderType.GITHUB, "GitHub"),
}


class LinkedProvider(APIModel):
    provider: SocialSlug
    email: str | None
    linked_at: datetime = Field(alias="linkedAt")


class AuthProvidersRead(APIModel):
    providers: list[LinkedProvider]
    has_password: bool = Field(alias="hasPassword")
    email_code: bool = Field(alias="emailCode")


async def _social(db: AsyncSession, user: User) -> dict[str, UserAuthProvider]:
    """The user's linked sign-in providers (Google, GitHub), by slug."""
    rows = await db.scalars(
        select(UserAuthProvider).where(
            UserAuthProvider.user_id == user.id,
            UserAuthProvider.provider.in_([kind for kind, _ in _SOCIAL.values()]),
        )
    )
    by_kind = {row.provider: row for row in rows}
    return {slug: by_kind[kind] for slug, (kind, _) in _SOCIAL.items() if kind in by_kind}


@router.get("/auth-providers", response_model=AuthProvidersRead)
async def list_auth_providers(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_session)
) -> AuthProvidersRead:
    """How this account can sign in. Email codes work for any verified address."""
    linked = await _social(db, user)
    return AuthProvidersRead(
        providers=[
            LinkedProvider(provider=slug, email=row.provider_email, linkedAt=row.created_at)  # type: ignore[arg-type]
            for slug, row in linked.items()
        ],
        hasPassword=await _has_password(db, user),
        emailCode=user.email_verified,
    )


@router.delete("/auth-providers/{provider}", status_code=204, response_class=Response)
async def unlink_auth_provider(
    provider: SocialSlug,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> Response:
    """Disconnect Google or GitHub, unless it's the only way left to sign in."""
    label = _SOCIAL[provider][1]
    linked = await _social(db, user)
    row = linked.pop(provider, None)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{label} isn't connected.")
    if not user.email_verified and not linked and not await _has_password(db, user):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={
                "code": "LAST_SIGN_IN_METHOD",
                "message": f"Add a password or verify your email before disconnecting {label}.",
            },
        )
    await db.delete(row)
    await db.commit()
    return Response(status_code=204)


# ── Limits (D-26, FE-19) ──────────────────────────────────────────────────────


class LimitsUpdate(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    per_job_limit: str | None = Field(default=None, alias="perJobLimit", pattern=_USDC)
    daily_limit: str | None = Field(default=None, alias="dailyLimit", pattern=_USDC)
    confirm_above: str | None = Field(default=None, alias="confirmAbove", pattern=_USDC)
    auto_pay_enabled: bool | None = Field(default=None, alias="autoPayEnabled")
    auto_pay_max_per_job: str | None = Field(default=None, alias="autoPayMaxPerJob", pattern=_USDC)
    auto_pay_max_per_day: str | None = Field(default=None, alias="autoPayMaxPerDay", pattern=_USDC)


class LimitsRead(APIModel):
    per_job_limit: str | None = Field(alias="perJobLimit")
    daily_limit: str | None = Field(alias="dailyLimit")
    confirm_above: str | None = Field(alias="confirmAbove")
    auto_pay_enabled: bool = Field(alias="autoPayEnabled")
    auto_pay_max_per_job: str | None = Field(alias="autoPayMaxPerJob")
    auto_pay_max_per_day: str | None = Field(alias="autoPayMaxPerDay")


def serialize_limits(user: User) -> LimitsRead:
    """The user's limits as decimal strings (null: no limit)."""

    def text(value: Decimal | None) -> str | None:
        return None if value is None else format(value.normalize(), "f")

    return LimitsRead(
        perJobLimit=text(user.per_job_limit),
        dailyLimit=text(user.daily_limit),
        confirmAbove=text(user.confirm_above),
        autoPayEnabled=user.auto_pay_enabled,
        autoPayMaxPerJob=text(user.auto_pay_max_per_job),
        autoPayMaxPerDay=text(user.auto_pay_max_per_day),
    )


def _cap_problems(user: User) -> list[str]:
    problems = []
    pairs = (
        (user.auto_pay_max_per_job, user.per_job_limit, "Auto-pay per job", "your per-job limit"),
        (user.auto_pay_max_per_day, user.daily_limit, "Auto-pay per day", "your daily limit"),
    )
    for cap, limit, label, limit_label in pairs:
        if cap is not None and limit is not None and cap > limit:
            problems.append(f"{label} can't be above {limit_label}.")
    return problems


@router.get("/limits", response_model=LimitsRead)
async def get_limits(user: User = Depends(get_caller_user)) -> LimitsRead:
    """The caller's payment limits."""
    return serialize_limits(user)


@router.patch("/limits", response_model=LimitsRead)
async def update_limits(
    payload: LimitsUpdate,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> LimitsRead:
    """Change some limits (fields left out keep their value; null removes a limit)."""
    changes = payload.model_dump(exclude_unset=True)
    row = await db.get(User, user.id)
    assert row is not None
    if "auto_pay_enabled" in changes and changes["auto_pay_enabled"] is not None:
        row.auto_pay_enabled = bool(changes["auto_pay_enabled"])
    for name in _FIELDS:
        if name in changes:
            value = changes[name]
            setattr(row, name, None if value is None else Decimal(value))
    problems = _cap_problems(row)
    if problems:
        await db.rollback()
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "AUTO_PAY_ABOVE_LIMIT", "message": " ".join(problems)},
        )
    await db.commit()
    return serialize_limits(row)
