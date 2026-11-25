"""`indexer_cursors`: where each indexer's stream got to (meaning is the indexer's)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.sql import insert_for
from app.models.deposits import IndexerCursor


async def read(db: AsyncSession, indexer: str, stream_key: str) -> str | None:
    """The stored cursor, or None before the first run."""
    value: str | None = await db.scalar(
        select(IndexerCursor.cursor).where(
            IndexerCursor.indexer == indexer, IndexerCursor.stream_key == stream_key
        )
    )
    return value


async def write(db: AsyncSession, indexer: str, stream_key: str, cursor: str) -> None:
    """Store the cursor (insert or update)."""
    now = datetime.now(UTC)
    statement = (
        insert_for(db, IndexerCursor)
        .values(indexer=indexer, stream_key=stream_key, cursor=cursor, updated_at=now)
        .on_conflict_do_update(
            index_elements=["indexer", "stream_key"], set_={"cursor": cursor, "updated_at": now}
        )
    )
    await db.execute(statement)


async def all_cursors(db: AsyncSession) -> list[IndexerCursor]:
    """Every cursor, for the admin indexer status page."""
    return list(await db.scalars(select(IndexerCursor).order_by(IndexerCursor.indexer)))
