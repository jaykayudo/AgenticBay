"""Recording what every LLM call used (GAP-LLM-03).

`BaseLLMProvider` calls `record_usage` after each provider request, so every
call is counted, including the retries inside `complete_structured`. A recording
failure is logged and never fails the LLM call.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.core.database import AsyncSessionLocal
from app.llm.types import LLMUsage
from app.models.llm_usage import LLMUsageRecord

logger = logging.getLogger(__name__)

PURPOSE_GENERAL = "general"
PURPOSE_USER_AGENT = "user_agent"
PURPOSE_ORCHESTRATOR = "orchestrator"


def _as_uuid(value: uuid.UUID | str | None) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


@dataclass(frozen=True)
class UsageContext:
    """Who a provider's calls are for: the purpose, and the session and user if any."""

    purpose: str = PURPOSE_GENERAL
    session_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None

    @classmethod
    def build(
        cls,
        purpose: str = PURPOSE_GENERAL,
        *,
        session_id: uuid.UUID | str | None = None,
        user_id: uuid.UUID | str | None = None,
    ) -> UsageContext:
        """A context from ids that may arrive as strings; non-UUID strings become None."""
        return cls(purpose, _as_uuid(session_id), _as_uuid(user_id))


@dataclass(frozen=True)
class UsageEvent:
    """One provider call's usage."""

    provider: str
    model: str
    context: UsageContext
    usage: LLMUsage


UsageRecorder = Callable[[UsageEvent], Awaitable[None]]


async def database_recorder(event: UsageEvent) -> None:
    """Write the event as an `llm_usage` row in its own transaction."""
    async with AsyncSessionLocal() as db:
        db.add(
            LLMUsageRecord(
                session_id=event.context.session_id,
                user_id=event.context.user_id,
                provider=event.provider,
                model=event.model[:128],
                purpose=event.context.purpose[:64],
                input_tokens=event.usage.input_tokens,
                output_tokens=event.usage.output_tokens,
            )
        )
        await db.commit()


_recorder: UsageRecorder = database_recorder


def set_usage_recorder(recorder: UsageRecorder) -> UsageRecorder:
    """Replace the recorder (tests); returns the previous one."""
    global _recorder
    previous, _recorder = _recorder, recorder
    return previous


async def record_usage(event: UsageEvent) -> None:
    """Hand the event to the recorder; failures are logged, never raised."""
    try:
        await _recorder(event)
    except Exception:
        logger.exception("Could not record LLM usage for %s/%s", event.provider, event.model)
