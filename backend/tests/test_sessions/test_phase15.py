"""Phase 15: the jobs list and job page (FE-07, FE-08), the Payments list (FE-14)
and the user's analytics (FE-11)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.dashboard.analytics import Window, periods, user_analytics
from app.dashboard.common import Page
from app.dashboard.invoices import InvoiceFilters, list_invoices
from app.dashboard.jobs import JobFilters, job_detail, list_jobs
from app.main import app
from app.models.agents import Agent
from app.models.deposits import ChainDeposit, DepositConfirmation, DepositMatchStatus, DepositSource
from app.models.disputes import Dispute, DisputeReason, DisputeStatus
from app.models.invoices import (
    Invoice,
    InvoiceItem,
    InvoiceItemKind,
    InvoiceStatus,
    ReleasePolicy,
)
from app.models.jobs import Job, JobStatus
from app.models.reviews import Review, ReviewAuthorKind, ReviewStatus
from app.models.sessions import Session, SessionPhase
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.models.users import User
from app.payments.core.enums import Chain
from tests.test_sessions.conftest import add, agent, make_job, make_session

Factory = async_sessionmaker[AsyncSession]
J = JobStatus


def at(day: str, hour: int = 10) -> datetime:
    return datetime.fromisoformat(f"{day}T{hour:02d}:00:00+00:00")


async def invoice(
    factory: Factory,
    job: Job,
    amount: str,
    *,
    status: InvoiceStatus = InvoiceStatus.PAID,
    paid_at: datetime | None = None,
    principal: str | None = None,
    chain: Chain = Chain.ARC,
    created_at: datetime | None = None,
) -> Invoice:
    """An invoice for `amount` USDC (6 decimals), paid at `paid_at` if given."""
    total = int(Decimal(amount) * 1_000_000)
    row = Invoice(
        id=uuid.uuid4(),
        job_id=job.id,
        session_id=job.session_id,
        user_id=job.buyer_id,
        agent_id=job.agent_id,
        chain=chain,
        token="USDC",
        status=status,
        total_base=Decimal(total),
        received_base=Decimal(total if paid_at else 0),
        created_at=created_at or paid_at or job.created_at,
        expires_at=(created_at or paid_at or job.created_at) + timedelta(hours=2),
        paid_at=paid_at,
    )
    items = []
    if principal:
        items.append(
            InvoiceItem(
                invoice_id=row.id,
                kind=InvoiceItemKind.PRINCIPAL,
                amount_base=Decimal(int(Decimal(principal) * 1_000_000)),
                fee_rate_bps=0,
                platform_fee_base=Decimal(0),
                network_fee_base=Decimal(0),
                release_policy=ReleasePolicy.ON_DEPOSIT,
            )
        )
    await add(factory, row, *items)
    return row


def transfer(kind: TransferKind, amount: str, **kw: Any) -> Transfer:
    return Transfer(
        kind=kind,
        chain=Chain.ARC,
        token="USDC",
        from_custody_wallet_id=uuid.uuid4(),
        to_address="0x" + "77" * 20,
        amount_base=Decimal(int(Decimal(amount) * 1_000_000)),
        status=TransferStatus.CONFIRMED,
        idempotency_key=f"t:{uuid.uuid4()}",
        **kw,
    )


async def second_agent(factory: Factory, world: dict[str, Any]) -> Agent:
    other = agent(world["owner"], name="Web Scraper", categories=["research"])
    await add(factory, other)
    return other


async def jobs_world(factory: Factory, world: dict[str, Any]) -> dict[str, Job]:
    """Five jobs over two agents, statuses, days and amounts."""
    buyer, doc = world["buyer"], world["agent"]
    scraper = await second_agent(factory, world)
    s1 = await make_session(factory, buyer, SessionPhase.IN_JOB, agent_id=doc.id)
    s2 = await make_session(factory, buyer, SessionPhase.IN_JOB, agent_id=scraper.id)
    jobs = {
        "running": await make_job(
            factory, s1, J.IN_PROGRESS, seq=1, created_at=at("2026-11-03"), paid_at=at("2026-11-03")
        ),
        "settled": await make_job(
            factory,
            s1,
            J.SETTLED,
            seq=2,
            created_at=at("2026-11-05"),
            paid_at=at("2026-11-05"),
            delivered_at=at("2026-11-05", 12),
            accepted_at=at("2026-11-05", 13),
        ),
        "cancelled": await make_job(
            factory,
            s2,
            J.CANCELLED,
            seq=1,
            created_at=at("2026-11-05", 11),
            cancelled_at=at("2026-11-05", 12),
        ),
        "disputed": await make_job(
            factory,
            s2,
            J.DISPUTED,
            seq=2,
            created_at=at("2026-11-08"),
            paid_at=at("2026-11-08"),
            delivered_at=at("2026-11-08", 11),
        ),
        "unpaid": await make_job(
            factory, s2, J.AWAITING_PAYMENT, seq=3, created_at=at("2026-11-09")
        ),
    }
    await invoice(factory, jobs["running"], "1", paid_at=at("2026-11-03"))
    await invoice(factory, jobs["settled"], "5", paid_at=at("2026-11-05"))
    await invoice(factory, jobs["disputed"], "12", paid_at=at("2026-11-08"))
    await invoice(
        factory, jobs["unpaid"], "3", status=InvoiceStatus.PENDING, created_at=at("2026-11-09")
    )
    return jobs


async def listed(factory: Factory, user: User, **kw: Any) -> list[str]:
    async with factory() as db:
        page = await list_jobs(db, user.id, JobFilters(**kw), Page(1, 50))
    return [f"{i['agent']['name']}#{i['seq']}" for i in page["items"]]


# ── Jobs (FE-07) ─────────────────────────────────────────────────────────────


async def test_the_jobs_list_filters_and_paginates(factory: Factory, world: dict[str, Any]) -> None:
    jobs = await jobs_world(factory, world)
    buyer = world["buyer"]

    assert await listed(factory, buyer) == [
        "Web Scraper#3",
        "Web Scraper#2",
        "Web Scraper#1",
        "Doc Summarizer#2",
        "Doc Summarizer#1",
    ], "newest first"
    assert await listed(factory, buyer, status="active") == ["Web Scraper#3", "Doc Summarizer#1"]
    assert await listed(factory, buyer, status="completed") == ["Doc Summarizer#2"]
    assert await listed(factory, buyer, status="cancelled") == ["Web Scraper#1"]
    assert await listed(factory, buyer, status="disputed") == ["Web Scraper#2"]
    assert sorted(await listed(factory, buyer, start=date(2026, 11, 5), end=date(2026, 11, 5))) == [
        "Doc Summarizer#2",
        "Web Scraper#1",
    ], "a single day"
    assert await listed(factory, buyer, agent_id=world["agent"].id) == [
        "Doc Summarizer#2",
        "Doc Summarizer#1",
    ]
    assert await listed(factory, buyer, min_amount=Decimal(5)) == [
        "Web Scraper#2",
        "Doc Summarizer#2",
    ], "on the paid total: the unpaid 3 USDC counts as 0"
    assert await listed(factory, buyer, max_amount=Decimal("1")) == [
        "Web Scraper#3",
        "Web Scraper#1",
        "Doc Summarizer#1",
    ]

    async with factory() as db:
        first = await list_jobs(db, buyer.id, JobFilters(), Page(1, 2))
        third = await list_jobs(db, buyer.id, JobFilters(), Page(3, 2))
        mine = await list_jobs(db, world["owner"].id, JobFilters(), Page(1, 2))
    assert first["meta"] | {"facets": None} == {
        "total": 5,
        "page": 1,
        "pageSize": 2,
        "hasNext": True,
        "facets": None,
    }
    assert [a["name"] for a in first["meta"]["facets"]["agents"]] == [
        "Doc Summarizer",
        "Web Scraper",
    ]
    assert len(third["items"]) == 1 and third["meta"]["hasNext"] is False
    assert mine["items"] == [] and mine["meta"]["facets"]["agents"] == []

    row = next(i for i in first["items"] if i["id"] == str(jobs["unpaid"].id))
    assert (row["status"], row["statusGroup"], row["amount"], row["durationSec"]) == (
        "AWAITING_PAYMENT",
        "active",
        None,
        None,
    )
    async with factory() as db:
        settled = (await list_jobs(db, buyer.id, JobFilters(status="completed"), Page(1, 5)))[
            "items"
        ][0]
    assert settled["amount"] == {"total": "5", "token": "USDC", "chain": "ARC"}
    assert settled["durationSec"] == 7200
    assert settled["actionLabel"] is None and settled["agent"]["name"] == "Doc Summarizer"


# ── Job page (FE-08) ─────────────────────────────────────────────────────────


def states(detail: dict[str, Any]) -> list[str]:
    return [f"{s['step']}:{s['state']}" for s in detail["timeline"]]


async def detail_of(factory: Factory, job: Job) -> dict[str, Any]:
    async with factory() as db:
        row = await db.get(Job, job.id)
        assert row is not None
        return await job_detail(db, row)


async def test_timelines_and_what_the_user_may_do(factory: Factory, world: dict[str, Any]) -> None:
    jobs = await jobs_world(factory, world)
    settled_invoice = await invoice(factory, jobs["settled"], "0.5", status=InvoiceStatus.CANCELLED)
    await add(
        factory,
        transfer(
            TransferKind.ESCROW_RELEASE,
            "4.5",
            job_id=jobs["settled"].id,
            confirmed_at=at("2026-11-05", 14),
        ),
        Dispute(
            job_id=jobs["disputed"].id,
            opened_by_user_id=world["buyer"].id,
            reason=DisputeReason.WRONG_RESULT,
            description="Not my document",
            status=DisputeStatus.OPEN,
            opened_at=at("2026-11-08", 12),
        ),
    )
    cancelled_paid = await make_job(
        factory,
        await make_session(
            factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
        ),
        J.CANCELLED,
        paid_at=at("2026-11-10"),
        cancel_requested_at=at("2026-11-10", 11),
        cancelled_at=at("2026-11-10", 12),
        cancel_note="Changed my mind",
    )
    await invoice(factory, cancelled_paid, "2", paid_at=at("2026-11-10"))

    settled = await detail_of(factory, jobs["settled"])
    assert states(settled) == [
        "requested:done",
        "invoiced:done",
        "paid:done",
        "in_progress:done",
        "delivered:done",
        "accepted:done",
        "paid_out:done",
    ]
    assert settled["timeline"][-1]["at"] == "2026-11-05T14:00:00+00:00"
    assert [i["invoiceId"] for i in settled["invoices"]][-1] == str(settled_invoice.id)
    assert (settled["canCancel"], settled["canAccept"], settled["canDispute"]) == (
        False,
        False,
        False,
    )
    assert settled["canReview"] is True and settled["review"] is None

    cancelled = await detail_of(factory, cancelled_paid)
    assert states(cancelled) == [
        "requested:done",
        "invoiced:done",
        "paid:done",
        "in_progress:done",
        "cancelled:done",
    ]
    assert cancelled["cancelNote"] == "Changed my mind" and cancelled["canCancel"] is False

    unpaid_cancel = await detail_of(factory, jobs["cancelled"])
    assert states(unpaid_cancel) == ["requested:done", "cancelled:done"]

    disputed = await detail_of(factory, jobs["disputed"])
    assert states(disputed) == [
        "requested:done",
        "invoiced:done",
        "paid:done",
        "in_progress:done",
        "delivered:done",
        "disputed:current",
    ]
    assert disputed["dispute"]["status"] == "OPEN" and disputed["canDispute"] is False

    running = await detail_of(factory, jobs["running"])
    assert states(running)[:5] == [
        "requested:done",
        "invoiced:done",
        "paid:done",
        "in_progress:current",
        "delivered:upcoming",
    ]
    assert running["canCancel"] is True

    unpaid = await detail_of(factory, jobs["unpaid"])
    assert states(unpaid)[:3] == ["requested:done", "invoiced:done", "paid:current"]
    assert unpaid["canCancel"] is True and unpaid["invoices"][0]["status"] == "PENDING"


async def test_a_free_job_skips_paying_and_a_delivery_can_be_accepted_or_disputed(
    factory: Factory, world: dict[str, Any]
) -> None:
    session = await make_session(
        factory, world["buyer"], SessionPhase.IN_JOB, agent_id=world["agent"].id
    )
    free = await make_job(factory, session, J.IN_PROGRESS)
    delivered = await make_job(
        factory,
        session,
        J.DELIVERED,
        seq=2,
        paid_at=at("2026-11-02"),
        delivered_at=datetime.now(UTC),
        accept_deadline=datetime.now(UTC) + timedelta(days=1),
    )
    late = await make_job(
        factory,
        session,
        J.DELIVERED,
        seq=3,
        delivered_at=datetime.now(UTC) - timedelta(days=2),
        accept_deadline=datetime.now(UTC) - timedelta(days=1),
    )
    accepted = await make_job(factory, session, J.ACCEPTED, seq=4, accepted_at=datetime.now(UTC))
    await add(
        factory,
        Review(
            job_id=accepted.id,
            reviewer_id=world["buyer"].id,
            agent_id=world["agent"].id,
            rating=5,
            body="Great",
            status=ReviewStatus.PUBLISHED,
            author_kind=ReviewAuthorKind.USER,
        ),
    )

    free_detail = await detail_of(factory, free)
    on_time = await detail_of(factory, delivered)
    too_late = await detail_of(factory, late)
    reviewed = await detail_of(factory, accepted)

    assert states(free_detail)[:4] == [
        "requested:done",
        "invoiced:skipped",
        "paid:skipped",
        "in_progress:current",
    ]
    assert (on_time["canAccept"], on_time["canDispute"], on_time["canCancel"]) == (
        True,
        True,
        False,
    )
    assert (too_late["canAccept"], too_late["canDispute"]) == (True, False)
    assert reviewed["canReview"] is False and reviewed["review"]["rating"] == 5


# ── Payments (FE-14) ─────────────────────────────────────────────────────────


async def test_the_payments_list_and_an_invoice_with_deposits_and_refunds(
    factory: Factory, world: dict[str, Any]
) -> None:
    jobs = await jobs_world(factory, world)
    refunded = await invoice(
        factory, jobs["cancelled"], "2", status=InvoiceStatus.REFUNDED, paid_at=at("2026-11-05")
    )
    await invoice(
        factory, jobs["cancelled"], "2", status=InvoiceStatus.EXPIRED, created_at=at("2026-11-04")
    )
    await add(
        factory,
        ChainDeposit(
            chain=Chain.ARC,
            token="USDC",
            tx_hash="0xdeposit",
            to_address="0xescrow",
            from_address="0xpayer",
            amount_base=Decimal(2_000_000),
            block_time=at("2026-11-05"),
            source=DepositSource.SIMULATED,
            confirmation=DepositConfirmation.FINAL,
            match_status=DepositMatchStatus.MATCHED,
            invoice_id=refunded.id,
        ),
        transfer(
            TransferKind.REFUND,
            "2",
            invoice_id=refunded.id,
            tx_hash="0xrefund",
            confirmed_at=at("2026-11-06"),
        ),
        transfer(TransferKind.ESCROW_RELEASE, "2", invoice_id=refunded.id),
    )
    buyer = world["buyer"]

    async def statuses(**kw: Any) -> list[str]:
        async with factory() as db:
            page = await list_invoices(db, buyer.id, InvoiceFilters(**kw), Page(1, 50))
        return sorted(i["status"] for i in page["items"])

    assert await statuses() == ["EXPIRED", "PAID", "PAID", "PAID", "PENDING", "REFUNDED"]
    assert await statuses(status="to_pay") == ["PENDING"]
    assert await statuses(status="paid") == ["PAID", "PAID", "PAID"]
    assert await statuses(status="refunds") == ["REFUNDED"]
    assert await statuses(status="ended") == ["EXPIRED"]
    assert await statuses(min_amount=Decimal(5)) == ["PAID", "PAID"]
    assert await statuses(job_id=jobs["cancelled"].id) == ["EXPIRED", "REFUNDED"]
    assert await statuses(chain="SOLANA") == []
    assert await statuses(start=date(2026, 11, 9), end=date(2026, 11, 9)) == ["PENDING"]

    async with factory() as db:
        page = await list_invoices(db, buyer.id, InvoiceFilters(status="refunds"), Page(1, 5))
    item = page["items"][0]
    assert item["agent"]["name"] == "Web Scraper"
    assert item["job"] == {
        "id": str(jobs["cancelled"].id),
        "seq": 1,
        "action": "summarize",
        "status": "CANCELLED",
    }


async def test_the_routes_return_typed_pages(
    factory: Factory, world: dict[str, Any], client: tuple[httpx.AsyncClient, Any]
) -> None:
    jobs = await jobs_world(factory, world)
    http, caller = client
    caller.user = world["buyer"]

    job_list = await http.get("/api/jobs", params={"status": "active", "pageSize": 1})
    job = await http.get(f"/api/jobs/{jobs['settled'].id}")
    invoices = await http.get("/api/invoices", params={"status": "paid", "minAmount": "4"})
    analytics = await http.get(
        "/api/me/analytics",
        params={"from": "2026-11-01", "to": "2026-11-30", "granularity": "week"},
    )
    too_long = await http.get(
        "/api/me/analytics", params={"from": "2024-01-01", "to": "2026-11-30"}
    )
    bad_status = await http.get("/api/jobs", params={"status": "nope"})
    caller.user = world["owner"]
    not_mine = await http.get(f"/api/jobs/{jobs['settled'].id}")

    assert job_list.status_code == 200
    assert job_list.json()["meta"]["total"] == 2 and len(job_list.json()["items"]) == 1
    assert job.json()["timeline"][0]["step"] == "requested" and job.json()["canReview"] is True
    assert [i["total"] for i in invoices.json()["items"]] == ["12", "5"]
    assert analytics.status_code == 200 and analytics.json()["kpis"]["jobs"] == 5
    assert too_long.status_code == 422 and bad_status.status_code == 422
    assert not_mine.status_code == 404


# ── Analytics (FE-11) ────────────────────────────────────────────────────────


async def test_analytics_on_a_fixed_fixture(factory: Factory, world: dict[str, Any]) -> None:
    """Agent A (no category): an accepted 2 USDC job and a cancelled 1 USDC job refunded in
    full. Agent B ("research"): a delivered 3 USDC job with 1 USDC of principal. Before the
    range: one 4 USDC job."""
    buyer, a = world["buyer"], world["agent"]
    b = await second_agent(factory, world)
    sa = await make_session(factory, buyer, SessionPhase.IN_JOB, agent_id=a.id)
    sb = await make_session(factory, buyer, SessionPhase.IN_JOB, agent_id=b.id)
    accepted = await make_job(
        factory,
        sa,
        J.ACCEPTED,
        seq=1,
        created_at=at("2026-11-02", 9),
        paid_at=at("2026-11-02", 10),
        delivered_at=at("2026-11-02", 11),
        accepted_at=at("2026-11-02", 12),
    )
    cancelled = await make_job(
        factory, sa, J.CANCELLED, seq=2, created_at=at("2026-11-10"), paid_at=at("2026-11-10")
    )
    delivered = await make_job(
        factory,
        sb,
        J.DELIVERED,
        seq=1,
        created_at=at("2026-11-20"),
        paid_at=at("2026-11-20", 10),
        delivered_at=at("2026-11-20", 12),
    )
    before = await make_job(factory, sb, J.SETTLED, seq=2, created_at=at("2026-10-25"))
    await invoice(factory, accepted, "2", paid_at=at("2026-11-02", 10))
    refunded = await invoice(
        factory, cancelled, "1", paid_at=at("2026-11-10"), status=InvoiceStatus.REFUNDED
    )
    await invoice(factory, delivered, "3", paid_at=at("2026-11-20", 10), principal="1")
    await invoice(factory, before, "4", paid_at=at("2026-10-25"))
    await add(
        factory,
        transfer(TransferKind.REFUND, "1", invoice_id=refunded.id, confirmed_at=at("2026-11-11")),
    )

    async with factory() as db:
        result = await user_analytics(
            db, buyer.id, first=date(2026, 11, 1), last=date(2026, 11, 30), granularity="week"
        )
        empty = await user_analytics(
            db, world["owner"].id, first=date(2026, 11, 1), last=date(2026, 11, 30)
        )

    kpis = result["kpis"]
    assert {k: v for k, v in kpis.items() if k != "previous"} == {
        "jobs": 3,
        "agentsUsed": 2,
        "spent": "4",  # 2 + (1 − 1 refunded) + (3 − 1 principal)
        "refunded": "1",
        "principalFunded": "1",
        "acceptanceRate": 0.5,
        "avgDeliverSec": 5400,  # (1 h + 2 h) / 2
    }
    assert kpis["previous"] == {
        "jobs": 1,
        "agentsUsed": 1,
        "spent": "4",
        "refunded": "0",
        "principalFunded": "0",
        "acceptanceRate": None,
        "avgDeliverSec": None,
    }
    weeks = periods(Window.of(date(2026, 11, 1), date(2026, 11, 30)), "week")
    assert [p["period"] for p in result["series"]["spend"]] == [w.isoformat() for w in weeks]
    assert sum(Decimal(p["byChain"].get("ARC", "0")) for p in result["series"]["spend"]) == 4
    totals = {
        g: sum(p[g] for p in result["series"]["jobsByStatus"])
        for g in ("active", "completed", "cancelled", "disputed")
    }
    assert totals == {"active": 1, "completed": 1, "cancelled": 1, "disputed": 0}
    assert [(t["agent"]["name"], t["spent"], t["jobs"]) for t in result["topAgents"]] == [
        ("Doc Summarizer", "2", 2),
        ("Web Scraper", "2", 1),
    ]
    assert sorted((c["category"], c["spent"]) for c in result["byCategory"]) == [
        ("Other", "2"),
        ("research", "2"),
    ]
    assert [r["seq"] for r in result["recent"]] == [1, 2, 1]
    assert empty["kpis"]["jobs"] == 0 and empty["topAgents"] == [] and empty["byCategory"] == []


def test_periods_cover_the_window() -> None:
    window = Window.of(date(2026, 1, 30), date(2026, 3, 2))
    assert [p.isoformat() for p in periods(window, "month")] == [
        "2026-01-01",
        "2026-02-01",
        "2026-03-01",
    ]
    assert len(periods(window, "day")) == 32
    assert periods(window, "week")[0] == date(2026, 1, 26)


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


_ = Session
