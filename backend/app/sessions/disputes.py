"""Opening and handling disputes (D-53). Resolution, which moves money, is Phase 9.

- only the job's user opens one, only while the job is DELIVERED and inside its
  acceptance window; the job becomes DISPUTED and auto-accept skips it
- the agent answers once (DISPUTE_RESPONSE, or the owner dashboard)
- the user may withdraw it: treated as Accept (the payout may go)
- every admin can read it and add notes; FINANCE and SUPERADMIN start the review
- FINANCE and SUPERADMIN are reminded every `disputes.reminder_hours` while it's open
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.notifier import MONEY_ROLES, AdminNotifier
from app.core.config import settings
from app.core.platform_settings import DISPUTES_REMINDER_HOURS, platform_settings
from app.models.agents import Agent
from app.models.disputes import (
    ACTIVE_DISPUTE_STATUSES,
    Dispute,
    DisputeNote,
    DisputeReason,
    DisputeStatus,
)
from app.models.jobs import Job, JobStatus
from app.notifications.sender import NotificationSender
from app.sessions.errors import ForbiddenError, InvalidPhaseError, NotFoundError
from app.sessions.jobs import JobService, serialize_job
from app.sessions.outbound import Outbound


def admin_dispute_url(dispute_id: uuid.UUID) -> str:
    """The admin console page of a dispute."""
    return f"{settings.FRONTEND_URL.rstrip('/')}/admin/disputes/{dispute_id}"


def serialize_dispute(dispute: Dispute) -> dict[str, Any]:
    """A dispute for API responses."""
    return {
        "id": str(dispute.id),
        "jobId": str(dispute.job_id),
        "openedByUserId": str(dispute.opened_by_user_id),
        "reason": dispute.reason.value,
        "description": dispute.description,
        "evidence": dispute.evidence,
        "agentResponse": dispute.agent_response,
        "agentRespondedAt": dispute.agent_responded_at,
        "status": dispute.status.value,
        "outcome": dispute.outcome.value if dispute.outcome else None,
        "resolutionNote": dispute.resolution_note,
        "openedAt": dispute.opened_at,
        "reviewStartedAt": dispute.review_started_at,
        "resolvedAt": dispute.resolved_at,
    }


class DisputeService:
    """Dispute records; stage messages on `out`, commit, then `out.flush()`."""

    def __init__(self, db: AsyncSession, out: Outbound | None = None) -> None:
        self.db = db
        self.out = out or Outbound(db)
        self.jobs = JobService(db, self.out)

    async def load(self, dispute_id: uuid.UUID) -> Dispute:
        """The dispute, or NotFoundError."""
        dispute = await self.db.get(Dispute, dispute_id, populate_existing=True)
        if dispute is None:
            raise NotFoundError("Dispute not found.")
        return dispute

    async def active_for_job(self, job_id: uuid.UUID) -> Dispute | None:
        """The job's OPEN or UNDER_REVIEW dispute, if any."""
        dispute: Dispute | None = await self.db.scalar(
            select(Dispute).where(
                Dispute.job_id == job_id, Dispute.status.in_(ACTIVE_DISPUTE_STATUSES)
            )
        )
        return dispute

    async def open(
        self,
        job_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        reason: DisputeReason,
        description: str,
        evidence: dict[str, Any] | None = None,
    ) -> Dispute:
        """The user disputes a delivered job inside its acceptance window."""
        job = await self.jobs.load_for_user(job_id, user_id)
        if job.status != JobStatus.DELIVERED:
            raise InvalidPhaseError("Only a delivered job, not yet accepted, can be disputed.")
        deadline = job.accept_deadline
        if deadline is not None and deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)  # SQLite returns naive values
        if deadline is not None and deadline <= datetime.now(UTC):
            raise InvalidPhaseError("The acceptance window has ended; the job was accepted.")
        if await self.jobs.mark_disputed(job_id) is None:
            raise InvalidPhaseError("The job changed state; try again.")
        dispute = Dispute(
            job_id=job_id,
            opened_by_user_id=user_id,
            reason=reason,
            description=description,
            evidence=evidence or {},
            status=DisputeStatus.OPEN,
            opened_at=datetime.now(UTC),
        )
        self.db.add(dispute)
        await self.db.flush()
        job = await self.jobs.load(job_id)
        await self.out.to_user(
            job.session_id,
            "JOB_UPDATE",
            {**serialize_job(job), "disputeId": str(dispute.id)},
            job_id=job.id,
        )
        await self.out.to_service(
            job.session_id,
            {
                "type": "DISPUTE_OPENED",
                "data": {
                    "job_id": str(job.id),
                    "dispute_id": str(dispute.id),
                    "reason": reason.value,
                    "description": description,
                },
            },
            job_id=job.id,
        )
        await self._notify_opened(job, dispute)
        return dispute

    async def _notify_opened(self, job: Job, dispute: Dispute) -> None:
        agent = await self.db.get(Agent, job.agent_id)
        agent_name = agent.name if agent else "The agent"
        if agent is not None:
            NotificationSender(self.db).dispute_opened(
                agent.owner_id,
                dispute_id=dispute.id,
                job_id=job.id,
                seq=job.seq,
                agent_name=agent_name,
                reason=dispute.reason.value,
                description=dispute.description,
            )
        AdminNotifier.notify(
            self.db,
            "admin_dispute_opened",
            MONEY_ROLES,
            {
                "dispute_id": dispute.id,
                "job_id": job.id,
                "seq": job.seq,
                "agent_name": agent_name,
                "reason": dispute.reason.value,
                "description": dispute.description,
                "admin_url": admin_dispute_url(dispute.id),
            },
            about=dispute.id,
        )

    async def withdraw(self, dispute_id: uuid.UUID, user_id: uuid.UUID) -> Dispute:
        """The user withdraws: the dispute closes and the job counts as accepted."""
        dispute = await self.load(dispute_id)
        if dispute.opened_by_user_id != user_id:
            raise NotFoundError("Dispute not found.")
        if dispute.status not in ACTIVE_DISPUTE_STATUSES:
            raise InvalidPhaseError("Only an open dispute can be withdrawn.")
        dispute.status = DisputeStatus.WITHDRAWN
        dispute.resolved_at = datetime.now(UTC)
        await self.db.flush()
        await self.jobs.withdraw_dispute(dispute.job_id)
        return dispute

    async def agent_respond(
        self, dispute_id: uuid.UUID, *, agent_id: uuid.UUID, text: str
    ) -> Dispute:
        """The agent's one reply (through the protocol, or its owner's dashboard)."""
        dispute = await self.load(dispute_id)
        job = await self.jobs.load(dispute.job_id)
        if job.agent_id != agent_id:
            raise ForbiddenError("This dispute is about another agent.")
        if dispute.status not in ACTIVE_DISPUTE_STATUSES:
            raise InvalidPhaseError("The dispute is closed.")
        if dispute.agent_response is not None:
            raise InvalidPhaseError("The agent already responded to this dispute.")
        dispute.agent_response = text
        dispute.agent_responded_at = datetime.now(UTC)
        await self.db.flush()
        return dispute

    async def start_review(self, dispute_id: uuid.UUID) -> Dispute:
        """OPEN → UNDER_REVIEW (FINANCE or SUPERADMIN)."""
        dispute = await self.load(dispute_id)
        if dispute.status != DisputeStatus.OPEN:
            raise InvalidPhaseError("Only an OPEN dispute can move to review.")
        dispute.status = DisputeStatus.UNDER_REVIEW
        dispute.review_started_at = datetime.now(UTC)
        await self.db.flush()
        return dispute

    async def add_note(self, dispute_id: uuid.UUID, admin_id: uuid.UUID, body: str) -> DisputeNote:
        """An internal admin note."""
        await self.load(dispute_id)
        note = DisputeNote(dispute_id=dispute_id, admin_id=admin_id, body=body)
        self.db.add(note)
        await self.db.flush()
        return note

    async def notes(self, dispute_id: uuid.UUID) -> list[DisputeNote]:
        """The dispute's notes, oldest first."""
        rows = await self.db.scalars(
            select(DisputeNote)
            .where(DisputeNote.dispute_id == dispute_id)
            .order_by(DisputeNote.created_at)
        )
        return list(rows)

    async def remind_admins(self, *, now: datetime | None = None) -> int:
        """Remind FINANCE and SUPERADMIN of each dispute open `disputes.reminder_hours`.

        A dispute is due when `last_reminded_at` (or `opened_at` if never reminded)
        is at least that old; it is stamped so the next reminder is that much later.
        """
        current = now or datetime.now(UTC)
        hours = await platform_settings.get(self.db, DISPUTES_REMINDER_HOURS)
        cutoff = current - timedelta(hours=hours)
        due = await self.db.scalars(
            select(Dispute)
            .where(
                Dispute.status.in_(ACTIVE_DISPUTE_STATUSES),
                or_(
                    Dispute.last_reminded_at <= cutoff,
                    (Dispute.last_reminded_at.is_(None)) & (Dispute.opened_at <= cutoff),
                ),
            )
            .with_for_update(skip_locked=True)
        )
        count = 0
        for dispute in due:
            job = await self.db.get(Job, dispute.job_id)
            agent = await self.db.get(Agent, job.agent_id) if job else None
            opened = dispute.opened_at
            if opened.tzinfo is None:
                opened = opened.replace(tzinfo=UTC)
            AdminNotifier.notify(
                self.db,
                "admin_dispute_reminder",
                MONEY_ROLES,
                {
                    "dispute_id": dispute.id,
                    "seq": job.seq if job else 0,
                    "agent_name": agent.name if agent else "an agent",
                    "status": dispute.status.value,
                    "opened_at": opened.strftime("%Y-%m-%d %H:%M UTC"),
                    "waiting_hours": int((current - opened).total_seconds() // 3600),
                    "admin_url": admin_dispute_url(dispute.id),
                },
                about=dispute.id,
            )
            dispute.last_reminded_at = current
            count += 1
        await self.db.flush()
        return count


async def count_active(db: AsyncSession) -> int:
    """How many disputes are OPEN or UNDER_REVIEW."""
    return int(
        await db.scalar(
            select(func.count())
            .select_from(Dispute)
            .where(Dispute.status.in_(ACTIVE_DISPUTE_STATUSES))
        )
        or 0
    )
