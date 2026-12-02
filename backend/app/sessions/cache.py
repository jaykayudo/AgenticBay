"""The Redis copy of a session row (the row stays the source of truth).

Read-mostly callers (socket auth, phase checks before work) use `get`; every
write path calls `invalidate`. A flushed or missing cache only costs a query.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.models.sessions import Session

logger = logging.getLogger(__name__)

_PREFIX = "session_row"
_TTL_SECONDS = 600


def snapshot(session: Session) -> dict[str, Any]:
    """The cached fields of a session."""
    return {
        "id": str(session.id),
        "user_id": str(session.user_id),
        "agent_id": str(session.agent_id) if session.agent_id else None,
        "phase": session.phase.value,
        "created_via": session.created_via.value,
    }


async def get(db: AsyncSession, session_id: uuid.UUID) -> dict[str, Any] | None:
    """The session snapshot from Redis, else from the database (and cached)."""
    key = f"{_PREFIX}:{session_id}"
    try:
        cached = await (await get_redis()).get(key)
    except RedisError:
        cached = None
    if cached:
        return dict(json.loads(cached))
    session = await db.get(Session, session_id)
    if session is None:
        return None
    data = snapshot(session)
    try:
        await (await get_redis()).set(key, json.dumps(data), ex=_TTL_SECONDS)
    except RedisError:
        logger.warning("Session cache write failed for %s", session_id)
    return data


async def invalidate(session_id: uuid.UUID) -> None:
    """Drop the cached copy; the next read goes to the database."""
    try:
        await (await get_redis()).delete(f"{_PREFIX}:{session_id}")
    except RedisError:
        logger.warning("Session cache clear failed for %s", session_id)
