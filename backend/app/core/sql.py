"""SQL helpers that work on Postgres and on the SQLite the unit tests use."""

from __future__ import annotations

from typing import Any

from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession


def insert_for(db: AsyncSession, model: Any) -> Any:
    """An INSERT for the session's dialect (both support ON CONFLICT)."""
    dialect = db.get_bind().dialect.name
    return (sqlite.insert if dialect == "sqlite" else postgresql.insert)(model)


async def insert_ignore(
    db: AsyncSession, model: Any, values: dict[str, Any], *, conflict: list[str]
) -> bool:
    """INSERT … ON CONFLICT (conflict) DO NOTHING; True if a row was inserted."""
    statement = (
        insert_for(db, model).values(**values).on_conflict_do_nothing(index_elements=conflict)
    )
    result = await db.execute(statement)
    return bool(getattr(result, "rowcount", 0))
