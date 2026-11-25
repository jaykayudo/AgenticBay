"""HTTP routes for sessions, jobs, disputes, reviews, agent reconnects and admin (Phase 5)."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.signing import signed_headers
from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.api.routes.agents import get_active_user
from app.auth.ws_tokens import verify_user_ws_token
from app.main import app
from app.models.admin import AdminRole
from app.models.agents import Agent, AgentStatus
from app.models.disputes import Dispute, DisputeStatus
from app.models.jobs import Job, JobStatus
from app.models.sessions import Session, SessionOrigin, SessionPhase
from app.models.users import User
from tests.admin_helpers import admin_client, signed_in_admin
from tests.fakes import FakeRedis
from tests.test_sessions.conftest import AGENT_KEY, make_job, make_session, reload

Factory = async_sessionmaker[AsyncSession]
NOW = datetime.now(UTC)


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
    app.dependency_overrides[get_active_user] = current_user
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http, caller
    app.dependency_overrides.clear()


# ── Sessions ──────────────────────────────────────────────────────────────────


async def test_web_callers_get_the_chat_socket_and_api_key_callers_the_protocol_socket(
    client: tuple[httpx.AsyncClient, Caller], factory: Factory, world: dict[str, Any]
) -> None:
    http, caller = client
    caller.user = world["buyer"]

    web = await http.post("/api/sessions", headers={"Authorization": "Bearer x"})
    external = await http.post(
        "/api/sessions", headers={"x-api-key": "ab_live_x"}, json={"initialPrompt": "hi"}
    )

    assert web.status_code == external.status_code == 201
    assert web.json()["created_via"] == "WEB" and "/ws/user-agent/" in web.json()["ws_url"]
    body = external.json()
    assert (
        body["created_via"] == "EXTERNAL_API" and f"/ws/user/{body['session_id']}" in body["ws_url"]
    )
    verify_user_ws_token(body["token"], body["session_id"])
    row = await reload(factory, Session, uuid.UUID(body["session_id"]))
    assert (row.phase, row.created_via, row.initial_prompt) == (
        SessionPhase.STARTED,
        SessionOrigin.EXTERNAL_API,
        "hi",
    )


async def test_sessions_are_private(
    client: tuple[httpx.AsyncClient, Caller], factory: Factory, world: dict[str, Any]
) -> None:
    http, caller = client
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    await make_job(factory, session, JobStatus.IN_PROGRESS)

    caller.user = world["owner"]
    assert (await http.get(f"/api/sessions/{session.id}")).status_code == 404
    caller.user = world["buyer"]
    detail = (await http.get(f"/api/sessions/{session.id}")).json()
    assert detail["phase"] == "IN_JOB" and detail["jobs"][0]["status"] == "IN_PROGRESS"


async def test_close_is_refused_while_a_job_is_open(
    client: tuple[httpx.AsyncClient, Caller], factory: Factory, world: dict[str, Any]
) -> None:
    http, caller = client
    caller.user = world["buyer"]
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    await make_job(factory, session, JobStatus.IN_PROGRESS)

    response = await http.post(f"/api/sessions/{session.id}/close")

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "INVALID_PHASE"


# ── Jobs and disputes ─────────────────────────────────────────────────────────


async def delivered_job(factory: Factory, world: dict[str, Any]) -> Job:
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    return await make_job(
        factory,
        session,
        JobStatus.DELIVERED,
        delivered_at=NOW,
        accept_deadline=NOW + timedelta(hours=10),
    )


async def test_accept_cancel_and_dispute_endpoints(
    client: tuple[httpx.AsyncClient, Caller], factory: Factory, world: dict[str, Any]
) -> None:
    http, caller = client
    caller.user = world["buyer"]
    job = await delivered_job(factory, world)

    cancel = await http.post(f"/api/jobs/{job.id}/cancel")
    assert cancel.status_code == 409 and cancel.json()["detail"]["code"] == "INVALID_PHASE"

    dispute = await http.post(
        f"/api/jobs/{job.id}/disputes",
        json={"reason": "POOR_QUALITY", "description": "Too short"},
    )
    assert dispute.status_code == 201
    assert (await reload(factory, Job, job.id)).status == JobStatus.DISPUTED

    withdrawn = await http.post(f"/api/disputes/{dispute.json()['id']}/withdraw")
    assert withdrawn.json()["status"] == "WITHDRAWN"
    assert (await reload(factory, Job, job.id)).status == JobStatus.ACCEPTED

    other = await delivered_job(factory, world)
    accepted = await http.post(f"/api/jobs/{other.id}/accept")
    assert accepted.json()["status"] == "ACCEPTED"


async def test_other_users_cannot_act_on_a_job(
    client: tuple[httpx.AsyncClient, Caller], factory: Factory, world: dict[str, Any]
) -> None:
    http, caller = client
    job = await delivered_job(factory, world)
    caller.user = world["owner"]

    for path in ("accept", "cancel"):
        assert (await http.post(f"/api/jobs/{job.id}/{path}")).status_code == 404
    response = await http.post(
        f"/api/jobs/{job.id}/disputes", json={"reason": "OTHER", "description": "x"}
    )
    assert response.status_code == 404


async def test_the_owner_answers_a_dispute_once(
    client: tuple[httpx.AsyncClient, Caller], factory: Factory, world: dict[str, Any]
) -> None:
    http, caller = client
    job = await delivered_job(factory, world)
    caller.user = world["buyer"]
    dispute_id = (
        await http.post(
            f"/api/jobs/{job.id}/disputes", json={"reason": "OTHER", "description": "x"}
        )
    ).json()["id"]

    caller.user = world["owner"]
    path = f"/api/agents/{world['agent'].id}/disputes/{dispute_id}/response"
    assert (await http.post(path, json={"text": "Delivered as asked"})).status_code == 200
    assert (await http.post(path, json={"text": "again"})).status_code == 409
    seen = (await http.get(f"/api/disputes/{dispute_id}")).json()
    assert seen["agentResponse"] == "Delivered as asked"


# ── Reviews ───────────────────────────────────────────────────────────────────


async def test_review_endpoint(
    client: tuple[httpx.AsyncClient, Caller], factory: Factory, world: dict[str, Any]
) -> None:
    http, caller = client
    job = await delivered_job(factory, world)
    caller.user = world["buyer"]

    early = await http.post(f"/api/jobs/{job.id}/review", json={"rating": 5})
    assert early.status_code == 409
    await http.post(f"/api/jobs/{job.id}/accept")
    review = await http.post(f"/api/jobs/{job.id}/review", json={"rating": 4, "comment": "ok"})
    assert review.status_code == 200 and review.json()["authorKind"] == "USER"
    assert (await http.get(f"/api/jobs/{job.id}/review")).json()["rating"] == 4

    caller.user = world["owner"]
    assert (await http.post(f"/api/jobs/{job.id}/review", json={"rating": 1})).status_code == 404


# ── Agents: reconnect and key rotation ────────────────────────────────────────


async def test_signed_reconnect_returns_a_fresh_token(
    client: tuple[httpx.AsyncClient, Caller],
    factory: Factory,
    world: dict[str, Any],
    fake_redis: FakeRedis,
) -> None:
    http, _ = client
    session = await make_session(
        factory, world["buyer"], SessionPhase.CONNECTED, agent_id=world["agent"].id
    )
    body = json.dumps({"agent_id": str(world["agent"].id)}).encode()
    path = f"/api/agent-sessions/{session.id}/token"

    ok = await http.post(path, content=body, headers=signed_headers(AGENT_KEY, body))
    assert ok.status_code == 200 and ok.json()["ws_url"].endswith(ok.json()["token"])

    bad = await http.post(path, content=body, headers=signed_headers("wrong", body))
    assert bad.status_code == 401

    fake_redis.values[f"session_service_left:{session.id}"] = str(time.time() - 3600)
    late = await http.post(path, content=body, headers=signed_headers(AGENT_KEY, body))
    assert late.status_code == 409


async def test_owner_rotates_the_orchestrator_key(
    client: tuple[httpx.AsyncClient, Caller], factory: Factory, world: dict[str, Any]
) -> None:
    http, caller = client
    caller.user = world["owner"]

    response = await http.post(f"/api/agents/{world['agent'].id}/orchestrator-key/rotate")

    assert response.status_code == 200
    new_key = response.json()["orchestratorApiKey"]
    assert new_key and new_key != AGENT_KEY
    assert (await reload(factory, Agent, world["agent"].id)).orchestrator_api_key == new_key

    caller.user = world["buyer"]
    assert (
        await http.post(f"/api/agents/{world['agent'].id}/orchestrator-key/rotate")
    ).status_code in (403, 404)


# ── Admin ─────────────────────────────────────────────────────────────────────


async def test_admin_session_views_and_force_close(factory: Factory, world: dict[str, Any]) -> None:
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    job = await make_job(factory, session, JobStatus.IN_PROGRESS)
    async with factory() as db:
        _, ops = await signed_in_admin(db, "ops@x.com", AdminRole.OPS)
        _, finance = await signed_in_admin(db, "fin@x.com", AdminRole.FINANCE)
        await db.commit()
        async with admin_client(db) as http:
            listed = await http.get("/api/admin/sessions", headers=finance)
            assert [s["id"] for s in listed.json()] == [str(session.id)]
            detail = await http.get(f"/api/admin/sessions/{session.id}", headers=finance)
            assert detail.json()["jobs"][0]["jobId"] == str(job.id)
            assert "transcript" in detail.json()

            denied = await http.post(
                f"/api/admin/sessions/{session.id}/close", headers=finance, json={"reason": "x"}
            )
            assert denied.status_code == 403
            closed = await http.post(
                f"/api/admin/sessions/{session.id}/close", headers=ops, json={"reason": "abuse"}
            )
            assert closed.status_code == 200 and closed.json()["phase"] == "CLOSED"
        app.dependency_overrides.clear()

    ended = await reload(factory, Job, job.id)
    assert (ended.status, ended.cancel_reason) == (JobStatus.CANCELLED, "ADMIN")


async def test_admin_agent_suspend_and_reactivate(factory: Factory, world: dict[str, Any]) -> None:
    async with factory() as db:
        _, ops = await signed_in_admin(db, "ops2@x.com", AdminRole.OPS)
        await db.commit()
        async with admin_client(db) as http:
            path = f"/api/admin/agents/{world['agent'].id}"
            suspended = await http.post(f"{path}/suspend", headers=ops, json={"reason": "spam"})
            assert suspended.json()["status"] == "SUSPENDED"
            again = await http.post(f"{path}/suspend", headers=ops, json={"reason": "spam"})
            assert again.status_code == 409
            back = await http.post(f"{path}/reactivate", headers=ops, json={"reason": "fixed"})
            assert back.json()["status"] == "ACTIVE"
        app.dependency_overrides.clear()
    assert (await reload(factory, Agent, world["agent"].id)).status == AgentStatus.ACTIVE


async def test_admin_dispute_notes_and_review_by_role(
    factory: Factory, world: dict[str, Any]
) -> None:
    job = await delivered_job(factory, world)
    dispute = Dispute(
        job_id=job.id,
        opened_by_user_id=world["buyer"].id,
        reason="OTHER",
        description="x",
        status=DisputeStatus.OPEN,
        opened_at=NOW,
    )
    async with factory() as db:
        db.add(dispute)
        _, ops = await signed_in_admin(db, "ops3@x.com", AdminRole.OPS)
        _, finance = await signed_in_admin(db, "fin3@x.com", AdminRole.FINANCE)
        await db.commit()
        async with admin_client(db) as http:
            path = f"/api/admin/disputes/{dispute.id}"
            note = await http.post(f"{path}/notes", headers=ops, json={"body": "Looked at it"})
            assert note.status_code == 201
            assert (await http.post(f"{path}/review", headers=ops)).status_code == 403
            assert (await http.post(f"{path}/review", headers=finance)).json()["status"] == (
                "UNDER_REVIEW"
            )
            page = (await http.get(path, headers=ops)).json()
            assert page["notes"][0]["body"] == "Looked at it"
            assert page["job"]["jobId"] == str(job.id)
        await db.commit()
        app.dependency_overrides.clear()
    async with factory() as db:
        assert (await db.scalar(select(Dispute.status))) == DisputeStatus.UNDER_REVIEW
