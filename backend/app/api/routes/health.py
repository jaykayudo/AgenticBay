"""Liveness and readiness checks, outside /api (D-106): `/health` and `/health/detailed`."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.core.redis import get_redis

router = APIRouter(route_class=CommittingRoute, prefix="/health", tags=["health"])


class HealthRead(BaseModel):
    status: Literal["ok"]


class DetailedHealthRead(BaseModel):
    status: Literal["ok", "degraded"]
    checks: dict[str, str]


@router.get("", response_model=HealthRead)
async def health_check() -> HealthRead:
    """The process is up (compose and load balancer liveness)."""
    return HealthRead(status="ok")


@router.get("/detailed", response_model=DetailedHealthRead)
async def detailed_health(db: AsyncSession = Depends(get_session)) -> DetailedHealthRead:
    """The database and Redis answer."""
    checks: dict[str, str] = {"api": "ok", "database": "unknown", "redis": "unknown"}
    try:
        await db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        checks["database"] = f"error: {exc}"
    try:
        redis = await get_redis()
        await redis.ping()  # type: ignore[misc]
        checks["redis"] = "ok"
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        checks["redis"] = f"error: {exc}"
    overall: Literal["ok", "degraded"] = (
        "ok" if all(v == "ok" for v in checks.values()) else "degraded"
    )
    return DetailedHealthRead(status=overall, checks=checks)
