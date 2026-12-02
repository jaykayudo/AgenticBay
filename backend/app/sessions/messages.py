"""The session message log (C-9): every chat and protocol message, in `seq` order."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic_core import to_jsonable_python
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.sessions import MessageDirection, MessageKind, Session, SessionMessage


async def append(
    db: AsyncSession,
    session_id: uuid.UUID,
    *,
    direction: MessageDirection,
    kind: MessageKind,
    type: str,
    payload: dict[str, Any],
    job_id: uuid.UUID | None = None,
    delivered: bool = False,
) -> SessionMessage:
    """Add a message with the session's next `seq`.

    The counter is bumped with an UPDATE, which locks the session row until the
    caller commits, so concurrent writers get consecutive numbers.
    """
    seq = (
        await db.execute(
            update(Session)
            .where(Session.id == session_id)
            .values(last_message_seq=Session.last_message_seq + 1)
            .returning(Session.last_message_seq)
            .execution_options(synchronize_session=False)
        )
    ).scalar_one()
    message = SessionMessage(
        session_id=session_id,
        job_id=job_id,
        seq=seq,
        direction=direction,
        kind=kind,
        type=type[:50],
        payload=to_jsonable_python(payload),
        delivered_at=datetime.now(UTC) if delivered else None,
    )
    db.add(message)
    await db.flush()
    # Whoever commits this tells the session's feed followers (see `feed_sessions`).
    db.info.setdefault(FEED_SESSIONS, set()).add(session_id)
    return message


FEED_SESSIONS = "feed_sessions"


def feed_sessions(db: AsyncSession) -> set[uuid.UUID]:
    """Sessions that got messages in this database session (and forget them)."""
    found: set[uuid.UUID] = db.info.pop(FEED_SESSIONS, set())
    return found


async def undelivered(
    db: AsyncSession, session_id: uuid.UUID, direction: MessageDirection
) -> list[SessionMessage]:
    """Messages to one peer not yet delivered, oldest first."""
    rows = await db.scalars(
        select(SessionMessage)
        .where(
            SessionMessage.session_id == session_id,
            SessionMessage.direction == direction,
            SessionMessage.delivered_at.is_(None),
        )
        .order_by(SessionMessage.seq)
    )
    return list(rows)


async def transcript(
    db: AsyncSession, session_id: uuid.UUID, *, job_id: uuid.UUID | None = None
) -> list[SessionMessage]:
    """Every message of the session (or of one job), in order."""
    stmt = select(SessionMessage).where(SessionMessage.session_id == session_id)
    if job_id is not None:
        stmt = stmt.where(SessionMessage.job_id == job_id)
    return list(await db.scalars(stmt.order_by(SessionMessage.seq)))


def serialize(message: SessionMessage) -> dict[str, Any]:
    """A message for API responses (admin transcript, session detail)."""
    return {
        "seq": message.seq,
        "direction": message.direction.value,
        "kind": message.kind.value,
        "type": message.type,
        "jobId": str(message.job_id) if message.job_id else None,
        "payload": message.payload,
        "createdAt": message.created_at,
        "deliveredAt": message.delivered_at,
    }
