from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.core.config import settings
from app.models.api_keys import ApiKey, ApiKeyScope
from app.models.users import User
from app.services.api_key_service import (
    ALL_SCOPES,
    SCOPE_RATE_LIMITS,
    ApiKeyLimitError,
    ApiKeyNotFoundError,
    ApiKeyService,
    KeyLimits,
    mode_prefix,
)

router = APIRouter(route_class=CommittingRoute, prefix="/keys", tags=["api-keys"])


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


def _scope_values(value: list[ApiKeyScope | str] | None) -> list[str] | None:
    if value is None:
        return None
    return [item.value if isinstance(item, ApiKeyScope) else item for item in value]


class ApiKeyLimitsFields(APIModel):
    """A key's spend limits (USDC), chains and IP allowlist."""

    spend_limit_per_job: Decimal | None = Field(default=None, gt=0)
    spend_limit_per_day: Decimal | None = Field(default=None, gt=0)
    allowed_chains: list[str] | None = Field(default=None, max_length=10)
    ip_allowlist: list[str] | None = Field(default=None, max_length=50)

    def limits(self) -> KeyLimits:
        return KeyLimits(
            spend_limit_per_job=self.spend_limit_per_job,
            spend_limit_per_day=self.spend_limit_per_day,
            allowed_chains=self.allowed_chains,
            ip_allowlist=self.ip_allowlist,
        )


class ApiKeyCreateRequest(ApiKeyLimitsFields):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[ApiKeyScope | str] = Field(default_factory=lambda: list(ALL_SCOPES))
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)

    @field_validator("scopes")
    @classmethod
    def normalize_scopes(cls, value: list[ApiKeyScope | str] | None) -> list[str] | None:
        return _scope_values(value)


class ApiKeyUpdateRequest(ApiKeyLimitsFields):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    scopes: list[ApiKeyScope | str] | None = None
    # Limits to remove: spend_limit_per_job, spend_limit_per_day
    clear: list[str] = Field(default_factory=list)

    @field_validator("scopes")
    @classmethod
    def normalize_scopes(cls, value: list[ApiKeyScope | str] | None) -> list[str] | None:
        return _scope_values(value)


class ApiKeyRevokeRequest(APIModel):
    reason: str | None = Field(default=None, max_length=255)


class ApiKeyRead(APIModel):
    id: uuid.UUID
    name: str
    key_prefix: str
    network_mode: str | None
    scopes: list[Any]
    spend_limit_per_job: Decimal | None
    spend_limit_per_day: Decimal | None
    allowed_chains: list[Any]
    ip_allowlist: list[Any]
    is_active: bool
    expires_at: datetime | None
    last_used_at: datetime | None
    usage_count: int
    revoked_at: datetime | None
    revoked_reason: str | None
    created_at: datetime
    updated_at: datetime


class ApiKeyCreatedResponse(ApiKeyRead):
    key: str
    warning: str = "Save this key securely. You will not see it again."


class ApiKeyUsageResponse(APIModel):
    key_id: str
    name: str
    usage_count: int
    last_used_at: str | None
    last_used_ip: str | None
    last_used_user_agent: str | None
    daily_usage: list[dict[str, Any]]
    recent_events: list[dict[str, Any]]


def _serialize_key(api_key: ApiKey) -> ApiKeyRead:
    return ApiKeyRead(
        id=api_key.id,
        name=api_key.name,
        key_prefix=api_key.key_prefix,
        network_mode=api_key.network_mode,
        scopes=api_key.scopes,
        spend_limit_per_job=api_key.spend_limit_per_job,
        spend_limit_per_day=api_key.spend_limit_per_day,
        allowed_chains=api_key.allowed_chains,
        ip_allowlist=api_key.ip_allowlist,
        is_active=api_key.is_active,
        expires_at=api_key.expires_at,
        last_used_at=api_key.last_used_at,
        usage_count=api_key.usage_count,
        revoked_at=api_key.revoked_at,
        revoked_reason=api_key.revoked_reason,
        created_at=api_key.created_at,
        updated_at=api_key.updated_at,
    )


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    return request.client.host if request.client else None


