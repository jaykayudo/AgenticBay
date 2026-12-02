from __future__ import annotations

import logging

from app.core.database import AsyncSessionLocal
from app.repositories.api_key_repo import ApiKeyRepository
from app.tasks.tracking import tracked_task

logger = logging.getLogger(__name__)


@tracked_task("api_keys.expire")
async def expire_old_keys() -> dict[str, int]:
    """Mark expired API keys inactive."""
    async with AsyncSessionLocal() as session:
        count = await ApiKeyRepository(session).expire_stale_keys()
        await session.commit()
    if count:
        logger.info("Expired %d API key(s)", count)
    return {"expired": count}


@tracked_task("audit.cleanup")
async def cleanup_old_audit_logs() -> dict[str, int]:
    """Delete API-key audit logs older than one year."""
    async with AsyncSessionLocal() as session:
        count = await ApiKeyRepository(session).delete_old_audit_logs()
        await session.commit()
    if count:
        logger.info("Deleted %d old API key audit log(s)", count)
    return {"deleted": count}
