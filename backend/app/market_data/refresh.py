"""The quote refresh (D-126, D-130): one provider call, quotes into Redis, failures handled.

- transient (rate limit, busy, 5xx, network): skip, then wait 1, 2, 4 … 30 minutes
- quota (1009 daily, 1010 monthly, 1022 keyless anonymous limit): pause until the reset
  (UTC midnight, the 1st of next month, or an hour for the keyless pool) and email
  SUPERADMIN once per pause
- config (bad or missing key, endpoint not in the plan): pause an hour, email SUPERADMIN
  once per hour; it starts again by itself once the key is fixed
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.notifier import SUPERADMINS, AdminNotifier
from app.core.redis import get_redis
from app.market_data import ASSETS, cache, get_provider, provider_problem
from app.market_data.base import FailureKind, MarketDataError, PriceProvider
from app.market_data.peg import check_peg

logger = logging.getLogger(__name__)

MAX_BACKOFF_MINUTES = 30
_ALERT_ABOUT = uuid.uuid5(uuid.NAMESPACE_URL, "market-data")


def pause_until(error: MarketDataError, now: datetime) -> datetime:
    """When a quota or config pause ends."""
    if error.kind == FailureKind.QUOTA and error.period == "monthly":
        first = (now.replace(day=1) + timedelta(days=32)).replace(day=1)
        return first.replace(hour=0, minute=0, second=0, microsecond=0)
    if error.kind == FailureKind.QUOTA and error.period == "daily":
        return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return now + timedelta(hours=1)


async def _first_time(key: str, seconds: int) -> bool:
    try:
        return bool(await (await get_redis()).set(f"alerts:{key}", "1", nx=True, ex=seconds))
    except RedisError:
        return True


async def _alert(db: AsyncSession, error: MarketDataError, provider: str, until: datetime) -> None:
    event = (
        "admin_market_data_quota" if error.kind == FailureKind.QUOTA else "admin_market_data_config"
    )
    if not await _first_time(f"market:{event}", 3600):
        return
    AdminNotifier.notify(
        db,
        event,
        SUPERADMINS,
        {
            "provider": provider,
            "code": error.code or "",
            "message": str(error),
            "period": error.period or "",
            "paused_until": until.strftime("%Y-%m-%d %H:%M UTC"),
        },
        about=_ALERT_ABOUT,
    )


async def refresh_quotes(
    db: AsyncSession, *, provider: PriceProvider | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """One refresh (the caller commits, for the alerts). Returns what happened."""
    now = now or datetime.now(UTC)
    if provider is None:
        problem = provider_problem()
        if problem is not None:
            await cache.update_status(provider=None, problem=problem, checked_at=now)
            return {"skipped": problem}
        provider = get_provider()
        assert provider is not None
    paused = await cache.read_until(cache.PAUSED_KEY)
    if paused is not None and paused > now:
        return {"skipped": f"paused until {paused.isoformat()}"}
    cooldown = await cache.read_until(cache.COOLDOWN_KEY)
    if cooldown is not None and cooldown > now:
        return {"skipped": f"cooling down until {cooldown.isoformat()}"}

    try:
        quotes = await provider.quotes(list(ASSETS))
    except MarketDataError as error:
        return await _failed(db, error, provider.name, now)
    finally:
        await provider.aclose()

    await cache.write_quotes(quotes)
    await cache.reset_backoff()
    peg_event = await check_peg(db, quotes["USDC"]) if "USDC" in quotes else None
    await cache.write_until(cache.COOLDOWN_KEY, None)
    await cache.write_until(cache.PAUSED_KEY, None)
    credits = getattr(provider, "last_credit_count", None)
    await cache.update_status(
        provider=provider.name,
        problem=None,
        last_success_at=now,
        last_error=None,
        last_error_code=None,
        last_error_kind=None,
        last_error_at=None,
        paused_until=None,
        cooldown_until=None,
        last_credit_count=credits,
    )
    result: dict[str, Any] = {"quotes": sorted(quotes), "credits": credits}
    if peg_event:
        result["alert"] = peg_event
    return result


async def _failed(
    db: AsyncSession, error: MarketDataError, provider: str, now: datetime
) -> dict[str, Any]:
    logger.warning("Market data refresh failed (%s %s): %s", error.kind, error.code, error)
    fields: dict[str, Any] = {
        "provider": provider,
        "last_error": str(error),
        "last_error_code": error.code,
        "last_error_kind": error.kind.value,
        "last_error_at": now,
    }
    if error.kind == FailureKind.TRANSIENT:
        streak = await cache.next_backoff()
        until = now + timedelta(minutes=min(2 ** (streak - 1), MAX_BACKOFF_MINUTES))
        await cache.write_until(cache.COOLDOWN_KEY, until)
        await cache.update_status(**fields, cooldown_until=until)
        return {"failed": error.kind.value, "code": error.code, "retry_after": until.isoformat()}
    if error.kind in (FailureKind.QUOTA, FailureKind.CONFIG):
        until = pause_until(error, now)
        await cache.write_until(cache.PAUSED_KEY, until)
        await cache.update_status(**fields, paused_until=until)
        await _alert(db, error, provider, until)
        return {"failed": error.kind.value, "code": error.code, "paused_until": until.isoformat()}
    await cache.update_status(**fields)
    return {"failed": error.kind.value, "code": error.code}
