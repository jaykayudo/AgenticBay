"""Indexer heartbeats in Redis, and the stale-heartbeat alert (beat, every minute).

Each indexer's stream and sweep loops write `indexers:heartbeat:<name>` (an ISO
timestamp) while they run. `check()` alerts OPS and SUPERADMIN once per outage
when a heartbeat is missing or older than the indexer's threshold, and clears
the alert when it beats again.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.notifier import AdminNotifier
from app.core.redis import get_redis
from app.indexers.base import ChainIndexer
from app.models.admin import AdminRole

logger = logging.getLogger(__name__)

_PREFIX = "indexers:heartbeat"
_ALERTED = "indexers:stale_alerted"
_TTL_SECONDS = 7 * 24 * 3600


async def beat(name: str, *, now: datetime | None = None) -> None:
    """Record that the indexer is alive. Never raises."""
    try:
        await (await get_redis()).set(
            f"{_PREFIX}:{name}", (now or datetime.now(UTC)).isoformat(), ex=_TTL_SECONDS
        )
    except RedisError:
        logger.warning("Heartbeat write failed for %s", name)


async def last_beat(name: str) -> datetime | None:
    """The indexer's last heartbeat, or None."""
    try:
        raw = await (await get_redis()).get(f"{_PREFIX}:{name}")
    except RedisError:
        return None
    if raw is None:
        return None
    return datetime.fromisoformat(raw.decode() if isinstance(raw, bytes) else str(raw))


@dataclass(frozen=True)
class IndexerHealth:
    """One indexer's liveness, for the admin page and the alert."""

    name: str
    chain: str
    last_beat: datetime | None
    threshold_seconds: int
    stale: bool


async def health(indexer: ChainIndexer, *, now: datetime | None = None) -> IndexerHealth:
    """Whether the indexer's heartbeat is fresh."""
    current = now or datetime.now(UTC)
    seen = await last_beat(indexer.name)
    stale = seen is None or (current - seen).total_seconds() > indexer.stale_after_seconds
    return IndexerHealth(
        indexer.name, indexer.chain.value, seen, indexer.stale_after_seconds, stale
    )


async def check(
    db: AsyncSession, indexers: list[ChainIndexer], *, now: datetime | None = None
) -> list[str]:
    """Alert once per outage for stale indexers; returns the names alerted now."""
    redis = await get_redis()
    alerted = []
    for indexer in indexers:
        state = await health(indexer, now=now)
        key = f"{_ALERTED}:{indexer.name}"
        if not state.stale:
            await redis.delete(key)
            continue
        if not await redis.set(key, "1", nx=True, ex=_TTL_SECONDS):
            continue  # already alerted for this outage
        AdminNotifier.notify(
            db,
            "admin_indexer_stale",
            [AdminRole.OPS, AdminRole.SUPERADMIN],
            {
                "indexer": indexer.name,
                "chain": indexer.chain.value,
                "last_seen": state.last_beat.isoformat() if state.last_beat else None,
                "threshold_seconds": state.threshold_seconds,
            },
            about=_about(indexer.name),
        )
        logger.error("Indexer %s is stale (last beat %s)", indexer.name, state.last_beat)
        alerted.append(indexer.name)
    return alerted


def _about(name: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"indexer:{name}")