def _map_service_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ApiKeyNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, ApiKeyLimitError):
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers=headers,
        )
    if isinstance(exc, ValueError):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="API key operation failed.",
    )


@router.get("", response_model=list[ApiKeyRead])
async def list_api_keys(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> list[ApiKeyRead]:
    keys = await ApiKeyService(db).list_keys(current_user.id)
    return [_serialize_key(key) for key in keys]


@router.post("", response_model=ApiKeyCreatedResponse, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    payload: ApiKeyCreateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> ApiKeyCreatedResponse:
    try:
        created = await ApiKeyService(db).generate_key(
            user_id=current_user.id,
            name=payload.name,
            scopes=[str(p) for p in payload.scopes],
            expires_in_days=payload.expires_in_days,
            limits=payload.limits(),
            ip=_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except Exception as exc:
        raise _map_service_error(exc) from exc

    serialized = _serialize_key(created.api_key).model_dump()
    return ApiKeyCreatedResponse(**serialized, key=created.raw_key)


class ApiKeyLimitsRead(BaseModel):
    max_active_keys: int
    max_created_per_day: int
    key_prefix: str
    scopes: list[str]
    scope_rate_limits: dict[str, int]


@router.get("/limits/current", response_model=ApiKeyLimitsRead)
async def get_api_key_limits() -> ApiKeyLimitsRead:
    """The plan's key limits (shown in Settings → API keys)."""
    return ApiKeyLimitsRead(
        max_active_keys=settings.API_KEY_MAX_ACTIVE,
        max_created_per_day=settings.API_KEY_MAX_PER_DAY,
        key_prefix=mode_prefix(),
        scopes=list(ALL_SCOPES),
        scope_rate_limits={str(k): v for k, v in SCOPE_RATE_LIMITS.items()},
    )


@router.get("/{key_id}", response_model=ApiKeyRead)
async def get_api_key(
    key_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> ApiKeyRead:
    try:
        key = await ApiKeyService(db).get_key(key_id, current_user.id)
        return _serialize_key(key)
    except Exception as exc:
        raise _map_service_error(exc) from exc


@router.patch("/{key_id}", response_model=ApiKeyRead)
async def update_api_key(
    key_id: uuid.UUID,
    payload: ApiKeyUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> ApiKeyRead:
    try:
        key = await ApiKeyService(db).update_key(
            key_id,
            current_user.id,
            name=payload.name,
            scopes=[str(p) for p in payload.scopes] if payload.scopes is not None else None,
            limits=payload.limits(),
            clear=frozenset(payload.clear),
        )
        return _serialize_key(key)
    except Exception as exc:
        raise _map_service_error(exc) from exc


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    key_id: uuid.UUID,
    request: Request,
    payload: ApiKeyRevokeRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> Response:
    try:
        await ApiKeyService(db).revoke_key(
            key_id,
            current_user.id,
            reason=payload.reason if payload else None,
            ip=_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as exc:
        raise _map_service_error(exc) from exc


@router.post("/{key_id}/rotate", response_model=ApiKeyCreatedResponse)
async def rotate_api_key(
    key_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> ApiKeyCreatedResponse:
    try:
        created = await ApiKeyService(db).rotate_key(
            key_id,
            current_user.id,
            ip=_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except Exception as exc:
        raise _map_service_error(exc) from exc

    serialized = _serialize_key(created.api_key).model_dump()
    return ApiKeyCreatedResponse(**serialized, key=created.raw_key)


@router.get("/{key_id}/usage", response_model=ApiKeyUsageResponse)
async def get_api_key_usage(
    key_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> ApiKeyUsageResponse:
    try:
        usage = await ApiKeyService(db).get_usage(key_id, current_user.id)
        return ApiKeyUsageResponse(**usage)
    except Exception as exc:
        raise _map_service_error(exc) from exc
