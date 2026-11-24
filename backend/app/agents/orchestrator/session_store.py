# orchestrator/session_store.py
import redis.asyncio as aioredis

from app.agents.orchestrator.schema import JobSessionState
from app.core.config import settings


class SessionStore:
    """Job session state in Redis (`session:{id}`), with a TTL from settings."""

    def __init__(self) -> None:
        self.redis = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        self.ttl = settings.ORCHESTRATOR_SESSION_TTL_SECONDS

    async def save(self, state: JobSessionState) -> None:
        """Store the session state, resetting its TTL."""
        await self.redis.set(f"session:{state.session_id}", state.model_dump_json(), ex=self.ttl)

    async def get(self, session_id: str) -> JobSessionState | None:
        """Load the session state, or None if it expired or never existed."""
        raw = await self.redis.get(f"session:{session_id}")
        if not raw:
            return None
        return JobSessionState.model_validate_json(raw)

    async def delete(self, session_id: str) -> None:
        """Remove the session state."""
        await self.redis.delete(f"session:{session_id}")
