"""Phase 17 admin area: the dashboard, user and agent detail, sign-in support, task
runs, audit search and the job detail."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import queries
from app.admin.auth import AdminAuthService
from app.admin.deps import get_admin_auth
from app.api.deps import get_session
from app.core import redis as redis_module
from app.core.config import settings
from app.main import app
from app.models.admin import AdminAuditLog, AdminRole, AdminUser
from app.models.api_keys import ApiKey, ApiKeyEnvironment
from app.models.auth_session import AuthSession
from app.models.deposits import (
    ChainDeposit,
    DepositConfirmation,
    DepositMatchStatus,
    DepositSource,
)
from app.models.invoices import Invoice, InvoiceDepositTarget, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.outbox import OutboxEvent
from app.models.sessions import Session, SessionPhase
from app.models.task_runs import TaskRun
from app.payments.core.enums import Chain
from tests.admin_helpers import signed_in_admin
from tests.conftest import make_agent, make_user
from tests.fakes import FakeRedis


@pytest.fixture
async def client(db_session: AsyncSession) -> AsyncIterator[tuple[httpx.AsyncClient, FakeRedis]]:
    fake = FakeRedis()
    redis_module._clients[asyncio.get_running_loop()] = fake  # type: ignore[assignment]

    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db_session

    app.dependency_overrides[get_session] = get_test_session
    app.dependency_overrides[get_admin_auth] = lambda: AdminAuthService(db_session, fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http, fake
    app.dependency_overrides.clear()
    redis_module._clients.pop(asyncio.get_running_loop(), None)


async def headers_for(db: AsyncSession, fake: FakeRedis, role: AdminRole) -> dict[str, str]:
    _, headers = await signed_in_admin(db, f"{role.value.lower()}@ops.io", role, fake)
    await db.commit()
    return headers


async def world(db: AsyncSession) -> dict[str, Any]:
    """A buyer with a session, a job, an invoice RELEASING for an hour, and an API key."""
    buyer = await make_user(db, email="ada@example.com", display_name="Ada Lovelace")
    owner = await make_user(db)
    agent = await make_agent(db, owner.id)
    session = Session(user_id=buyer.id, agent_id=agent.id, phase=SessionPhase.IN_JOB)
    db.add(session)
    await db.flush()
    job = Job(
        session_id=session.id,
        seq=1,
        buyer_id=buyer.id,
        agent_id=agent.id,
        action="summarize",
        arguments={},
        status=JobStatus.IN_PROGRESS,
    )
    db.add(job)
    await db.flush()
    an_hour_ago = datetime.now(UTC) - timedelta(hours=1)
    db.add(
        Invoice(
            job_id=job.id,
            session_id=session.id,
            user_id=buyer.id,
            agent_id=agent.id,
            chain=Chain.ARC,
            token="USDC",
            status=InvoiceStatus.RELEASING,
            total_base=Decimal(2_000_000),
            received_base=Decimal(2_000_000),
            paid_at=an_hour_ago,
            created_at=an_hour_ago,
            updated_at=an_hour_ago,
            expires_at=an_hour_ago + timedelta(minutes=30),
        )
    )
    db.add(
        ApiKey(
            user_id=buyer.id,
            name="Bot",
            key_prefix="ab_local_abcdefg",
            key_hash="secret-hash",
            environment=ApiKeyEnvironment.SANDBOX,
            scopes=["agents:read"],
        )
    )
    await db.commit()
    return {"buyer": buyer, "agent": agent, "job": job}


async def test_the_dashboard_caches_money_and_keeps_operations_live(
    client: tuple[httpx.AsyncClient, FakeRedis],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http, fake = client
    await world(db_session)
    headers = await headers_for(db_session, fake, AdminRole.OPS)
    monkeypatch.setattr(settings, "AGGREGATE_CACHE_TTL_SECONDS", 1200)
    calls = 0
    real = queries._money

    async def counted(db: AsyncSession) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return await real(db)

    monkeypatch.setattr(queries, "_money", counted)

    first = await http.get("/api/admin/dashboard", headers=headers)
    second = await http.get("/api/admin/dashboard", headers=headers)

    assert first.status_code == second.status_code == 200, first.text
    assert calls == 1, "the second request within 20 minutes doesn't run the money queries"
    body = first.json()
    assert body["money"]["volume"] == [{"chain": "ARC", "24h": "2", "7d": "2", "30d": "2"}]
    ops = body["operations"]
    assert (ops["stuckInvoices"], ops["activeJobs"]) == (1, 1)
    assert {"openDisputes", "heldRefunds", "indexers", "taskFailures24h"} <= set(ops)


async def test_user_detail_and_sub_resources(
    client: tuple[httpx.AsyncClient, FakeRedis], db_session: AsyncSession
) -> None:
    http, fake = client
    w = await world(db_session)
    headers = await headers_for(db_session, fake, AdminRole.FINANCE)
    uid = w["buyer"].id

    found = await http.get("/api/admin/users", params={"q": "lovelace"}, headers=headers)
    assert [u["email"] for u in found.json()] == ["ada@example.com"]

    detail = (await http.get(f"/api/admin/users/{uid}", headers=headers)).json()
    assert detail["counts"] == {
        "sessions": 1,
        "jobs": 1,
        "invoices": 1,
        "wallets": 0,
        "apiKeys": 1,
        "agents": 0,
    }
    assert detail["signIn"]["locked"] is False

    for part in ("invoices", "jobs", "sessions", "transactions", "notifications"):
        response = await http.get(f"/api/admin/users/{uid}/{part}", headers=headers)
        assert response.status_code == 200, (part, response.text)
        assert "items" in response.json() and "meta" in response.json()
    keys = (await http.get(f"/api/admin/users/{uid}/api-keys", headers=headers)).json()
    assert keys[0]["scopes"] == ["agents:read"] and "keyHash" not in keys[0]
    assert "secret-hash" not in str(keys)
    assert (await http.get(f"/api/admin/users/{uuid.uuid4()}", headers=headers)).status_code == 404


async def test_unlock_and_reset_sign_in_are_audited(
    client: tuple[httpx.AsyncClient, FakeRedis], db_session: AsyncSession
) -> None:
    http, fake = client
    w = await world(db_session)
    buyer = w["buyer"]
    db_session.add(
        AuthSession(
            user_id=buyer.id,
            refresh_token_hash="h",
            refresh_token_prefix="p",
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    await db_session.commit()
    await fake.set(f"login_lock:{buyer.email}", "1", ex=600)
    headers = await headers_for(db_session, fake, AdminRole.OPS)

    locked = (await http.get(f"/api/admin/users/{buyer.id}", headers=headers)).json()
    assert locked["signIn"]["locked"] is True and locked["signIn"]["activeSessions"] == 1

    unlocked = await http.post(
        f"/api/admin/users/{buyer.id}/unlock", json={"reason": "Called support"}, headers=headers
    )
    assert unlocked.status_code == 200 and unlocked.json()["locked"] is False
    reset = await http.post(
        f"/api/admin/users/{buyer.id}/reset-sign-in", json={"reason": "Lost phone"}, headers=headers
    )
    assert reset.json() == {"revokedSessions": 1}

    actions = list(
        await db_session.scalars(
            select(AdminAuditLog.action).where(AdminAuditLog.target_id == str(buyer.id))
        )
    )
    assert sorted(actions) == ["user.reset_sign_in", "user.unlock"]
    searched = await http.get(
        "/api/admin/audit-log",
        params={"action": "user.", "targetId": str(buyer.id)},
        headers=await headers_for(db_session, fake, AdminRole.SUPERADMIN),
    )
    assert sorted(e["action"] for e in searched.json()) == ["user.reset_sign_in", "user.unlock"]


async def test_agent_sub_resources_and_job_detail(
    client: tuple[httpx.AsyncClient, FakeRedis], db_session: AsyncSession
) -> None:
    http, fake = client
    w = await world(db_session)
    headers = await headers_for(db_session, fake, AdminRole.OPS)
    aid = w["agent"].id

    jobs = (await http.get(f"/api/admin/agents/{aid}/jobs", headers=headers)).json()
    invoices = (await http.get(f"/api/admin/agents/{aid}/invoices", headers=headers)).json()
    reviews = (await http.get(f"/api/admin/agents/{aid}/reviews", headers=headers)).json()
    health = (await http.get(f"/api/admin/agents/{aid}/health", headers=headers)).json()
    assert (jobs["meta"]["total"], invoices["meta"]["total"], reviews["meta"]["total"]) == (1, 1, 0)
    assert health["consecutiveFailures"] == 0

    detail = await http.get(f"/api/admin/jobs/{w['job'].id}", headers=headers)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert {"timeline", "invoices", "transfers", "ledger", "disputes", "messages"} <= set(body)
    assert body["invoices"][0]["status"] == "RELEASING"


async def test_task_runs_filter_and_the_flower_link_is_for_superadmins(
    client: tuple[httpx.AsyncClient, FakeRedis],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http, fake = client
    now = datetime.now(UTC)
    db_session.add_all(
        [
            TaskRun(task_name="agents.health", trigger="BEAT", status="SUCCESS", started_at=now),
            TaskRun(
                task_name="payments.settle",
                trigger="BEAT",
                status="FAILED",
                started_at=now,
                error="boom",
            ),
        ]
    )
    await db_session.commit()
    ops = await headers_for(db_session, fake, AdminRole.OPS)
    superadmin = await headers_for(db_session, fake, AdminRole.SUPERADMIN)

    failed = (
        await http.get("/api/admin/task-runs", params={"status": "FAILED"}, headers=ops)
    ).json()
    assert [r["task"] for r in failed["items"]] == ["payments.settle"]
    assert "flowerUrl" not in failed["meta"]
    by_name = (
        await http.get("/api/admin/task-runs", params={"task": "health"}, headers=superadmin)
    ).json()
    assert [r["task"] for r in by_name["items"]] == ["agents.health"]
    assert "flowerUrl" not in by_name["meta"]  # FLOWER_URL isn't set
    # The task list covers the beat schedule and anything that ran
    assert {"agents.health", "payments.settle", "outbox.dispatch"} <= set(by_name["meta"]["tasks"])

    monkeypatch.setattr(settings, "FLOWER_URL", "http://localhost:5555/admin/flower/")
    exact = (
        await http.get(
            "/api/admin/task-runs", params={"name": "payments.settle"}, headers=superadmin
        )
    ).json()
    assert [r["task"] for r in exact["items"]] == ["payments.settle"]
    assert exact["meta"]["flowerUrl"] == "http://localhost:5555/admin/flower/"


async def test_global_search_finds_ids_hashes_and_names(
    client: tuple[httpx.AsyncClient, FakeRedis], db_session: AsyncSession
) -> None:
    http, fake = client
    w = await world(db_session)
    headers = await headers_for(db_session, fake, AdminRole.FINANCE)

    async def find(q: str) -> list[tuple[str, str]]:
        response = await http.get("/api/admin/search", params={"q": q}, headers=headers)
        assert response.status_code == 200, response.text
        return [(h["kind"], h["id"]) for h in response.json()]

    assert await find(str(w["job"].id)) == [("job", str(w["job"].id))]
    assert ("user", str(w["buyer"].id)) in await find("lovelace")
    assert ("agent", str(w["agent"].id)) in await find(w["agent"].slug)
    deposit = await orphan_deposit(db_session, "0xabc")
    assert await find("0xabc") == [("deposit", str(deposit.id))]
    assert await find("nothing-matches-this") == []


async def orphan_deposit(db: AsyncSession, address: str, amount: int = 2_000_000) -> ChainDeposit:
    deposit = ChainDeposit(
        chain=Chain.ARC,
        token="USDC",
        tx_hash="0xabc",
        to_address=address,
        from_address="0xsender",
        amount_base=Decimal(amount),
        block_time=datetime.now(UTC),
        source=list(DepositSource)[0],
        confirmation=DepositConfirmation.FINAL,
        match_status=DepositMatchStatus.ORPHAN,
    )
    db.add(deposit)
    await db.commit()
    return deposit


async def test_deposit_candidates_put_the_matching_amount_first(
    client: tuple[httpx.AsyncClient, FakeRedis], db_session: AsyncSession
) -> None:
    http, fake = client
    w = await world(db_session)
    escrow = "0xescrow"
    invoices = []
    for total in (5_000_000, 2_000_000):
        invoice = Invoice(
            job_id=w["job"].id,
            session_id=w["job"].session_id,
            user_id=w["buyer"].id,
            agent_id=w["agent"].id,
            chain=Chain.ARC,
            token="USDC",
            status=InvoiceStatus.PENDING,
            total_base=Decimal(total),
            received_base=Decimal(0),
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
        db_session.add(invoice)
        await db_session.flush()
        db_session.add(
            InvoiceDepositTarget(
                invoice_id=invoice.id, escrow_wallet_id=uuid.uuid4(), address=escrow
            )
        )
        invoices.append(invoice)
    await db_session.commit()
    deposit = await orphan_deposit(db_session, escrow)
    headers = await headers_for(db_session, fake, AdminRole.FINANCE)

    found = (await http.get(f"/api/admin/deposits/{deposit.id}/candidates", headers=headers)).json()

    assert [c["invoiceId"] for c in found] == [str(invoices[1].id), str(invoices[0].id)]
    assert (found[0]["exactAmount"], found[1]["exactAmount"]) == (True, False)


async def test_outbox_failures_can_be_retried_by_ops(
    client: tuple[httpx.AsyncClient, FakeRedis], db_session: AsyncSession
) -> None:
    http, fake = client
    event = OutboxEvent(
        event_type="invoice.paid",
        aggregate_type="invoice",
        aggregate_id=uuid.uuid4(),
        payload={},
        attempts=8,
        failed_at=datetime.now(UTC),
        last_error="boom",
    )
    db_session.add(event)
    await db_session.commit()
    ops = await headers_for(db_session, fake, AdminRole.OPS)

    failed = (await http.get("/api/admin/outbox", headers=ops)).json()
    assert [e["id"] for e in failed["items"]] == [str(event.id)]
    retried = await http.post(f"/api/admin/outbox/{event.id}/retry", headers=ops)
    assert retried.status_code == 200 and retried.json()["failedAt"] is None
    again = await http.post(f"/api/admin/outbox/{event.id}/retry", headers=ops)
    assert again.status_code == 409
    assert (await http.get("/api/admin/outbox", headers=ops)).json()["meta"]["total"] == 0


async def test_message_a_user_and_reset_an_admins_totp(
    client: tuple[httpx.AsyncClient, FakeRedis], db_session: AsyncSession
) -> None:
    http, fake = client
    w = await world(db_session)
    root = await headers_for(db_session, fake, AdminRole.SUPERADMIN)
    sent = await http.post(
        f"/api/admin/users/{w['buyer'].id}/message",
        json={"title": "About your dispute", "body": "We're looking into it."},
        headers=root,
    )
    assert sent.status_code == 202
    queued = [str(e.payload) for e in await db_session.scalars(select(OutboxEvent))]
    assert any("About your dispute" in p for p in queued), "the message is queued for delivery"

    await headers_for(db_session, fake, AdminRole.OPS)
    ops = await db_session.scalar(select(AdminUser).where(AdminUser.role == AdminRole.OPS))
    assert ops is not None
    reset = await http.post(f"/api/admin/admins/{ops.id}/reset-totp", headers=root)
    assert reset.status_code == 200, reset.text
    superadmin = await db_session.scalar(
        select(AdminUser).where(AdminUser.role == AdminRole.SUPERADMIN)
    )
    assert superadmin is not None
    own = await http.post(f"/api/admin/admins/{superadmin.id}/reset-totp", headers=root)
    assert own.status_code == 403, "a superadmin's TOTP is reset from the CLI only"


async def test_the_dashboard_counts_the_queues(
    client: tuple[httpx.AsyncClient, FakeRedis], db_session: AsyncSession
) -> None:
    http, fake = client
    await world(db_session)
    await orphan_deposit(db_session, "0xnowhere")
    headers = await headers_for(db_session, fake, AdminRole.FINANCE)

    body = (await http.get("/api/admin/dashboard", headers=headers)).json()

    ops = body["operations"]
    assert (ops["orphanDeposits"], ops["approvalsAwaiting"], ops["outboxFailures"]) == (1, 0, 0)
    assert body["escrow"] == [{"chain": "ARC", "token": "USDC", "amount": "2", "invoices": 1}]
