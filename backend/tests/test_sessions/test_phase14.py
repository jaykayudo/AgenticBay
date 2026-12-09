"""Phase 14: the session feed, forms (INPUT_REQUIRED), cancel reasons, the session list,
starting with an agent and review drafts."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.orchestrator.agent import OrchestratorAgent
from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.api.routes import dev_sessions
from app.api.routes import sessions as session_routes
from app.main import app
from app.models.invoices import Invoice
from app.models.jobs import Job, JobStatus
from app.models.sessions import (
    InputAnsweredBy,
    InputRequestStatus,
    MessageDirection,
    MessageKind,
    Session,
    SessionInputRequest,
    SessionPhase,
)
from app.models.users import User
from app.sessions import feed_models as fm
from app.sessions import messages
from app.sessions import review_draft as module
from app.sessions.feed import session_feed
from app.sessions.feed_live import FeedFollower
from app.sessions.inputs import InvalidInputSchemaError, check_schema
from tests.test_sessions.conftest import make_job, make_session, reload, to_service, to_user

Factory = async_sessionmaker[AsyncSession]
MARKER = "SA-ONLY-MARKER-7731"

FORM = {
    "type": "object",
    "required": ["words", "language"],
    "properties": {
        "words": {"type": "integer", "title": "Length", "minimum": 50, "maximum": 2000},
        "language": {"type": "string", "title": "Language"},
        "password": {"type": "string", "title": "Password", "format": "password"},
    },
}


def msg(type_: str, data: dict[str, Any]) -> str:
    return json.dumps({"type": type_, "data": data})


async def log(
    factory: Factory,
    session_id: uuid.UUID,
    direction: MessageDirection,
    type_: str,
    data: dict[str, Any],
) -> None:
    async with factory() as db:
        await messages.append(
            db,
            session_id,
            direction=direction,
            kind=MessageKind.CHAT
            if direction in (MessageDirection.USER_TO_UA, MessageDirection.UA_TO_USER)
            else MessageKind.PROTOCOL,
            type=type_,
            payload={"type": type_, "data": data},
            delivered=True,
        )
        await db.commit()


async def feed(factory: Factory, session_id: uuid.UUID, **kw: Any) -> list[fm.FeedModel]:
    async with factory() as db:
        session = await db.get(Session, session_id)
        assert session is not None
        items, _ = await session_feed(db, session, **kw)
        return items  # type: ignore[return-value]


def kinds(events: list[Any]) -> list[str]:
    return [e.kind for e in events]


async def paid_flow(orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]) -> Session:
    """User message, search, connect-like setup, a job with a payment and progress."""
    session = await make_session(
        factory, world["buyer"], SessionPhase.CONNECTED, agent_id=world["agent"].id
    )
    await log(
        factory,
        session.id,
        MessageDirection.USER_TO_UA,
        "USER_MESSAGE",
        {"message": "Summarise my report"},
    )
    await log(
        factory,
        session.id,
        MessageDirection.UA_TO_USER,
        "AGENT_MESSAGE",
        {"message": "On it", "message_type": "info"},
    )
    await orch.handle_user_message(
        session.id,
        msg("SERVICE_AGENT", {"command": "summarize", "arguments": {"document": "q3.pdf"}}),
    )
    items = [{"kind": "SERVICE_FEE", "amount": "0.5", "token": "USDC"}]
    await orch.handle_service_message(
        session.id, msg("PAYMENT", {"items": items, "description": MARKER})
    )
    await orch.handle_service_message(
        session.id, msg("PROGRESS", {"progress": 40, "message": "Reading"})
    )
    return session


# ── The feed (FE-05) ─────────────────────────────────────────────────────────


async def test_feed_projects_each_side_and_collapses_invoices(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await paid_flow(orch, factory, world)
    # a second invoice message for the same invoice
    async with factory() as db:
        invoice = await db.scalar(select(Invoice).where(Invoice.session_id == session.id))
    assert invoice is not None
    await log(
        factory,
        session.id,
        MessageDirection.ORC_TO_UA,
        "INVOICE_UPDATE",
        {"invoice": {"invoiceId": str(invoice.id)}},
    )

    events = await feed(factory, session.id)

    assert kinds(events) == [
        "user_message",
        "agent_message",
        "step_sent",
        "job_update",
        "invoice",
        "agent_output",
    ]
    assert events[3].data.text == "Job #1 · summarize started"
    step = events[2]
    assert step.side == "user" and step.data.label == "Running summarize"
    assert step.data.arguments[0].value == "q3.pdf"
    inv = events[4]
    assert (
        inv.data.id == str(invoice.id) and inv.data.total == "0.5" and inv.data.status == "PENDING"
    )
    assert inv.job_label == "Job #1 · summarize"
    assert events[5].data.progress == pytest.approx(0.4)
    # live (no collapsing) shows both invoice messages
    assert kinds(await feed(factory, session.id, collapse_invoices=False)).count("invoice") == 2


async def test_service_agent_traffic_never_reaches_the_feed(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    """The marker is only in ORC_TO_SA / SA_TO_ORC traffic: the PAYMENT's description
    and a malformed message the orchestrator answers to the agent alone. (Data an agent
    sends as a plain reply is relayed to the user agent by design, as agent_output.)"""
    session = await paid_flow(orch, factory, world)
    await orch.handle_service_message(session.id, msg("PROGRESS", {"progress": MARKER}))
    async with factory() as db:
        transcript = [m for m in await messages.transcript(db, session.id)]
    hidden = [
        m
        for m in transcript
        if m.direction in (MessageDirection.ORC_TO_SA, MessageDirection.SA_TO_ORC)
    ]
    assert MARKER in json.dumps([m.payload for m in hidden])

    events = await feed(factory, session.id, collapse_invoices=False)
    for event in events:
        assert MARKER not in json.dumps(event.model_dump(mode="json")), event.kind


async def test_feed_fills_answers_and_job_states_on_read(
    factory: Factory, world: dict[str, Any]
) -> None:
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    job = await make_job(factory, session, JobStatus.ACCEPTED, accept_deadline=datetime.now(UTC))
    await log(
        factory,
        session.id,
        MessageDirection.UA_TO_USER,
        "USER_PROMPT_MODAL",
        {"question": "Which?", "input_type": "choice", "options": ["A", "B"]},
    )
    await log(
        factory,
        session.id,
        MessageDirection.USER_TO_UA,
        "MODAL_RESPONSE",
        {"type": "USER_PROMPT", "value": "B"},
    )
    await log(
        factory,
        session.id,
        MessageDirection.ORC_TO_UA,
        "JOB_DONE",
        {"job_id": str(job.id), "message": "Done", "details": {"summary": "x"}},
    )
    await log(
        factory,
        session.id,
        MessageDirection.ORC_TO_UA,
        "JOB_UPDATE",
        {"jobId": str(job.id), "status": "ACCEPTED"},
    )

    events = await feed(factory, session.id)

    assert kinds(events) == ["user_prompt", "job_done", "job_update"]
    assert events[0].data.answer == "B" and events[0].data.choices == ["A", "B"]
    assert events[1].data.state == "accepted"
    assert events[2].data.tone == "success" and "accepted" in events[2].data.text


async def test_feed_route_and_job_filter(
    client: tuple[httpx.AsyncClient, Any],
    orch: OrchestratorAgent,
    factory: Factory,
    world: dict[str, Any],
) -> None:
    http, caller = client
    caller.user = world["buyer"]
    session = await paid_flow(orch, factory, world)

    all_ = (await http.get(f"/api/sessions/{session.id}/feed")).json()
    assert [e["kind"] for e in all_["items"]][:2] == ["user_message", "agent_message"]
    assert all_["lastSeq"] >= all_["items"][-1]["seq"]
    first_seq = all_["items"][0]["seq"]
    after = (
        await http.get(f"/api/sessions/{session.id}/feed", params={"afterSeq": first_seq})
    ).json()
    assert after["items"][0]["seq"] > first_seq
    async with factory() as db:
        job = await db.scalar(select(Job).where(Job.session_id == session.id))
    only_job = (
        await http.get(f"/api/sessions/{session.id}/feed", params={"jobId": str(job.id)})
    ).json()
    assert {e["kind"] for e in only_job["items"]} <= {
        "step_sent",
        "job_update",
        "invoice",
        "agent_output",
    }
    assert all(e["jobId"] == str(job.id) for e in only_job["items"])
    caller.user = world["owner"]
    assert (await http.get(f"/api/sessions/{session.id}/feed")).status_code == 404


async def test_the_follower_pushes_only_new_events(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session = await paid_flow(orch, factory, world)
    sent: list[dict[str, Any]] = []

    async def send(frame: dict[str, Any]) -> None:
        sent.append(frame)

    async with factory() as db:
        last = (await db.get(Session, session.id)).last_message_seq  # type: ignore[union-attr]
    follower = FeedFollower(session.id, send, after_seq=last, session_factory=factory)
    await follower.changed()
    assert sent == []
    await log(
        factory, session.id, MessageDirection.UA_TO_USER, "AGENT_MESSAGE", {"message": "Paying now"}
    )
    await follower.changed()
    assert [f["data"]["kind"] for f in sent] == ["agent_message"]
    assert sent[0]["type"] == "FEED_EVENT" and sent[0]["data"]["data"]["text"] == "Paying now"


# ── Forms (FE-06) ────────────────────────────────────────────────────────────


async def in_job(factory: Factory, world: dict[str, Any]) -> tuple[Session, Job]:
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    job = await make_job(factory, session, JobStatus.IN_PROGRESS, paid_at=datetime.now(UTC))
    return session, job


def test_schemas_outside_the_subset_are_refused() -> None:
    assert check_schema(FORM, "ok")["additionalProperties"] is False
    for bad in (
        {"type": "object", "properties": {}},
        {"type": "object", "properties": {"x": {"type": "object"}}},
        {"type": "object", "properties": {"x": {"type": "string", "format": "credit-card"}}},
        {"type": "object", "properties": {"x": {"type": "string", "$ref": "#/a"}}},
        {"type": "object", "properties": {f"p{i}": {"type": "string"} for i in range(51)}},
        {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["y"]},
    ):
        with pytest.raises(InvalidInputSchemaError):
            check_schema(bad, "ok")
    with pytest.raises(InvalidInputSchemaError):
        check_schema(FORM, "x" * 2001)


async def test_a_form_is_relayed_prefilled_answered_and_redacted(
    client: tuple[httpx.AsyncClient, Any],
    orch: OrchestratorAgent,
    factory: Factory,
    world: dict[str, Any],
) -> None:
    http, caller = client
    caller.user = world["buyer"]
    session, job = await in_job(factory, world)

    await orch.handle_service_message(
        session.id,
        msg("INPUT_REQUIRED", {"request_id": "r1", "message": "Details?", "fields": FORM}),
    )
    relayed = (await to_user(factory, session.id))[-1]
    assert relayed["type"] == "INPUT_REQUIRED" and relayed["data"]["request_id"] == "r1"

    # The user agent fills the language and tries the secret: the secret is dropped
    await orch.handle_user_message(
        session.id,
        msg(
            "PROVIDE_INPUT",
            {
                "request_id": "r1",
                "values": {"language": "French", "password": "guess"},
                "final": True,
            },
        ),
    )
    request = await _request(factory, session.id, "r1")
    assert request.status == InputRequestStatus.OPEN and request.prefill == {"language": "French"}
    # The user agent is told what's left for the user (it tells them in one line)
    prefilled = [m for m in await to_user(factory, session.id) if m["type"] == "INPUT_PREFILLED"]
    assert prefilled[-1]["data"] == {
        "request_id": "r1",
        "secret_fields": ["password"],
        "missing": ["words"],
        "errors": {},
    }

    form = [e for e in await feed(factory, session.id) if e.kind == "input_required"]
    assert len(form) == 1 and form[0].data.prefilled == {"language": "French"}
    assert form[0].data.filled_by_agent == ["language"]

    bad = await http.post(f"/api/sessions/{session.id}/inputs/r1", json={"values": {"words": 5}})
    assert bad.status_code == 422 and "words" in bad.json()["detail"]["fields"]

    ok = await http.post(
        f"/api/sessions/{session.id}/inputs/r1",
        json={"values": {"words": 120, "password": "hunter2"}},
    )
    assert ok.status_code == 200 and ok.json()["answeredBy"] == "USER"
    provided = [
        m for m in await to_service(factory, session.id) if m.get("type") == "INPUT_PROVIDED"
    ]
    assert provided[0]["data"]["values"] == {
        "words": 120,
        "language": "French",
        "password": "hunter2",
    }

    request = await _request(factory, session.id, "r1")
    assert request.values_redacted == {"words": 120, "language": "French", "password": "••••"}
    events = await feed(factory, session.id)
    answered = [e for e in events if e.kind == "inputs_provided"][0]
    assert {v.label: v.value for v in answered.data.values}["Password"] == "••••"
    assert "hunter2" not in json.dumps([e.model_dump(mode="json") for e in events])
    assert [e for e in events if e.kind == "input_required"][0].data.status == "ANSWERED"
    assert (
        await http.post(f"/api/sessions/{session.id}/inputs/r1", json={"values": {}})
    ).status_code == 409


async def test_the_agent_answers_alone_when_complete_and_no_secret(
    orch: OrchestratorAgent, factory: Factory, world: dict[str, Any]
) -> None:
    session, _job = await in_job(factory, world)
    simple = {
        "type": "object",
        "required": ["language"],
        "properties": {"language": {"type": "string"}},
    }
    await orch.handle_service_message(
        session.id,
        msg("INPUT_REQUIRED", {"request_id": "r2", "message": "Lang?", "fields": simple}),
    )
    await orch.handle_user_message(
        session.id,
        msg("PROVIDE_INPUT", {"request_id": "r2", "values": {"language": "German"}, "final": True}),
    )

    request = await _request(factory, session.id, "r2")
    assert (
        request.status == InputRequestStatus.ANSWERED
        and request.answered_by == InputAnsweredBy.AGENT
    )
    assert any(m.get("type") == "INPUT_PROVIDED" for m in await to_service(factory, session.id))


async def test_bad_forms_and_ended_jobs(
    client: tuple[httpx.AsyncClient, Any],
    orch: OrchestratorAgent,
    factory: Factory,
    world: dict[str, Any],
) -> None:
    http, caller = client
    caller.user = world["buyer"]
    session, job = await in_job(factory, world)
    await orch.handle_service_message(
        session.id,
        msg(
            "INPUT_REQUIRED",
            {"message": "x", "fields": {"type": "object", "properties": {"x": {"type": "object"}}}},
        ),
    )
    errors = [m for m in await to_service(factory, session.id) if m.get("type") == "ERROR"]
    assert errors[-1]["data"]["error_type"] == "INVALID_INPUT_SCHEMA"

    await orch.handle_service_message(
        session.id, msg("INPUT_REQUIRED", {"request_id": "r3", "message": "x", "fields": FORM})
    )
    cancel = await http.post(f"/api/jobs/{job.id}/cancel", json={"reason": "Changed my mind"})
    assert cancel.status_code == 200 and cancel.json()["cancelNote"] == "Changed my mind"
    to_agent = await to_service(factory, session.id)
    notice = [m for m in to_agent if m.get("type") == "CANCEL"][-1]
    assert notice["data"]["reason"] == "Changed my mind"

    # The agent acknowledges: the job is cancelled and the form with it
    await orch.handle_service_message(session.id, msg("CANCEL_ACK", {"job_id": str(job.id)}))
    request = await _request(factory, session.id, "r3")
    assert request.status == InputRequestStatus.CANCELLED
    assert any(m.get("type") == "INPUT_CANCELLED" for m in await to_service(factory, session.id))
    form = [e for e in await feed(factory, session.id) if e.kind == "input_required"][0]
    assert form.data.status == "CANCELLED"


async def _request(factory: Factory, session_id: uuid.UUID, request_id: str) -> SessionInputRequest:
    async with factory() as db:
        row = await db.scalar(
            select(SessionInputRequest).where(
                SessionInputRequest.session_id == session_id,
                SessionInputRequest.request_id == request_id,
            )
        )
        assert row is not None
        return row


# ── Session list, start with an agent, review drafts ─────────────────────────


async def test_the_session_list_has_titles_agents_and_totals(
    client: tuple[httpx.AsyncClient, Any],
    orch: OrchestratorAgent,
    factory: Factory,
    world: dict[str, Any],
) -> None:
    http, caller = client
    caller.user = world["buyer"]
    session = await paid_flow(orch, factory, world)
    async with factory() as db:
        invoice = await db.scalar(select(Invoice).where(Invoice.session_id == session.id))
        invoice.paid_at = datetime.now(UTC)  # type: ignore[union-attr]
        await db.commit()
    await make_session(factory, world["buyer"], initial_prompt="x" * 100)

    body = (await http.get("/api/sessions", params={"pageSize": 10})).json()
    assert body["meta"]["total"] == 2
    titles = {item["title"] for item in body["items"]}
    assert "Summarise my report" in titles and ("x" * 79 + "…") in titles
    ours = next(i for i in body["items"] if i["id"] == str(session.id))
    assert ours["agent"]["name"] == world["agent"].name
    assert ours["totalPaid"] == [{"token": "USDC", "chain": "ARC", "amount": "0.5"}]
    assert (await http.get("/api/sessions", params={"phase": "CLOSED"})).json()["items"] == []


async def test_starting_with_an_agent_connects_first(
    client: tuple[httpx.AsyncClient, Any],
    orch: OrchestratorAgent,
    factory: Factory,
    world: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http, caller = client
    caller.user = world["buyer"]
    monkeypatch.setattr(session_routes, "orchestrator", orch)

    response = await http.post(
        "/api/sessions",
        json={"agentId": str(world["agent"].id)},
        headers={"Authorization": "Bearer x"},
    )

    assert response.status_code == 201 and response.json()["phase"] == "CONNECTED"
    session_id = uuid.UUID(response.json()["session_id"])
    assert kinds(await feed(factory, session_id)) == ["agent_connected"]

    missing = await http.post(
        "/api/sessions", json={"agentId": str(uuid.uuid4())}, headers={"Authorization": "Bearer x"}
    )
    assert missing.json()["phase"] == "STARTED"
    events = await feed(factory, uuid.UUID(missing.json()["session_id"]))
    assert kinds(events) == ["error"]


async def test_review_drafts_need_an_accepted_job_and_wait_a_minute(
    client: tuple[httpx.AsyncClient, Any],
    factory: Factory,
    world: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeLLM:
        async def complete_structured(self, **kw: Any) -> Any:
            return kw["schema"](rating=4, comment="Clear and fast.")

        async def aclose(self) -> None:
            pass

    monkeypatch.setattr(module, "get_llm_provider", lambda **kw: FakeLLM())
    http, caller = client
    caller.user = world["buyer"]
    session = await make_session(
        factory, world["buyer"], SessionPhase.CONNECTED, agent_id=world["agent"].id
    )
    open_job = await make_job(factory, session, JobStatus.IN_PROGRESS)
    done = await make_job(
        factory,
        session,
        JobStatus.ACCEPTED,
        seq=2,
        service_response={"message": "Here", "details": {}},
    )

    assert (await http.post(f"/api/jobs/{open_job.id}/review/draft")).status_code == 409
    first = await http.post(f"/api/jobs/{done.id}/review/draft")
    assert first.json() == {"rating": 4, "comment": "Clear and fast."}
    assert (await http.post(f"/api/jobs/{done.id}/review/draft")).status_code == 429
    caller.user = world["owner"]
    assert (await http.post(f"/api/jobs/{done.id}/review/draft")).status_code == 404


# ── Fixtures ─────────────────────────────────────────────────────────────────


class Caller:
    user: User | None = None


@pytest.fixture
async def client(factory: Factory) -> AsyncIterator[tuple[httpx.AsyncClient, Caller]]:
    caller = Caller()

    async def test_session() -> AsyncIterator[AsyncSession]:
        async with factory() as db:
            yield db
            await db.commit()

    def current_user() -> User:
        assert caller.user is not None
        return caller.user

    app.dependency_overrides[get_session] = test_session
    app.dependency_overrides[get_caller_user] = current_user
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http, caller
    app.dependency_overrides.clear()


_ = (Decimal, reload)


async def test_dev_routes_drive_a_session_like_its_agent(
    client: tuple[httpx.AsyncClient, Any],
    orch: OrchestratorAgent,
    factory: Factory,
    world: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http, caller = client
    caller.user = world["buyer"]
    monkeypatch.setattr(dev_sessions, "orchestrator", orch)
    started = await http.post(
        "/api/dev/sessions",
        json={
            "agentId": str(world["agent"].id),
            "command": "summarize",
            "arguments": {"document": "x"},
            "initialPrompt": "Hi",
        },
    )
    assert started.status_code == 201, started.text
    session_id = uuid.UUID(started.json()["sessionId"])
    items = [{"kind": "SERVICE_FEE", "amount": "0.5", "token": "USDC"}]
    paid = await http.post(
        f"/api/dev/sessions/{session_id}/agent",
        json={"message": {"type": "PAYMENT", "data": {"items": items}}},
    )
    assert paid.status_code == 204
    assert kinds(await feed(factory, session_id))[:4] == [
        "user_message",
        "agent_connected",
        "step_sent",
        "job_update",
    ]
    assert "invoice" in kinds(await feed(factory, session_id))
    caller.user = world["owner"]
    assert (
        await http.post(f"/api/dev/sessions/{session_id}/agent", json={"message": {}})
    ).status_code == 404
