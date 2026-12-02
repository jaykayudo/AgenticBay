"""Timers (D-23), disputes (D-53), reviews (D-33) and new-session routing (D-25)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.llm import BaseLLMProvider, LLMResponse, LLMResult
from app.models.agents import Agent
from app.models.disputes import Dispute, DisputeReason, DisputeStatus
from app.models.invoices import Invoice, InvoiceStatus
from app.models.jobs import CancelOutcome, Job, JobStatus
from app.models.outbox import OutboxEvent
from app.models.reviews import ReviewAuthorKind
from app.models.sessions import Session, SessionPhase
from app.payments.matcher import expire_due
from app.sessions import timers
from app.sessions.disputes import DisputeService
from app.sessions.errors import InvalidPhaseError, NotFoundError
from app.sessions.reviews import handle_review_submitted, submit_review
from app.sessions.routing import check_prompt_fit
from tests.test_sessions.conftest import (
    add,
    make_invoice,
    make_job,
    make_session,
    outbox_types,
    reload,
    to_service,
    to_user,
    user,
)

Factory = async_sessionmaker[AsyncSession]
NOW = datetime.now(UTC)


async def session_with(
    factory: Factory, world: dict[str, Any], status: JobStatus, **job_kw: Any
) -> tuple[Session, Job]:
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    job = await make_job(factory, session, status, **job_kw)
    return session, job


# ── Timers ────────────────────────────────────────────────────────────────────


async def test_auto_accept_fires_after_the_window_and_skips_disputes(
    factory: Factory, world: dict[str, Any]
) -> None:
    _, due = await session_with(
        factory, world, JobStatus.DELIVERED, accept_deadline=NOW - timedelta(minutes=1)
    )
    _, early = await session_with(
        factory, world, JobStatus.DELIVERED, accept_deadline=NOW + timedelta(hours=1)
    )
    _, disputed = await session_with(
        factory, world, JobStatus.DISPUTED, accept_deadline=NOW - timedelta(hours=1)
    )

    assert await timers.auto_accept(factory=factory) == 1
    assert await timers.auto_accept(factory=factory) == 0, "re-running is a no-op"

    accepted = await reload(factory, Job, due.id)
    assert (accepted.status, accepted.accepted_automatically) == (JobStatus.ACCEPTED, True)
    assert (await reload(factory, Job, early.id)).status == JobStatus.DELIVERED
    assert (await reload(factory, Job, disputed.id)).status == JobStatus.DISPUTED
    assert (await reload(factory, Session, accepted.session_id)).phase == SessionPhase.CONNECTED
    types = await outbox_types(factory)
    assert types.count("job.accepted") == 1 and "notify:job_auto_accepted" in types


async def test_delivery_deadline_cancels_overdue_jobs(
    factory: Factory, world: dict[str, Any]
) -> None:
    session, overdue = await session_with(
        factory, world, JobStatus.IN_PROGRESS, deliver_deadline=NOW - timedelta(minutes=1)
    )
    _, on_time = await session_with(
        factory, world, JobStatus.IN_PROGRESS, deliver_deadline=NOW + timedelta(minutes=10)
    )

    result = await timers.delivery_deadline(factory=factory)

    assert result == {"cancelled": 1}
    cancelled = await reload(factory, Job, overdue.id)
    assert (cancelled.status, cancelled.cancel_reason, cancelled.cancel_outcome) == (
        JobStatus.CANCELLED,
        "DEADLINE",
        CancelOutcome.REFUND_SERVICE_FEE,
    )
    assert (await to_service(factory, session.id))[-1]["type"] == "CANCEL"
    assert (await reload(factory, Job, on_time.id)).status == JobStatus.IN_PROGRESS


async def test_an_expired_invoice_expires_its_job(factory: Factory, world: dict[str, Any]) -> None:
    session, unpaid = await session_with(factory, world, JobStatus.AWAITING_PAYMENT)
    invoice = await make_invoice(factory, unpaid, expires_in_minutes=-5)

    assert await expire_due(factory=factory) == 1

    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.EXPIRED
    assert (await reload(factory, Job, unpaid.id)).status == JobStatus.EXPIRED
    assert [m["type"] for m in (await to_user(factory, session.id))[-2:]] == [
        "INVOICE_EXPIRED",
        "JOB_UPDATE",
    ]
    assert await expire_due(factory=factory) == 0, "idempotent"


async def test_unacknowledged_cancel_ends_without_refund(
    factory: Factory, world: dict[str, Any]
) -> None:
    _, late = await session_with(
        factory,
        world,
        JobStatus.IN_PROGRESS,
        cancel_requested_at=NOW - timedelta(minutes=5),
    )
    _, fresh = await session_with(factory, world, JobStatus.IN_PROGRESS, cancel_requested_at=NOW)

    assert await timers.cancel_timeouts(now=NOW, factory=factory) == 1

    job = await reload(factory, Job, late.id)
    assert (job.status, job.cancel_outcome) == (JobStatus.CANCELLED, CancelOutcome.NO_REFUND)
    assert (await reload(factory, Job, fresh.id)).status == JobStatus.IN_PROGRESS


async def test_acceptance_reminder_goes_once(factory: Factory, world: dict[str, Any]) -> None:
    _, soon = await session_with(
        factory, world, JobStatus.DELIVERED, accept_deadline=NOW + timedelta(hours=2)
    )
    await session_with(
        factory, world, JobStatus.DELIVERED, accept_deadline=NOW + timedelta(hours=20)
    )

    assert await timers.remind_acceptance(factory=factory) == 1
    assert await timers.remind_acceptance(factory=factory) == 0

    assert (await reload(factory, Job, soon.id)).accept_reminded_at is not None
    assert (await outbox_types(factory)).count("notify:acceptance_window_ending") == 1


async def test_auto_close_closes_idle_sessions_without_open_jobs(
    factory: Factory, world: dict[str, Any]
) -> None:
    old = NOW - timedelta(hours=30)
    idle = await make_session(
        factory,
        world["buyer"],
        SessionPhase.CONNECTED,
        agent_id=world["agent"].id,
        last_user_activity_at=old,
    )
    busy, _ = await session_with(factory, world, JobStatus.IN_PROGRESS)
    async with factory() as db:
        row = await db.get(Session, busy.id)
        row.last_user_activity_at = old
        await db.commit()
    active = await make_session(
        factory, world["buyer"], SessionPhase.STARTED, last_user_activity_at=NOW
    )

    assert await timers.auto_close(factory=factory) == 1

    closed = await reload(factory, Session, idle.id)
    assert (closed.phase, closed.close_reason) == (SessionPhase.CLOSED, "INACTIVITY")
    assert (await reload(factory, Session, busy.id)).phase == SessionPhase.IN_JOB
    assert (await reload(factory, Session, active.id)).phase == SessionPhase.STARTED
    assert "notify:session_closed" in await outbox_types(factory)
    assert (await to_user(factory, idle.id))[-1]["type"] == "SESSION_CLOSED"


# ── Disputes ──────────────────────────────────────────────────────────────────


async def delivered(factory: Factory, world: dict[str, Any], **kw: Any) -> Job:
    _, job = await session_with(
        factory,
        world,
        JobStatus.DELIVERED,
        delivered_at=NOW,
        accept_deadline=kw.pop("accept_deadline", NOW + timedelta(hours=10)),
    )
    return job


async def open_dispute(factory: Factory, job: Job, user_id: uuid.UUID) -> Dispute:
    async with factory() as db:
        dispute = await DisputeService(db).open(
            job.id, user_id, reason=DisputeReason.WRONG_RESULT, description="Wrong doc"
        )
        await db.commit()
    return dispute


async def test_only_the_jobs_user_can_dispute_inside_the_window(
    factory: Factory, world: dict[str, Any]
) -> None:
    job = await delivered(factory, world)
    stranger = user()
    await add(factory, stranger)
    with pytest.raises(NotFoundError):
        await open_dispute(factory, job, stranger.id)

    expired = await delivered(factory, world, accept_deadline=NOW - timedelta(minutes=1))
    with pytest.raises(InvalidPhaseError, match="window"):
        await open_dispute(factory, expired, world["buyer"].id)

    _, running = await session_with(factory, world, JobStatus.IN_PROGRESS)
    with pytest.raises(InvalidPhaseError):
        await open_dispute(factory, running, world["buyer"].id)


async def test_withdrawing_a_dispute_accepts_the_job(
    factory: Factory, world: dict[str, Any]
) -> None:
    job = await delivered(factory, world)
    dispute = await open_dispute(factory, job, world["buyer"].id)

    async with factory() as db:
        await DisputeService(db).withdraw(dispute.id, world["buyer"].id)
        await db.commit()

    assert (await reload(factory, Dispute, dispute.id)).status == DisputeStatus.WITHDRAWN
    assert (await reload(factory, Job, job.id)).status == JobStatus.ACCEPTED
    assert "job.accepted" in await outbox_types(factory)


async def test_one_agent_response_and_review_flow(factory: Factory, world: dict[str, Any]) -> None:
    job = await delivered(factory, world)
    dispute = await open_dispute(factory, job, world["buyer"].id)

    async with factory() as db:
        service = DisputeService(db)
        await service.agent_respond(dispute.id, agent_id=world["agent"].id, text="It was right")
        with pytest.raises(InvalidPhaseError, match="already"):
            await service.agent_respond(dispute.id, agent_id=world["agent"].id, text="again")
        reviewed = await service.start_review(dispute.id)
        with pytest.raises(InvalidPhaseError):
            await service.start_review(dispute.id)
        await db.commit()
    assert reviewed.status == DisputeStatus.UNDER_REVIEW


async def test_admins_are_reminded_every_reminder_hours(
    factory: Factory, world: dict[str, Any]
) -> None:
    job = await delivered(factory, world)
    dispute = await open_dispute(factory, job, world["buyer"].id)
    async with factory() as db:
        row = await db.get(Dispute, dispute.id)
        row.opened_at = NOW - timedelta(hours=25)
        await db.commit()

    async with factory() as db:
        assert await DisputeService(db).remind_admins(now=NOW) == 1
        await db.commit()
    async with factory() as db:
        assert await DisputeService(db).remind_admins(now=NOW + timedelta(hours=1)) == 0
        assert await DisputeService(db).remind_admins(now=NOW + timedelta(hours=24)) == 1
        await db.commit()
    assert (await outbox_types(factory)).count("admin:admin_dispute_reminder") == 2


# ── Reviews ───────────────────────────────────────────────────────────────────


async def test_reviews_only_by_the_user_once_after_acceptance(
    factory: Factory, world: dict[str, Any]
) -> None:
    _, open_job = await session_with(factory, world, JobStatus.DELIVERED)
    _, accepted = await session_with(factory, world, JobStatus.ACCEPTED)
    stranger = user()
    await add(factory, stranger)

    async with factory() as db:
        with pytest.raises(InvalidPhaseError):
            await submit_review(db, open_job.id, world["buyer"].id, rating=5, comment=None)
        with pytest.raises(NotFoundError):
            await submit_review(db, accepted.id, stranger.id, rating=5, comment=None)
        first = await submit_review(db, accepted.id, world["buyer"].id, rating=4, comment="good")
        edited = await submit_review(db, accepted.id, world["buyer"].id, rating=5, comment="great")
        await db.commit()

    assert first.id == edited.id and edited.rating == 5, "a second submit edits the same review"
    types = await outbox_types(factory)
    assert types.count("notify:review_received") == 1, "the owner is told once"
    assert types.count("review.submitted") == 2


async def test_review_edits_stop_after_the_edit_window(
    factory: Factory, world: dict[str, Any]
) -> None:
    _, job = await session_with(factory, world, JobStatus.ACCEPTED)
    async with factory() as db:
        review = await submit_review(db, job.id, world["buyer"].id, rating=3, comment=None)
        review.editable_until = NOW - timedelta(minutes=1)
        await db.commit()

    async with factory() as db:
        with pytest.raises(InvalidPhaseError, match="edited"):
            await submit_review(db, job.id, world["buyer"].id, rating=5, comment=None)


async def test_review_handler_recomputes_the_rating_and_the_index(
    factory: Factory, world: dict[str, Any]
) -> None:
    agent_id = world["agent"].id
    async with factory() as db:
        await db.execute(
            text("INSERT INTO agent_embeddings (agent_id, rating) VALUES (:id, 0)"),
            {"id": str(agent_id)},
        )
        await db.commit()
    for rating in (5, 2):
        _, job = await session_with(factory, world, JobStatus.ACCEPTED)
        async with factory() as db:
            await submit_review(
                db,
                job.id,
                world["buyer"].id,
                rating=rating,
                comment=None,
                author_kind=ReviewAuthorKind.USER_AGENT_ON_BEHALF,
            )
            await db.commit()

    async with factory() as db:
        event = await db.scalar(
            select(OutboxEvent).where(OutboxEvent.event_type == "review.submitted").limit(1)
        )
        await handle_review_submitted(db, event)
        await db.commit()
        indexed = await db.scalar(
            text("SELECT rating FROM agent_embeddings WHERE agent_id = :id"), {"id": str(agent_id)}
        )

    assert float((await reload(factory, Agent, agent_id)).avg_rating) == 3.5
    assert indexed == 3.5


# ── New-session routing ───────────────────────────────────────────────────────


class Verdict(BaseLLMProvider):
    provider_name = "fake"

    def __init__(self, raw: str) -> None:
        super().__init__("fake")
        self.raw = raw

    async def _complete(self, **kw: Any) -> LLMResponse:
        return LLMResponse(text=self.raw, model="fake")

    async def _complete_with_tools(self, **kw: Any) -> LLMResult:
        raise NotImplementedError

    async def aclose(self) -> None:
        pass


@pytest.mark.parametrize(
    ("verdict", "redirect", "ask"),
    [
        ('{"fits": true, "action": "summarize", "confidence": 0.9, "reason": "ok"}', False, False),
        ('{"fits": false, "confidence": 0.95, "reason": "translation"}', True, False),
        ('{"fits": false, "confidence": 0.4, "reason": "maybe"}', False, True),
    ],
)
async def test_prompt_fit_routes_or_asks(
    factory: Factory, world: dict[str, Any], verdict: str, redirect: bool, ask: bool
) -> None:
    session = await make_session(
        factory, world["buyer"], SessionPhase.CONNECTED, agent_id=world["agent"].id
    )
    async with factory() as db:
        row = await db.get(Session, session.id)
        result = await check_prompt_fit(
            db, row, world["buyer"], "Translate this", provider=Verdict(verdict)
        )
        await db.commit()

    assert (result.redirect_session_id is not None, result.ask_user) == (redirect, ask)
    if redirect:
        new = await reload(factory, Session, result.redirect_session_id)
        assert (new.initial_prompt, new.phase, new.user_id) == (
            "Translate this",
            SessionPhase.STARTED,
            world["buyer"].id,
        )
    assert (await reload(factory, Session, session.id)).phase == SessionPhase.CONNECTED


async def test_any_prompt_fits_before_an_agent_is_connected(
    factory: Factory, world: dict[str, Any]
) -> None:
    session = await make_session(factory, world["buyer"])
    async with factory() as db:
        row = await db.get(Session, session.id)
        result = await check_prompt_fit(db, row, world["buyer"], "anything", provider=Verdict("x"))
    assert result.fits and result.redirect_session_id is None
