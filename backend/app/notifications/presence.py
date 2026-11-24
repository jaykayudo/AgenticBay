"""Whether a user has a live notification socket (any web instance).

Each socket refreshes `presence:{user_id}` on connect and on every client message
(the client pings at least every PRESENCE_TTL_SECONDS / 2). Push is skipped while
the key exists, unless the event is high-priority.
"""

from __future__ import annotations

import uuid

from app.core.config import settings
from app.core.redis import get_redis


def _key(user_id: uuid.UUID | str) -> str:
    return f"presence:{user_id}"


async def touch(user_id: uuid.UUID | str) -> None:
    """Mark the user online for PRESENCE_TTL_SECONDS."""
    await (await get_redis()).set(_key(user_id), "1", ex=settings.PRESENCE_TTL_SECONDS)


async def is_online(user_id: uuid.UUID | str) -> bool:
    """True if any instance saw a live socket for the user recently."""
    return bool(await (await get_redis()).exists(_key(user_id)))
