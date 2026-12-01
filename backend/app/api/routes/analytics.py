"""The user's analytics (FE-11): `GET /me/analytics`."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.core.aggregate_cache import cached_aggregate
from app.dashboard.analytics import AnalyticsRangeError, Granularity, user_analytics
from app.models.users import User
from app.payments.core.enums import Chain
from app.schemas.dashboard import AnalyticsRead

router = APIRouter(prefix="/me", tags=["analytics"])


@router.get("/analytics", response_model=AnalyticsRead)
async def get_analytics(
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
    granularity: Granularity = Query(default="day"),
    chain: Chain | None = Query(default=None),
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """KPIs (with the previous period), spend and jobs over time, top agents, spend by
    category and recent jobs, for `from`–`to` (inclusive; default the last 30 days)."""
    last = end or datetime.now(UTC).date()
    first = start or last - timedelta(days=29)
    try:
        params = {
            "user": str(user.id),
            "from": first.isoformat(),
            "to": last.isoformat(),
            "granularity": granularity,
            "chain": chain.value if chain else None,
        }
        return await cached_aggregate(
            "user_analytics",
            params,
            lambda: user_analytics(
                db,
                user.id,
                first=first,
                last=last,
                granularity=granularity,
                chain=chain.value if chain else None,
            ),
        )
    except AnalyticsRangeError as exc:
        raise HTTPException(
            status_code=422, detail={"code": "INVALID_RANGE", "message": str(exc)}
        ) from exc
