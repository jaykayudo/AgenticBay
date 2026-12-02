"""The default usage recorder writes `llm_usage` rows on real Postgres (GAP-LLM-03)."""

from __future__ import annotations

import uuid

from sqlalchemy import delete, select

from app.core.database import AsyncSessionLocal
from app.llm.types import LLMUsage
from app.llm.usage import UsageContext, UsageEvent, record_usage
from app.models.llm_usage import LLMUsageRecord


async def test_record_usage_writes_a_row() -> None:
    session_id = uuid.uuid4()
    event = UsageEvent(
        "anthropic",
        "claude-sonnet-5-5",
        UsageContext("user_agent", session_id, None),
        LLMUsage(input_tokens=120, output_tokens=30),
    )

    await record_usage(event)

    async with AsyncSessionLocal() as db:
        row = await db.scalar(select(LLMUsageRecord).where(LLMUsageRecord.session_id == session_id))
        assert row is not None
        assert (row.provider, row.model, row.purpose) == (
            "anthropic",
            "claude-sonnet-5-5",
            "user_agent",
        )
        assert (row.input_tokens, row.output_tokens) == (120, 30)
        assert row.created_at is not None
        await db.execute(delete(LLMUsageRecord).where(LLMUsageRecord.id == row.id))
        await db.commit()
