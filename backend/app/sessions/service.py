"""Creating, connecting, closing sessions and opening their jobs (D-25)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.platform_settings import JOBS_DEFAULT_MAX_DURATION_MINUTES, platform_settings
from app.core.transitions import transition
from app.models.agents import Agent, AgentAction
from app.models.jobs import Job, JobStatus
from app.models.sessions import CloseReason, Session, SessionOrigin, SessionPhase
from app.models.users import User
from app.sessions.errors import InvalidPhaseError, NotFoundError
from app.sessions.outbound import Outbound
from app.sessions.states import JOB_OPEN, SESSION_MACHINE


class SessionService:
    """Session rows and their phase changes; messages go through `out`."""

    def __init__(self, db: AsyncSession, out: Outbound | None = None) -> None:
        self.db = db
        self.out = out or Outbound(db)

    # ── Reading ──────────────────────────────────────────────────────────────────

    async def load(self, session_id: uuid.UUID) -> Session:
        """The session, or NotFoundError."""
        session = await self.db.get(Session, session_id, populate_existing=True)
        if session is None:
            raise NotFoundError("Session not found.")
        return session

    async def load_for_user(self, session_id: uuid.UUID, user_id: uuid.UUID) -> Session:
        """The caller's own session, or NotFoundError (never reveals others' sessions)."""
        session = await self.load(session_id)
        if session.user_id != user_id:
            raise NotFoundError("Session not found.")
        return session

    async def open_job(self, session_id: uuid.UUID) -> Job | None:
        """The session's job that still blocks it (not yet done for the session), if any."""
        job: Job | None = await self.db.scalar(
            select(Job)
            .where(Job.session_id == session_id, Job.status.in_(JOB_OPEN))
            .order_by(Job.seq.desc())
            .limit(1)
        )
        return job

    async def latest_job(self, session_id: uuid.UUID) -> Job | None:
        """The session's most recent job."""
        job: Job | None = await self.db.scalar(
            select(Job).where(Job.session_id == session_id).order_by(Job.seq.desc()).limit(1)
        )
        return job

    # ── Lifecycle ────────────────────────────────────────────────────────────────

    async def create(
        self,
        user: User,
        *,
        created_via: SessionOrigin = SessionOrigin.WEB,
        initial_prompt: str | None = None,
    ) -> Session:
        """A new STARTED session row; exists before any socket connects (GAP-ORC-01)."""
        session = Session(
            user_id=user.id,
            phase=SessionPhase.STARTED,
            created_via=created_via,
            initial_prompt=initial_prompt,
            last_user_activity_at=datetime.now(UTC),
        )
        self.db.add(session)
        await self.db.flush()
        return session

    async def touch(self, session_id: uuid.UUID) -> None:
        """The user did something: push back auto-close."""
        await self.db.execute(
            update(Session)
            .where(Session.id == session_id)
            .values(last_user_activity_at=datetime.now(UTC))
            .execution_options(synchronize_session=False)
        )

    async def bind_agent(self, session_id: uuid.UUID, agent_id: uuid.UUID) -> bool:
        """STARTED → CONNECTED with the agent. False if the session already has one."""
        moved = await transition(
            self.db,
            Session,
            session_id,
            SessionPhase.CONNECTED,
            machine=SESSION_MACHINE,
            from_states={SessionPhase.STARTED},
            column="phase",
            values={"agent_id": agent_id},
        )
        if moved:
            self.out.session_changed(session_id)
        return moved

    async def unbind_agent(self, session_id: uuid.UUID) -> bool:
        """Undo `bind_agent` after a failed handshake (only while no job ever ran)."""
        session = await self.load(session_id)
        if session.job_count:
            return False
        moved = await transition(
            self.db,
            Session,
            session_id,
            SessionPhase.STARTED,
            machine=SESSION_MACHINE,
            from_states={SessionPhase.CONNECTED},
            column="phase",
            values={"agent_id": None},
        )
        if moved:
            self.out.session_changed(session_id)
        return moved

    async def start_job(
        self,
        session_id: uuid.UUID,
        *,
        action: str,
        arguments: dict[str, Any],
        raw_user_request: str | None = None,
    ) -> Job:
        """CONNECTED → IN_JOB and a new job numbered after the last one.

        Raises InvalidPhaseError unless the session is CONNECTED (the previous job is
        done). The UPDATE locks the session row, so two requests can't both start one.
        """
        moved = await transition(
            self.db,
            Session,
            session_id,
            SessionPhase.IN_JOB,
            machine=SESSION_MACHINE,
            from_states={SessionPhase.CONNECTED},
            column="phase",
            values={"job_count": Session.job_count + 1},
        )
        if not moved:
            raise InvalidPhaseError(
                "A new job can only start once the agent is connected and the previous "
                "job is finished."
            )
        session = await self.load(session_id)
        assert session.agent_id is not None
        listed = await self.db.scalar(
            select(AgentAction).where(
                AgentAction.agent_id == session.agent_id,
                AgentAction.name == action,
                AgentAction.is_active.is_(True),
            )
        )
        now = datetime.now(UTC)
        job = Job(
            session_id=session_id,
            seq=session.job_count,
            buyer_id=session.user_id,
            agent_id=session.agent_id,
            action_id=listed.id if listed else None,
            action=action,
            arguments=arguments,
            raw_user_request=raw_user_request,
            status=JobStatus.CREATED,
            started_at=now,
            deliver_deadline=now + await self.max_duration(listed),
        )
        self.db.add(job)
        await self.db.flush()
        self.out.session_changed(session_id)
        return job

    async def max_duration(self, action: AgentAction | None) -> timedelta:
        """How long a job of `action` may take (D-23 delivery deadline)."""
        if action is not None and action.max_duration_minutes:
            return timedelta(minutes=action.max_duration_minutes)
        minutes = await platform_settings.get(self.db, JOBS_DEFAULT_MAX_DURATION_MINUTES)
        return timedelta(minutes=minutes)

    async def release(self, session_id: uuid.UUID) -> bool:
        """IN_JOB → CONNECTED once the open job is done for the session."""
        moved = await transition(
            self.db,
            Session,
            session_id,
            SessionPhase.CONNECTED,
            machine=SESSION_MACHINE,
            from_states={SessionPhase.IN_JOB},
            column="phase",
        )
        if moved:
            self.out.session_changed(session_id)
        return moved

    async def close(self, session_id: uuid.UUID, reason: CloseReason) -> bool:
        """Close the session. Never moves money (GAP-ORC-03).

        Allowed from STARTED and CONNECTED; IN_JOB raises InvalidPhaseError (an admin
        uses `JobService.force_close_session`). Returns False if already closed.
        """
        session = await self.load(session_id)
        if session.phase == SessionPhase.CLOSED:
            return False
        if session.phase == SessionPhase.IN_JOB:
            raise InvalidPhaseError(
                "Finish the current job first: accept or dispute a delivered job, or "
                "cancel one that isn't delivered yet."
            )
        moved = await transition(
            self.db,
            Session,
            session_id,
            SessionPhase.CLOSED,
            machine=SESSION_MACHINE,
            from_states={SessionPhase.STARTED, SessionPhase.CONNECTED},
            column="phase",
            values={"closed_at": datetime.now(UTC), "close_reason": reason.value},
        )
        if not moved:
            return False
        self.out.session_changed(session_id)
        await self.out.to_user(session_id, "SESSION_CLOSED", {"reason": reason.value})
        if session.agent_id is not None:
            await self.out.to_service(
                session_id, {"type": "SESSION_CLOSED", "data": {"reason": reason.value}}
            )
        return True


async def agent_for_connect(db: AsyncSession, agent_id: uuid.UUID) -> Agent | None:
    """The agent with its actions, for CONNECT_AGENT."""
    agent: Agent | None = await db.scalar(
        select(Agent).where(Agent.id == agent_id).options(selectinload(Agent.actions))
    )
    return agent


__all__ = ["SessionService", "agent_for_connect"]
