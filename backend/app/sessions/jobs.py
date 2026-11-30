"""Every job transition with its effects (D-23, D-52, cancel policy).

Each method moves the job with a guarded UPDATE and, only if that UPDATE
changed the row, stages in the same transaction:
- protocol messages to the user agent and service agent (`Outbound`)
- the user's notification (`NotificationSender`)
- money events (`job.accepted`, `job.cancelled`, `job.failed`; Phase 9 acts on them)
- releasing the session (IN_JOB → CONNECTED) when the job no longer blocks it

So the orchestrator, the REST endpoints and the beat tasks all behave the same,
and re-running a task is a no-op.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.platform_settings import JOBS_ACCEPTANCE_WINDOW_HOURS, platform_settings
from app.core.transitions import transition
from app.models.agents import Agent, AgentAction
from app.models.jobs import CancelOutcome, CancelReason, Job, JobStatus
from app.models.sessions import CloseReason
from app.notifications.sender import NotificationSender
from app.outbox import OutboxWriter
from app.payments.invoices import InvoiceService
from app.sessions.errors import InvalidPhaseError, NotFoundError
from app.sessions.inputs import InputService
from app.sessions.outbound import Outbound
from app.sessions.service import SessionService
from app.sessions.states import JOB_CANCELLABLE, JOB_DONE_FOR_SESSION, JOB_MACHINE

JOB_ACCEPTED = "job.accepted"
JOB_CANCELLED = "job.cancelled"
JOB_FAILED = "job.failed"

J = JobStatus


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def when(value: datetime | None) -> str:
    """A timestamp for people (notifications)."""
    return value.strftime("%Y-%m-%d %H:%M UTC") if value else ""


_SERVICE_FEE_BACK = "The service fee is refunded to you."
CANCEL_TEXT: dict[tuple[CancelReason, CancelOutcome], str] = {
    (CancelReason.USER, CancelOutcome.REFUND_ALL): "You cancelled it before work started; "
    "anything you paid is refunded.",
    (CancelReason.USER, CancelOutcome.REFUND_SERVICE_FEE): "You cancelled it and the agent "
    "confirmed. " + _SERVICE_FEE_BACK,
    (CancelReason.USER, CancelOutcome.NO_REFUND): "You cancelled it while the agent was "
    "working and the agent didn't confirm in time, so there is no refund. If you think "
    "that's wrong, contact support.",
    (CancelReason.DEADLINE, CancelOutcome.REFUND_SERVICE_FEE): "The agent didn't deliver "
    "before the deadline. " + _SERVICE_FEE_BACK,
    (CancelReason.ADMIN, CancelOutcome.REFUND_ALL): "An administrator closed the session "
    "before work started; anything you paid is refunded.",
    (CancelReason.ADMIN, CancelOutcome.REFUND_SERVICE_FEE): "An administrator closed the "
    "session. " + _SERVICE_FEE_BACK,
}


def serialize_job(job: Job) -> dict[str, Any]:
    """A job for protocol messages and API responses."""
    return {
        "jobId": str(job.id),
        "sessionId": str(job.session_id),
        "seq": job.seq,
        "status": job.status.value,
        "action": job.action,
        "arguments": job.arguments,
        "deliverable": job.service_response,
        "spendReport": job.spend_report,
        "paidAt": _iso(job.paid_at),
        "deliverDeadline": _iso(job.deliver_deadline),
        "deliveredAt": _iso(job.delivered_at),
        "acceptDeadline": _iso(job.accept_deadline),
        "acceptedAt": _iso(job.accepted_at),
        "acceptedAutomatically": job.accepted_automatically,
        "cancelRequestedAt": _iso(job.cancel_requested_at),
        "cancelledAt": _iso(job.cancelled_at),
        "cancelReason": job.cancel_reason,
        "cancelOutcome": job.cancel_outcome,
        "cancelNote": job.cancel_note,
        "failedAt": _iso(job.failed_at),
        "failureReason": job.failure_reason,
        "createdAt": _iso(job.created_at),
    }


# A form the agent is still waiting on can't be answered once the job is here
_ENDS_INPUTS = frozenset(
    {JobStatus.DELIVERED, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.EXPIRED}
)


class JobService:
    """Job transitions; stage messages on `out` and commit, then `out.flush()`."""

    def __init__(self, db: AsyncSession, out: Outbound | None = None) -> None:
        self.db = db
        self.out = out or Outbound(db)
        self.sessions = SessionService(db, self.out)
        self.notify = NotificationSender(db)

    async def load(self, job_id: uuid.UUID) -> Job:
        """The job (fresh from the database), or NotFoundError."""
        job = await self.db.get(Job, job_id, populate_existing=True)
        if job is None:
            raise NotFoundError("Job not found.")
        return job

    async def load_for_user(self, job_id: uuid.UUID, user_id: uuid.UUID) -> Job:
        """The caller's own job, or NotFoundError."""
        job = await self.load(job_id)
        if job.buyer_id != user_id:
            raise NotFoundError("Job not found.")
        return job

    async def _move(
        self,
        job_id: uuid.UUID,
        target: JobStatus,
        from_states: Iterable[JobStatus],
        values: dict[str, Any] | None = None,
    ) -> Job | None:
        moved = await transition(
            self.db,
            Job,
            job_id,
            target,
            machine=JOB_MACHINE,
            from_states=from_states,
            values=values,
        )
        if not moved:
            return None
        job = await self.load(job_id)
        if target in _ENDS_INPUTS:
            reason = f"The job is {target.value.lower()}."
            await InputService(self.db, self.out).cancel_for_job(job, reason)
        if target in JOB_DONE_FOR_SESSION:
            await self.sessions.release(job.session_id)
        return job

    async def notify_buyer(self, event: str, job: Job, **extra: Any) -> None:
        """Send the job's buyer a job notification (staged in this transaction)."""
        await self._notify(event, job, **extra)

    async def _notify(self, event: str, job: Job, **extra: Any) -> None:
        agent = await self.db.get(Agent, job.agent_id)
        self.notify.job_event(
            event,
            job.buyer_id,
            job_id=job.id,
            session_id=job.session_id,
            seq=job.seq,
            agent_name=agent.name if agent else "The agent",
            action=job.action,
            **extra,
        )

    async def _update(self, job: Job, **extra: Any) -> None:
        await self.out.to_user(
            job.session_id, "JOB_UPDATE", {**serialize_job(job), **extra}, job_id=job.id
        )

    # ── Payment and work ─────────────────────────────────────────────────────────

    async def awaiting_payment(self, job_id: uuid.UUID) -> Job | None:
        """CREATED → AWAITING_PAYMENT: the agent asked for payment (an invoice exists)."""
        return await self._move(job_id, J.AWAITING_PAYMENT, {J.CREATED})

    async def paid(self, job_id: uuid.UUID) -> Job | None:
        """AWAITING_PAYMENT → IN_PROGRESS (the matcher saw the invoice paid); the
        delivery deadline starts now."""
        job = await self.load(job_id)
        action = await self.db.get(AgentAction, job.action_id) if job.action_id else None
        now = datetime.now(UTC)
        moved = await self._move(
            job_id,
            J.IN_PROGRESS,
            {J.AWAITING_PAYMENT},
            {"paid_at": now, "deliver_deadline": now + await self.sessions.max_duration(action)},
        )
        if moved is not None:
            await self._update(moved)
        return moved

    async def working(self, job_id: uuid.UUID) -> Job | None:
        """CREATED → IN_PROGRESS: the agent started a job that needs no payment."""
        return await self._move(job_id, J.IN_PROGRESS, {J.CREATED})

    async def deliver(
        self,
        job_id: uuid.UUID,
        result: dict[str, Any],
        spend_report: dict[str, Any] | None = None,
    ) -> Job:
        """JOB_DONE: → DELIVERED and the acceptance window starts (D-23). A funded
        job may report where its principal went (`spend_report`, optional)."""
        hours = await platform_settings.get(self.db, JOBS_ACCEPTANCE_WINDOW_HOURS)
        now = datetime.now(UTC)
        job = await self._move(
            job_id,
            J.DELIVERED,
            {J.CREATED, J.IN_PROGRESS},
            {
                "delivered_at": now,
                "accept_deadline": now + timedelta(hours=hours),
                "service_response": result,
                "spend_report": spend_report,
            },
        )
        if job is None:
            raise InvalidPhaseError(
                "JOB_DONE is only accepted for a job that is in progress (or needs no payment)."
            )
        await self.out.to_user(
            job.session_id,
            "JOB_DONE",
            {
                "job_id": str(job.id),
                "message": result.get("message", ""),
                "details": result.get("details", {}),
                "spend_report": spend_report,
                "accept_deadline": _iso(job.accept_deadline),
                "next_suggested_commands": ["ACCEPT", "DISPUTE"],
            },
            job_id=job.id,
        )
        await self._notify("job_delivered", job, accept_deadline=when(job.accept_deadline))
        return job

    # ── Acceptance ───────────────────────────────────────────────────────────────

    async def accept(self, job_id: uuid.UUID, *, automatic: bool = False) -> Job:
        """DELIVERED → ACCEPTED (by the user, or by the deadline): the payout may go."""
        job = await self._accept(job_id, {J.DELIVERED}, automatic=automatic)
        if job is None:
            raise InvalidPhaseError("Only a delivered job can be accepted.")
        return job

    async def withdraw_dispute(self, job_id: uuid.UUID) -> Job | None:
        """DISPUTED → ACCEPTED: a withdrawn dispute counts as acceptance (D-53)."""
        return await self._accept(job_id, {J.DISPUTED}, automatic=False)

    async def auto_accept(self, job_id: uuid.UUID) -> Job | None:
        """The acceptance deadline passed without a dispute (beat task)."""
        return await self._accept(job_id, {J.DELIVERED}, automatic=True)

    async def _accept(
        self, job_id: uuid.UUID, from_states: set[JobStatus], *, automatic: bool
    ) -> Job | None:
        now = datetime.now(UTC)
        job = await self._move(
            job_id,
            J.ACCEPTED,
            from_states,
            {"accepted_at": now, "accepted_automatically": automatic, "completed_at": now},
        )
        if job is None:
            return None
        OutboxWriter.add(
            self.db,
            JOB_ACCEPTED,
            aggregate_type="job",
            aggregate_id=job.id,
            payload={"job_id": str(job.id), "automatic": automatic},
        )
        await self._update(job)
        await self.out.to_service(
            job.session_id, {"type": "JOB_ACCEPTED", "data": {"job_id": str(job.id)}}, job_id=job.id
        )
        if automatic:
            await self._notify("job_auto_accepted", job)
        return job

    async def settle(self, job_id: uuid.UUID) -> Job | None:
        """ACCEPTED → SETTLED: every invoice of the job is paid out (Phase 9)."""
        job = await self._move(job_id, J.SETTLED, {J.ACCEPTED})
        if job is not None:
            await self._update(job)
        return job

    async def mark_disputed(self, job_id: uuid.UUID) -> Job | None:
        """DELIVERED → DISPUTED (the dispute service opens the record)."""
        return await self._move(job_id, J.DISPUTED, {J.DELIVERED})

    async def mark_resolved(self, job_id: uuid.UUID) -> Job | None:
        """DISPUTED → RESOLVED (Phase 9 resolution)."""
        return await self._move(job_id, J.RESOLVED, {J.DISPUTED})

    # ── Cancel (D-52 and the cancel policy) ──────────────────────────────────────

    async def request_cancel(self, job_id: uuid.UUID, note: str | None = None) -> Job:
        """The user cancels, optionally saying why (`note`, FE-09).

        - before IN_PROGRESS: cancelled at once, everything refunded
        - IN_PROGRESS: the agent is asked (CANCEL, with the note as `reason`); a
          CANCEL_ACK within `jobs.cancel_ack_seconds` refunds the service fee, silence
          refunds nothing
        - from DELIVERED on: INVALID_PHASE (D-52)
        """
        job = await self.load(job_id)
        if job.status not in JOB_CANCELLABLE:
            raise InvalidPhaseError(
                "This job can't be cancelled any more: once delivered, accept or dispute it."
            )
        if note and not job.cancel_note:
            job.cancel_note = note.strip()[:500]
            await self.db.flush()
        if job.status in (J.CREATED, J.AWAITING_PAYMENT):
            cancelled = await self._cancel(
                job_id,
                {J.CREATED, J.AWAITING_PAYMENT},
                CancelReason.USER,
                CancelOutcome.REFUND_ALL,
            )
            if cancelled is None:
                raise InvalidPhaseError("The job changed state; try again.")
            return cancelled
        if job.cancel_requested_at is not None:
            return job  # already asked; waiting for the agent
        job.cancel_requested_at = datetime.now(UTC)
        await self.db.flush()
        cancel: dict[str, Any] = {"job_id": str(job.id)}
        if job.cancel_note:
            cancel["reason"] = job.cancel_note
        await self.out.to_service(job.session_id, {"type": "CANCEL", "data": cancel}, job_id=job.id)
        await self._update(job, cancelPending=True)
        return job

    async def cancel_acknowledged(self, job_id: uuid.UUID) -> Job | None:
        """CANCEL_ACK in time: cancelled, service fee refunded."""
        job = await self.load(job_id)
        if job.status != J.IN_PROGRESS or job.cancel_requested_at is None:
            return None
        return await self._cancel(
            job_id, {J.IN_PROGRESS}, CancelReason.USER, CancelOutcome.REFUND_SERVICE_FEE
        )

    async def cancel_timed_out(self, job_id: uuid.UUID) -> Job | None:
        """No CANCEL_ACK within the window: cancelled without a refund."""
        job = await self.load(job_id)
        if job.status != J.IN_PROGRESS or job.cancel_requested_at is None:
            return None
        return await self._cancel(
            job_id, {J.IN_PROGRESS}, CancelReason.USER, CancelOutcome.NO_REFUND
        )

    async def deadline_passed(self, job_id: uuid.UUID) -> Job | None:
        """No JOB_DONE by the delivery deadline: cancelled, service fee refunded."""
        job = await self._cancel(
            job_id,
            {J.CREATED, J.IN_PROGRESS},
            CancelReason.DEADLINE,
            CancelOutcome.REFUND_SERVICE_FEE,
        )
        if job is not None:
            await self.out.to_service(
                job.session_id,
                {"type": "CANCEL", "data": {"job_id": str(job.id), "reason": "DEADLINE"}},
                job_id=job.id,
            )
        return job

    async def force_close_session(self, session_id: uuid.UUID, reason: CloseReason) -> bool:
        """Close a session in any phase (admin): end its open job first, then close."""
        job = await self.sessions.open_job(session_id)
        if job is not None:
            await self.end_for_closed_session(job)
        return await self.sessions.close(session_id, reason)

    async def end_for_closed_session(self, job: Job) -> Job | None:
        """An admin force-closes the session: end its open job without blaming anyone."""
        if job.status == J.DELIVERED:
            return await self._accept(job.id, {J.DELIVERED}, automatic=True)
        outcome = (
            CancelOutcome.REFUND_ALL
            if job.status in (J.CREATED, J.AWAITING_PAYMENT)
            else CancelOutcome.REFUND_SERVICE_FEE
        )
        cancelled = await self._cancel(job.id, JOB_CANCELLABLE, CancelReason.ADMIN, outcome)
        if cancelled is not None:
            await self.out.to_service(
                job.session_id,
                {"type": "CANCEL", "data": {"job_id": str(job.id), "reason": "ADMIN"}},
                job_id=job.id,
            )
        return cancelled

    async def _cancel(
        self,
        job_id: uuid.UUID,
        from_states: Iterable[JobStatus],
        reason: CancelReason,
        outcome: CancelOutcome,
    ) -> Job | None:
        now = datetime.now(UTC)
        job = await self._move(
            job_id,
            J.CANCELLED,
            from_states,
            {
                "cancelled_at": now,
                "completed_at": now,
                "cancel_reason": reason.value,
                "cancel_outcome": outcome.value,
            },
        )
        if job is None:
            return None
        # Unpaid invoices of the job go with it; later deposits to them are refunded.
        await InvoiceService(self.db).cancel_for_job(job.id)
        OutboxWriter.add(
            self.db,
            JOB_CANCELLED,
            aggregate_type="job",
            aggregate_id=job.id,
            payload={"job_id": str(job.id), "reason": reason.value, "outcome": outcome.value},
        )
        await self._update(job)
        await self._notify("job_cancelled", job, reason_text=CANCEL_TEXT[reason, outcome])
        return job

    # ── Failure and expiry ───────────────────────────────────────────────────────

    async def fail(self, job_id: uuid.UUID, reason: str) -> Job | None:
        """The agent reported FAILED: the service fee is refunded (Phase 9)."""
        now = datetime.now(UTC)
        job = await self._move(
            job_id,
            J.FAILED,
            {J.CREATED, J.IN_PROGRESS},
            {"failed_at": now, "completed_at": now, "failure_reason": reason[:2000]},
        )
        if job is None:
            return None
        OutboxWriter.add(
            self.db,
            JOB_FAILED,
            aggregate_type="job",
            aggregate_id=job.id,
            payload={"job_id": str(job.id), "reason": reason[:500]},
        )
        await self._update(job)
        await self._notify("job_failed", job, reason=reason[:500])
        return job

    async def expire(self, job_id: uuid.UUID) -> Job | None:
        """AWAITING_PAYMENT → EXPIRED: the invoice was never paid."""
        job = await self._move(
            job_id, J.EXPIRED, {J.AWAITING_PAYMENT}, {"completed_at": datetime.now(UTC)}
        )
        if job is not None:
            await self._update(job)
            await self.out.to_service(
                job.session_id,
                {"type": "CANCEL", "data": {"job_id": str(job.id), "reason": "EXPIRED"}},
                job_id=job.id,
            )
        return job
