"""The orchestrator on database state (D-25, D-23, D-52, GAP-ORC-*).

Messages "sent" to a peer are read back from `session_messages`.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.orchestrator.agent import OrchestratorAgent
from app.core.platform_settings import SIM_CONFIRM_DELAY_SECONDS, platform_settings
from app.indexers.base import DepositWriter
from app.indexers.simulated import SimulatedIndexer
from app.models.agents import Agent, AgentAction, AgentStatus, AgentTier
from app.models.disputes import Dispute, DisputeStatus
from app.models.invoices import Invoice, InvoiceStatus
from app.models.jobs import CancelOutcome, Job, JobStatus
from app.models.sessions import MessageDirection, Session, SessionMessage, SessionPhase
from app.payments.core.enums import Chain
from app.payments.matcher import match_pending
from app.payments.providers.simulated import state as sim_state
from app.sessions.states import PHASE_COMMANDS
from tests.fakes import FakeRedis
from tests.test_sessions.conftest import (
    AGENT_KEY,
    FakeAgentServer,
    FakeHealth,
    FakeSearch,
    add,
    agent,
    make_job,
    make_session,
    outbox_types,
    reload,
    sent,
    to_service,
    to_user,
)

Factory = async_sessionmaker[AsyncSession]

# A valid message for every user-agent command (ids filled per test).
COMMANDS: dict[str, dict[str, Any]] = {
    "SEARCH_AGENT": {"message": "summarize this"},
    "CONNECT_AGENT": {"agent_id": "AGENT"},
    "SERVICE_AGENT": {"command": "summarize", "arguments": {"document": "hi"}},
    "ACCEPT": {"job_id": "JOB"},
    "CANCEL": {"job_id": "JOB"},
    "DISPUTE": {"job_id": "JOB", "reason": "WRONG_RESULT", "description": "Not it"},
    "CLOSE": {},
}


def msg(type_: str, data: dict[str, Any] | None = None) -> str:
    return json.dumps({"type": type_, "data": data if data is not None else COMMANDS[type_]})


async def last_error(factory: Factory, session_id: uuid.UUID) -> dict[str, Any]:
    errors = [m for m in await to_user(factory, session_id) if m["type"] == "ERROR"]
    assert errors, "expected an ERROR to the user agent"
    return dict(errors[-1]["data"])


async def connected(factory: Factory, world: dict[str, Any]) -> Session:
    return await make_session(
        factory, world["buyer"], SessionPhase.CONNECTED, agent_id=world["agent"].id
    )


# ── Phase gating (GAP-ORC-06) ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("phase", "command"),
    [
        (phase, command)
        for phase in SessionPhase
        for command in COMMANDS
        if command not in PHASE_COMMANDS[phase]
    ],
)
async def test_commands_out_of_phase_get_invalid_phase(
    orch: OrchestratorAgent,
    factory: Factory,
    world: dict[str, Any],
    phase: SessionPhase,
    command: str,
) -> None:
    session = await make_session(
        factory,
        world["buyer"],
        phase,
        agent_id=None if phase == SessionPhase.STARTED else world["agent"].id,
    )

    await orch.handle_user_message(session.id, msg(command))

    error = await last_error(factory, session.id)
    assert error["error_type"] == "INVALID_PHASE", error
    assert (await reload(factory, Session, session.id)).phase == phase


async def test_unknown_or_malformed_messages_are_validation_errors(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await make_session(factory, world["buyer"])

    await orch.handle_user_message(session.id, "not json")
    await orch.handle_user_message(session.id, json.dumps({"type": "START", "data": {}}))
    await orch.handle_user_message(session.id, json.dumps({"type": "CONNECT_AGENT", "data": {}}))

    errors = [m["data"]["error_type"] for m in await to_user(factory, session.id)]
    assert errors == ["validation_error"] * 3


async def test_every_message_is_logged_with_consecutive_seqs(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await make_session(factory, world["buyer"])

    await orch.handle_user_message(session.id, msg("SEARCH_AGENT"))

    async with factory() as db:
        rows = list(
            await db.scalars(
                select(SessionMessage)
                .where(SessionMessage.session_id == session.id)
                .order_by(SessionMessage.seq)
            )
        )
    assert [(r.seq, r.direction, r.type) for r in rows] == [
        (1, MessageDirection.UA_TO_ORC, "SEARCH_AGENT"),
        (2, MessageDirection.ORC_TO_UA, "SEARCH_AGENT"),
    ]


# ── SEARCH_AGENT ──────────────────────────────────────────────────────────────


async def test_search_returns_agents(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    orch._vector_search = FakeSearch(  # type: ignore[assignment]
        [{"id": "a1", "name": "A", "description": "d", "rating": 4.5, "pricing": {"x": 1}}]
    )
    session = await make_session(factory, world["buyer"])

    await orch.handle_user_message(session.id, msg("SEARCH_AGENT"))

    (reply,) = await to_user(factory, session.id)
    assert reply["type"] == "SEARCH_AGENT"
    assert reply["data"]["agents"][0]["id"] == "a1"


async def test_search_failure_is_reported(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    orch._vector_search = FakeSearch(fail=True)  # type: ignore[assignment]
    session = await make_session(factory, world["buyer"])

    await orch.handle_user_message(session.id, msg("SEARCH_AGENT"))

    assert (await last_error(factory, session.id))["error_type"] == "search_error"


# ── CONNECT_AGENT (one agent per session) ─────────────────────────────────────


async def test_connect_binds_the_agent_and_signs_the_handshake(
    orch: OrchestratorAgent,
    factory: Factory,
    world: dict[str, Any],
    agent_server: FakeAgentServer,
    fake_redis: FakeRedis,
) -> None:
    session = await make_session(factory, world["buyer"])

    await orch.handle_user_message(
        session.id, msg("CONNECT_AGENT", {"agent_id": str(world["agent"].id)})
    )

    row = await reload(factory, Session, session.id)
    assert (row.phase, row.agent_id) == (SessionPhase.CONNECTED, world["agent"].id)
    (connect,) = await to_user(factory, session.id)
    assert connect["type"] == "CONNECT"
    assert connect["data"]["capabilities"] == "I summarize."
    assert [a["name"] for a in connect["data"]["actions"]] == ["summarize"]

    (body,) = agent_server.connects
    assert agent_server.signed == [True]
    assert AGENT_KEY not in json.dumps(body), "the key is never sent in the body"
    assert body["ws_url"].endswith(f"/ws/service/{session.id}?token={body['token']}")
    assert body["reconnect_url"].endswith(f"/api/agent-sessions/{session.id}/token")
    assert any(k.startswith("ws_jti:") for k in fake_redis.values), "single-use jti stored"
    stored = await reload(factory, Agent, world["agent"].id)
    assert stored.capabilities_cache["schema_version"] == 2
    assert connect["data"]["payment_options"]["chains"] == ["ARC"]
    assert connect["data"]["actions"][0]["pricing"]["amount"] == "0.5"


@pytest.mark.parametrize("status", [AgentStatus.PENDING, AgentStatus.SUSPENDED, AgentStatus.PAUSED])
async def test_connect_rejects_agents_that_are_not_active(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any], status: AgentStatus
) -> None:
    other = agent(world["owner"], status=status)
    await add(factory, other)
    session = await make_session(factory, world["buyer"])

    await orch.handle_user_message(session.id, msg("CONNECT_AGENT", {"agent_id": str(other.id)}))

    assert (await last_error(factory, session.id))["error_type"] == "agent_unavailable"
    assert (await reload(factory, Session, session.id)).agent_id is None


async def test_connect_rejected_when_the_session_already_has_an_agent(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await connected(factory, world)
    other = agent(world["owner"])
    await add(factory, other)

    await orch.handle_user_message(session.id, msg("CONNECT_AGENT", {"agent_id": str(other.id)}))

    assert (await last_error(factory, session.id))["error_type"] == "INVALID_PHASE"
    assert (await reload(factory, Session, session.id)).agent_id == world["agent"].id


async def test_connect_to_an_unhealthy_agent_is_refused(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    orch.health_client = FakeHealth(healthy=False)  # type: ignore[assignment]
    session = await make_session(factory, world["buyer"])

    await orch.handle_user_message(
        session.id, msg("CONNECT_AGENT", {"agent_id": str(world["agent"].id)})
    )

    assert (await last_error(factory, session.id))["error_type"] == "agent_unavailable"
    assert (await reload(factory, Session, session.id)).phase == SessionPhase.STARTED


async def test_a_failed_handshake_unbinds_the_agent(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any], agent_server: FakeAgentServer
) -> None:
    agent_server.connect_status = 500
    session = await make_session(factory, world["buyer"])

    await orch.handle_user_message(
        session.id, msg("CONNECT_AGENT", {"agent_id": str(world["agent"].id)})
    )

    row = await reload(factory, Session, session.id)
    assert (row.phase, row.agent_id) == (SessionPhase.STARTED, None)
    assert (await last_error(factory, session.id))["error_type"] == "agent_unavailable"


# ── Jobs ──────────────────────────────────────────────────────────────────────


async def test_service_agent_starts_job_one_and_forwards_the_command(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await connected(factory, world)

    await orch.handle_user_message(session.id, msg("SERVICE_AGENT"))

    assert (await reload(factory, Session, session.id)).phase == SessionPhase.IN_JOB
    async with factory() as db:
        (job,) = list(await db.scalars(select(Job).where(Job.session_id == session.id)))
    assert (job.seq, job.status, job.action, job.arguments) == (
        1,
        JobStatus.CREATED,
        "summarize",
        {"document": "hi"},
    )
    assert job.action_id is not None, "matched to the listed action"
    deadline = job.deliver_deadline.replace(tzinfo=UTC) - job.started_at.replace(tzinfo=UTC)
    assert deadline == timedelta(minutes=30), "the action's max duration"
    (invoke,) = await to_service(factory, session.id)
    assert invoke == {
        "command": "summarize",
        "arguments": {"document": "hi"},
        "job_id": str(job.id),
    }
    (update,) = await to_user(factory, session.id)
    assert (update["type"], update["data"]["status"]) == ("JOB_UPDATE", "CREATED")


async def test_follow_up_commands_go_to_the_open_job(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await connected(factory, world)
    await orch.handle_user_message(session.id, msg("SERVICE_AGENT"))
    await orch.handle_user_message(
        session.id, msg("SERVICE_AGENT", {"command": "clarify", "arguments": {}})
    )

    async with factory() as db:
        jobs = list(await db.scalars(select(Job).where(Job.session_id == session.id)))
    assert len(jobs) == 1
    assert [m["command"] for m in await to_service(factory, session.id)] == ["summarize", "clarify"]


async def test_two_jobs_run_one_after_another(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await connected(factory, world)
    await orch.handle_user_message(session.id, msg("SERVICE_AGENT"))
    await orch.handle_service_message(
        session.id, json.dumps({"type": "JOB_DONE", "data": {"message": "done", "details": {}}})
    )
    async with factory() as db:
        first = await db.scalar(select(Job).where(Job.session_id == session.id))
    await orch.handle_user_message(session.id, msg("ACCEPT", {"job_id": str(first.id)}))
    await orch.handle_user_message(session.id, msg("SERVICE_AGENT"))

    async with factory() as db:
        jobs = list(
            await db.scalars(select(Job).where(Job.session_id == session.id).order_by(Job.seq))
        )
    assert [(j.seq, j.status) for j in jobs] == [(1, JobStatus.ACCEPTED), (2, JobStatus.CREATED)]


# ── Payment (protocol v2, Phase 7) ────────────────────────────────────────────


def payment(amount: str = "0.5", **extra: Any) -> str:
    items = [{"kind": "SERVICE_FEE", "amount": amount, "token": "USDC"}]
    return json.dumps(
        {"type": "PAYMENT", "data": {"items": items, "description": "Summary", **extra}}
    )


async def last_service_error(factory: Factory, session_id: uuid.UUID) -> dict[str, Any]:
    errors = [m for m in await to_service(factory, session_id) if m.get("type") == "ERROR"]
    assert errors, "expected an ERROR to the service agent"
    return dict(errors[-1]["data"])


async def requested(orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]) -> Session:
    session = await connected(factory, world)
    await orch.handle_user_message(session.id, msg("SERVICE_AGENT"))
    return session


async def test_payment_issues_an_invoice_and_payment_required(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await requested(orch, factory, world)

    await orch.handle_service_message(session.id, payment())

    async with factory() as db:
        job = await db.scalar(select(Job).where(Job.session_id == session.id))
        invoice = await db.scalar(select(Invoice).where(Invoice.job_id == job.id))
    assert job.status == JobStatus.AWAITING_PAYMENT
    assert (invoice.chain.value, int(invoice.total_base), invoice.status) == (
        "ARC",
        500_000,
        InvoiceStatus.PENDING,
    )
    required = (await to_user(factory, session.id))[-1]
    assert required["type"] == "PAYMENT_REQUIRED"
    data = required["data"]
    assert (data["invoice_id"], data["total"], data["chain"]) == (str(invoice.id), "0.5", "ARC")
    assert data["deposit_target"]["address"].startswith("0x")
    assert data["payment_uri"].startswith("ethereum:")
    assert (await reload(factory, Session, session.id)).payment_chain == "ARC", "the only option"
    assert {"invoice.created", "notify:invoice_generated"} <= set(await outbox_types(factory))


async def test_a_fixed_price_must_match(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await requested(orch, factory, world)

    await orch.handle_service_message(session.id, payment("0.75"))

    assert (await last_service_error(factory, session.id))["error_type"] == "PRICE_MISMATCH"
    async with factory() as db:
        assert await db.scalar(select(Invoice.id)) is None
        job = await db.scalar(select(Job).where(Job.session_id == session.id))
    assert job.status == JobStatus.CREATED


async def test_a_chain_the_action_does_not_accept_is_refused(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await requested(orch, factory, world)
    async with factory() as db:
        row = await db.get(Session, session.id)
        row.payment_chain = "SOLANA"
        await db.commit()

    await orch.handle_service_message(session.id, payment())

    assert (await last_service_error(factory, session.id))["error_type"] == "CHAIN_NOT_ACCEPTED"


async def test_the_old_payment_shape_is_rejected(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await requested(orch, factory, world)
    old = {"amount": "0.5", "address": "0xMINE", "description": "Summary"}

    await orch.handle_service_message(session.id, json.dumps({"type": "PAYMENT", "data": old}))

    assert (await last_service_error(factory, session.id))["error_type"] == "validation_error"


async def test_a_new_payment_replaces_an_unpaid_invoice(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await requested(orch, factory, world)
    await orch.handle_service_message(session.id, payment())
    await orch.handle_service_message(session.id, payment())

    async with factory() as db:
        first, second = list(await db.scalars(select(Invoice).order_by(Invoice.created_at)))
    assert (first.status, first.replaced_by_id) == (InvoiceStatus.CANCELLED, second.id)
    assert second.status == InvoiceStatus.PENDING


async def test_a_deposit_pays_the_invoice_and_both_agents_hear_it(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await requested(orch, factory, world)
    await orch.handle_service_message(session.id, payment())
    target = (await to_user(factory, session.id))[-1]["data"]["deposit_target"]
    async with factory() as db:
        await platform_settings.set(db, SIM_CONFIRM_DELAY_SECONDS, 0, reason="tests")
        await sim_state.record_transfer(
            db,
            chain=Chain.ARC,
            from_address="0x" + "11" * 20,
            to_address=target["address"],
            to_ref="",
            token="USDC",
            amount=500_000,
            external=True,
        )
        await db.commit()

    indexer = SimulatedIndexer(Chain.ARC, factory)
    await indexer.sweep(DepositWriter(factory))  # settles and stores it FINAL
    assert await match_pending(factory=factory) == 1

    async with factory() as db:
        job = await db.scalar(select(Job).where(Job.session_id == session.id))
        invoice = await db.scalar(select(Invoice).where(Invoice.job_id == job.id))
    assert job.status == JobStatus.IN_PROGRESS and job.paid_at is not None
    assert invoice.status == InvoiceStatus.PAID
    confirmed = {"invoice_id": str(invoice.id), "job_id": str(job.id)}
    confirmation, card = (await to_user(factory, session.id))[-2:]
    assert confirmation == {"type": "PAYMENT_CONFIRMED", "data": confirmed}
    assert card["type"] == "INVOICE_UPDATE" and card["data"]["invoice"]["status"] == "PAID"
    assert (await to_service(factory, session.id))[-1] == {
        "type": "PAYMENT_CONFIRMED",
        "data": confirmed,
    }
    assert "invoice.paid" in await outbox_types(factory)


async def test_payment_successful_is_gone(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await requested(orch, factory, world)

    await orch.handle_user_message(session.id, msg("PAYMENT_SUCCESSFUL", {"invoice_id": "x"}))

    assert (await last_error(factory, session.id))["error_type"] == "validation_error"


async def _in_job(factory: Factory, session: Session) -> None:
    async with factory() as db:
        row = await db.get(Session, session.id)
        row.phase = SessionPhase.IN_JOB
        await db.commit()


# ── Delivery, acceptance, cancel, failure ─────────────────────────────────────


async def in_progress(factory: Factory, world: dict[str, Any]) -> tuple[Session, Job]:
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    job = await make_job(factory, session, JobStatus.IN_PROGRESS, paid_at=datetime.now(UTC))
    return session, job


async def test_a_principal_top_up_is_allowed_while_the_job_runs(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    """D-49: a PAYMENT with only PRINCIPAL is a new invoice on the running job; a
    service-fee PAYMENT is still refused once the job has started."""
    session, job = await in_progress(factory, world)
    async with factory() as db:
        row = await db.get(Agent, world["agent"].id)
        assert row is not None
        row.tier = AgentTier.LEVEL_2
        listed = await db.scalar(select(AgentAction).where(AgentAction.agent_id == row.id))
        assert listed is not None
        listed.funding = {"required": True, "max_principal": "100", "purpose": "purchase"}
        await db.commit()
    top_up = [{"kind": "PRINCIPAL", "amount": "20", "token": "USDC"}]

    await orch.handle_service_message(
        session.id, json.dumps({"type": "PAYMENT", "data": {"items": top_up}})
    )
    await orch.handle_service_message(session.id, payment())

    async with factory() as db:
        (invoice,) = list(await db.scalars(select(Invoice).where(Invoice.job_id == job.id)))
        await db.refresh(invoice, ["items"])
    assert [i.kind.value for i in invoice.items] == ["PRINCIPAL"]
    assert (await reload(factory, Job, job.id)).status == JobStatus.IN_PROGRESS
    required = [m for m in await to_user(factory, session.id) if m["type"] == "PAYMENT_REQUIRED"]
    assert required[-1]["data"]["principal"] == "20"
    assert (await last_service_error(factory, session.id))["error_type"] == "INVALID_PHASE"


async def test_principal_over_the_cap_is_refused(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await requested(orch, factory, world)
    async with factory() as db:
        row = await db.get(Agent, world["agent"].id)
        assert row is not None
        row.tier = AgentTier.LEVEL_2
        listed = await db.scalar(select(AgentAction).where(AgentAction.agent_id == row.id))
        assert listed is not None
        listed.funding = {"required": True, "max_principal": "100", "purpose": "purchase"}
        await db.commit()
    items = [
        {"kind": "SERVICE_FEE", "amount": "0.5", "token": "USDC"},
        {"kind": "PRINCIPAL", "amount": "150", "token": "USDC"},
    ]

    await orch.handle_service_message(
        session.id, json.dumps({"type": "PAYMENT", "data": {"items": items}})
    )

    error = await last_service_error(factory, session.id)
    assert error["error_type"] == "PRINCIPAL_CAP_EXCEEDED" and "max_principal" in error["message"]


async def test_job_done_starts_the_acceptance_window(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session, job = await in_progress(factory, world)

    await orch.handle_service_message(
        session.id,
        json.dumps({"type": "JOB_DONE", "data": {"message": "ok", "details": {"summary": "s"}}}),
    )

    job = await reload(factory, Job, job.id)
    assert job.status == JobStatus.DELIVERED
    window = job.accept_deadline.replace(tzinfo=UTC) - job.delivered_at.replace(tzinfo=UTC)
    assert window == timedelta(hours=24)
    assert job.service_response == {"message": "ok", "details": {"summary": "s"}}
    done = (await to_user(factory, session.id))[-1]
    assert done["type"] == "JOB_DONE" and done["data"]["job_id"] == str(job.id)
    assert "notify:job_delivered" in await outbox_types(factory)
    assert (await reload(factory, Session, session.id)).phase == SessionPhase.IN_JOB


async def test_accept_releases_the_session_and_writes_job_accepted(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session, job = await in_progress(factory, world)
    await orch.handle_service_message(
        session.id, json.dumps({"type": "JOB_DONE", "data": {"message": "ok"}})
    )

    await orch.handle_user_message(session.id, msg("ACCEPT", {"job_id": str(job.id)}))

    job = await reload(factory, Job, job.id)
    assert (job.status, job.accepted_automatically) == (JobStatus.ACCEPTED, False)
    assert (await reload(factory, Session, session.id)).phase == SessionPhase.CONNECTED
    assert "job.accepted" in await outbox_types(factory)
    assert (await to_service(factory, session.id))[-1] == {
        "type": "JOB_ACCEPTED",
        "data": {"job_id": str(job.id)},
    }


async def test_cancel_is_rejected_after_job_done(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session, job = await in_progress(factory, world)
    await orch.handle_service_message(
        session.id, json.dumps({"type": "JOB_DONE", "data": {"message": "ok"}})
    )

    await orch.handle_user_message(session.id, msg("CANCEL", {"job_id": str(job.id)}))

    assert (await last_error(factory, session.id))["error_type"] == "INVALID_PHASE"
    assert (await reload(factory, Job, job.id)).status == JobStatus.DELIVERED


async def test_cancel_before_work_starts_refunds_everything(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    job = await make_job(factory, session, JobStatus.AWAITING_PAYMENT)

    await orch.handle_user_message(session.id, msg("CANCEL", {"job_id": str(job.id)}))

    job = await reload(factory, Job, job.id)
    assert (job.status, job.cancel_outcome) == (JobStatus.CANCELLED, CancelOutcome.REFUND_ALL)
    assert (await reload(factory, Session, session.id)).phase == SessionPhase.CONNECTED
    assert "job.cancelled" in await outbox_types(factory)


async def test_cancel_in_progress_waits_for_the_agent(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session, job = await in_progress(factory, world)

    await orch.handle_user_message(session.id, msg("CANCEL", {"job_id": str(job.id)}))

    pending = await reload(factory, Job, job.id)
    assert pending.status == JobStatus.IN_PROGRESS and pending.cancel_requested_at is not None
    assert (await to_service(factory, session.id))[-1] == {
        "type": "CANCEL",
        "data": {"job_id": str(job.id)},
    }

    await orch.handle_service_message(
        session.id, json.dumps({"type": "CANCEL_ACK", "data": {"job_id": str(job.id)}})
    )

    done = await reload(factory, Job, job.id)
    assert (done.status, done.cancel_outcome) == (
        JobStatus.CANCELLED,
        CancelOutcome.REFUND_SERVICE_FEE,
    )


async def test_failed_refunds_the_service_fee(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session, job = await in_progress(factory, world)

    await orch.handle_service_message(
        session.id, json.dumps({"type": "FAILED", "data": {"reason": "API down"}})
    )

    job = await reload(factory, Job, job.id)
    assert (job.status, job.failure_reason) == (JobStatus.FAILED, "API down")
    assert "job.failed" in await outbox_types(factory)
    assert (await reload(factory, Session, session.id)).phase == SessionPhase.CONNECTED


async def test_job_done_for_a_job_awaiting_payment_is_refused(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    job = await make_job(factory, session, JobStatus.AWAITING_PAYMENT)

    await orch.handle_service_message(
        session.id, json.dumps({"type": "JOB_DONE", "data": {"message": "early"}})
    )

    assert (await reload(factory, Job, job.id)).status == JobStatus.AWAITING_PAYMENT
    error = (await to_service(factory, session.id))[-1]
    assert error["type"] == "ERROR" and error["data"]["error_type"] == "INVALID_PHASE"


# ── Disputes over the protocol ────────────────────────────────────────────────


async def test_dispute_opens_a_record_and_tells_everyone(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session, job = await in_progress(factory, world)
    await orch.handle_service_message(
        session.id, json.dumps({"type": "JOB_DONE", "data": {"message": "ok"}})
    )

    await orch.handle_user_message(
        session.id, msg("DISPUTE", {**COMMANDS["DISPUTE"], "job_id": str(job.id)})
    )

    assert (await reload(factory, Job, job.id)).status == JobStatus.DISPUTED
    assert (await reload(factory, Session, session.id)).phase == SessionPhase.CONNECTED
    async with factory() as db:
        dispute = await db.scalar(select(Dispute).where(Dispute.job_id == job.id))
    assert dispute.status == DisputeStatus.OPEN
    notice = (await to_service(factory, session.id))[-1]
    assert notice["type"] == "DISPUTE_OPENED" and notice["data"]["dispute_id"] == str(dispute.id)
    types = await outbox_types(factory)
    assert "notify:dispute_opened" in types and "admin:admin_dispute_opened" in types

    reply = json.dumps(
        {"type": "DISPUTE_RESPONSE", "data": {"dispute_id": str(dispute.id), "text": "Delivered"}}
    )
    await orch.handle_service_message(session.id, reply)
    await orch.handle_service_message(session.id, reply)

    assert (await reload(factory, Dispute, dispute.id)).agent_response == "Delivered"
    again = (await to_service(factory, session.id))[-1]
    assert again["type"] == "ERROR" and "already responded" in again["data"]["message"]


# ── CLOSE ─────────────────────────────────────────────────────────────────────


async def test_close_never_pays_out(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await connected(factory, world)
    await make_job(factory, session, JobStatus.ACCEPTED)

    await orch.handle_user_message(session.id, msg("CLOSE"))

    row = await reload(factory, Session, session.id)
    assert (row.phase, row.close_reason) == (SessionPhase.CLOSED, "USER")
    assert "job.accepted" not in await outbox_types(factory)
    assert (await to_user(factory, session.id))[-1]["type"] == "SESSION_CLOSED"
    assert (await to_service(factory, session.id))[-1]["type"] == "SESSION_CLOSED"


async def test_messages_for_an_unknown_session_are_ignored(
    orch: OrchestratorAgent, factory: Factory
) -> None:
    await orch.handle_user_message(uuid.uuid4(), msg("SEARCH_AGENT"))
    await orch.handle_service_message(uuid.uuid4(), json.dumps({"type": "PROGRESS", "data": {}}))
    async with factory() as db:
        assert (await db.scalar(select(SessionMessage))) is None


async def test_progress_starts_a_free_job_and_is_relayed(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    job = await make_job(factory, session, JobStatus.CREATED)

    await orch.handle_service_message(
        session.id, json.dumps({"type": "PROGRESS", "data": {"progress": 40, "message": "reading"}})
    )

    assert (await reload(factory, Job, job.id)).status == JobStatus.IN_PROGRESS
    relayed = (await sent(factory, session.id, MessageDirection.ORC_TO_UA))[-1]
    assert relayed == {"type": "SERVICE_AGENT", "data": {"progress": 40, "message": "reading"}}
