"""Session and job timers, run by Celery beat (`app.tasks.session_tasks`).

Each function finds due rows, then handles each in its own transaction through
the same services the orchestrator uses, so protocol messages, notifications and
outbox events come out identical. The guarded transitions make re-runs no-ops.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import AsyncSessionLocal
from app.core.platform_settings import (
    JOBS_ACCEPTANCE_REMINDER_HOURS,
    JOBS_CANCEL_ACK_SECONDS,
    SESSIONS_INACTIVITY_HOURS,
    platform_settings,
)
from app.models.agents import Agent
from app.models.invoices import Invoice
from app.models.jobs import Job, JobStatus
from app.models.sessions import CloseReason, Session, SessionPhase
from app.notifications.sender import NotificationSender
from app.sessions.disputes import DisputeService
from app.sessions.jobs import JobService, when
from app.sessions.outbound import Outbound, unit_of_work
from app.sessions.service import SessionService

logger = logging.getLogger(__name__)

Factory = async_sessionmaker[AsyncSession]
_BATCH = 200


async def _each(
    ids: list[uuid.UUID],
    action: Callable[[AsyncSession, Outbound, uuid.UUID], Awaitable[object]],
    factory: Factory,
    name: str,
) -> int:
    done = 0
    for item_id in ids:
        try:
            async with unit_of_work(factory) as (db, out):
                if await action(db, out, item_id):
                    done += 1
        except Exception:
            logger.exception("%s failed for %s", name, item_id)
    return done


async def _ids(factory: Factory, stmt: object) -> list[uuid.UUID]:
    async with factory() as db:
        return list(await db.scalars(stmt))  # type: ignore[call-overload]


async def auto_accept(*, now: datetime | None = None, factory: Factory = AsyncSessionLocal) -> int:
    """Accept DELIVERED jobs past their acceptance deadline (D-23). DISPUTED jobs are
    never DELIVERED, so they are skipped by construction."""
    current = now or datetime.now(UTC)
    ids = await _ids(
        factory,
        select(Job.id)
        .where(Job.status == JobStatus.DELIVERED, Job.accept_deadline <= current)
        .limit(_BATCH),
    )

    async def act(db: AsyncSession, out: Outbound, job_id: uuid.UUID) -> object:
        return await JobService(db, out).auto_accept(job_id)

    return await _each(ids, act, factory, "jobs.auto_accept")


async def delivery_deadline(
    *, now: datetime | None = None, factory: Factory = AsyncSessionLocal
) -> dict[str, int]:
    """Cancel jobs not delivered by their deadline; expire jobs whose invoice expired."""
    current = now or datetime.now(UTC)
    overdue = await _ids(
        factory,
        select(Job.id)
        .where(
            Job.status.in_((JobStatus.CREATED, JobStatus.IN_PROGRESS)),
            Job.deliver_deadline <= current,
            Job.cancel_requested_at.is_(None),
        )
        .limit(_BATCH),
    )
    unpaid = await _ids(
        factory,
        select(Job.id)
        .join(Invoice, Invoice.job_id == Job.id)
        .where(Job.status == JobStatus.AWAITING_PAYMENT, Invoice.expires_at <= current)
        .limit(_BATCH),
    )

    async def cancel(db: AsyncSession, out: Outbound, job_id: uuid.UUID) -> object:
        return await JobService(db, out).deadline_passed(job_id)

    async def expire(db: AsyncSession, out: Outbound, job_id: uuid.UUID) -> object:
        return await JobService(db, out).expire(job_id)

    return {
        "cancelled": await _each(overdue, cancel, factory, "jobs.delivery_deadline"),
        "expired": await _each(unpaid, expire, factory, "jobs.delivery_deadline"),
    }


async def cancel_timeouts(
    *, now: datetime | None = None, factory: Factory = AsyncSessionLocal
) -> int:
    """End cancel requests the agent didn't acknowledge in time (no refund)."""
    current = now or datetime.now(UTC)
    async with factory() as db:
        seconds = await platform_settings.get(db, JOBS_CANCEL_ACK_SECONDS)
    ids = await _ids(
        factory,
        select(Job.id)
        .where(
            Job.status == JobStatus.IN_PROGRESS,
            Job.cancel_requested_at <= current - timedelta(seconds=seconds),
        )
        .limit(_BATCH),
    )

    async def act(db: AsyncSession, out: Outbound, job_id: uuid.UUID) -> object:
        return await JobService(db, out).cancel_timed_out(job_id)

    return await _each(ids, act, factory, "jobs.cancel_timeouts")


async def remind_acceptance(
    *, now: datetime | None = None, factory: Factory = AsyncSessionLocal
) -> int:
    """Tell users their delivered job is accepted automatically soon (once per job)."""
    current = now or datetime.now(UTC)
    async with factory() as db:
        hours = await platform_settings.get(db, JOBS_ACCEPTANCE_REMINDER_HOURS)
    ids = await _ids(
        factory,
        select(Job.id)
        .where(
            Job.status == JobStatus.DELIVERED,
            Job.accept_reminded_at.is_(None),
            Job.accept_deadline > current,
            Job.accept_deadline <= current + timedelta(hours=hours),
        )
        .limit(_BATCH),
    )

    async def act(db: AsyncSession, out: Outbound, job_id: uuid.UUID) -> object:
        jobs = JobService(db, out)
        job = await jobs.load(job_id)
        if job.status != JobStatus.DELIVERED or job.accept_reminded_at is not None:
            return False
        job.accept_reminded_at = current
        await jobs.notify_buyer(
            "acceptance_window_ending", job, accept_deadline=when(job.accept_deadline)
        )
        return True

    return await _each(ids, act, factory, "jobs.remind_acceptance")


async def auto_close(*, now: datetime | None = None, factory: Factory = AsyncSessionLocal) -> int:
    """Close idle sessions with no open job (`sessions.inactivity_hours`)."""
    current = now or datetime.now(UTC)
    async with factory() as db:
        hours = await platform_settings.get(db, SESSIONS_INACTIVITY_HOURS)
    ids = await _ids(
        factory,
        select(Session.id)
        .where(
            Session.phase.in_((SessionPhase.STARTED, SessionPhase.CONNECTED)),
            Session.last_user_activity_at <= current - timedelta(hours=hours),
        )
        .limit(_BATCH),
    )

    async def act(db: AsyncSession, out: Outbound, session_id: uuid.UUID) -> object:
        sessions = SessionService(db, out)
        if not await sessions.close(session_id, CloseReason.INACTIVITY):
            return False
        session = await sessions.load(session_id)
        agent = await db.get(Agent, session.agent_id) if session.agent_id else None
        NotificationSender(db).session_closed(
            session.user_id,
            session_id=session_id,
            agent_name=agent.name if agent else None,
            reason_text=f"It was idle for {hours} hours. Start a new session any time.",
        )
        return True

    return await _each(ids, act, factory, "sessions.auto_close")


async def remind_dispute_admins(*, factory: Factory = AsyncSessionLocal) -> int:
    """Remind FINANCE and SUPERADMIN about disputes waiting `disputes.reminder_hours`."""
    async with factory() as db:
        count = await DisputeService(db).remind_admins()
        await db.commit()
    return count
