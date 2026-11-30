"""Phase 16: the agent owner's dashboard — scoping and privacy (D-88, D-123), jobs,
invoices, the overview and agent analytics, capabilities refresh, tier reviews, the
payout recheck, soft delete and the one dispute reply."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.admin import accounts
from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.api.routes import agents as agent_routes
from app.main import app
from app.models.admin import AdminAuditLog, AdminRole
from app.models.agents import Agent, AgentStatus, AgentTier, AgentTierReview, TierReviewStatus
from app.models.disputes import Dispute, DisputeReason, DisputeStatus
from app.models.invoices import (
    Invoice,
    InvoiceDepositTarget,
    InvoiceItem,
    InvoiceItemKind,
    InvoiceStatus,
    ReleasePolicy,
)
from app.models.jobs import Job, JobStatus
from app.models.payments import AgentPayoutAddress
from app.models.reviews import Review, ReviewAuthorKind, ReviewStatus
from app.models.sessions import InputRequestStatus, SessionInputRequest, SessionPhase
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.models.users import User
from app.owner import tier_reviews
from app.owner.analytics import agent_analytics, owner_overview
from app.owner.jobs import FORBIDDEN_KEYS
from app.owner.scope import client_pseudonym
from app.payments.core.enums import Chain, ReadinessStatus
from app.services.agent_service import AgentService
from app.services.agent_validator import AgentValidationError
from tests.admin_helpers import admin_client, signed_in_admin
from tests.test_sessions.conftest import (
    ACCEPTS_ARC,
    PRICE,
    add,
    agent,
    make_job,
    make_session,
    outbox_types,
    user,
)

Factory = async_sessionmaker[AsyncSession]
J = JobStatus
SECRET_ARGUMENT = "TOP-SECRET-ARGUMENT-4471"
SECRET_ANSWER = "TOP-SECRET-ANSWER-9902"


async def paid_invoice(
    factory: Factory,
    job: Job,
    service: str,
    *,
    status: InvoiceStatus = InvoiceStatus.PAID,
    paid_at: datetime | None = None,
) -> Invoice:
    """An Arc invoice with one SERVICE_FEE item: 5% platform fee, 0.01 network fee."""
    base = int(Decimal(service) * 1_000_000)
    platform, network = base // 20, 10_000
    now = paid_at or datetime.now(UTC)
    invoice = Invoice(
        id=uuid.uuid4(),
        job_id=job.id,
        session_id=job.session_id,
        user_id=job.buyer_id,
        agent_id=job.agent_id,
        chain=Chain.ARC,
        token="USDC",
        status=status,
        total_base=Decimal(base + network),
        received_base=Decimal(base + network),
        created_at=now,
        expires_at=now + timedelta(hours=1),
        paid_at=now,
    )
    await add(
        factory,
        invoice,
        InvoiceItem(
            invoice_id=invoice.id,
            kind=InvoiceItemKind.SERVICE_FEE,
            amount_base=Decimal(base),
            fee_rate_bps=500,
            platform_fee_base=Decimal(platform),
            network_fee_base=Decimal(network),
            release_policy=ReleasePolicy.ON_ACCEPTANCE,
        ),
        InvoiceDepositTarget(
            invoice_id=invoice.id,
            escrow_wallet_id=uuid.uuid4(),
            address="0x" + "ab" * 20,
            to_ref=None,
        ),
    )
    return invoice


def transfer(kind: TransferKind, amount: str, invoice: Invoice, **kw: Any) -> Transfer:
    return Transfer(
        kind=kind,
        chain=Chain.ARC,
        token="USDC",
        from_custody_wallet_id=uuid.uuid4(),
        to_address=kw.pop("to_address", "0x" + "52" * 20),
        amount_base=Decimal(int(Decimal(amount) * 1_000_000)),
        status=kw.pop("status", TransferStatus.CONFIRMED),
        idempotency_key=f"t:{uuid.uuid4()}",
        invoice_id=invoice.id,
        job_id=invoice.job_id,
        **kw,
    )


@pytest.fixture
async def owner_world(factory: Factory, world: dict[str, Any]) -> dict[str, Any]:
    """The world agent ACTIVE with jobs: a settled one (paid out), a disputed one with a
    form answered, and one in escrow. A second owner with their own agent."""
    a = world["agent"]
    async with factory() as db:
        row = await db.get(Agent, a.id)
        assert row is not None
        row.categories = ["research"]
        await db.commit()
    session = await make_session(factory, world["buyer"], SessionPhase.IN_JOB, agent_id=a.id)
    settled = await make_job(
        factory,
        session,
        J.SETTLED,
        seq=1,
        arguments={"document": SECRET_ARGUMENT},
        created_at=datetime.now(UTC) - timedelta(days=2),
        paid_at=datetime.now(UTC) - timedelta(days=2),
        delivered_at=datetime.now(UTC) - timedelta(days=2) + timedelta(hours=1),
        accepted_at=datetime.now(UTC) - timedelta(days=1),
        service_response={"summary": "18%"},
    )
    disputed = await make_job(
        factory,
        session,
        J.DISPUTED,
        seq=2,
        arguments={"document": SECRET_ARGUMENT},
        paid_at=datetime.now(UTC) - timedelta(hours=5),
        delivered_at=datetime.now(UTC) - timedelta(hours=4),
    )
    escrow = await make_job(factory, session, J.IN_PROGRESS, seq=3, paid_at=datetime.now(UTC))
    settled_invoice = await paid_invoice(
        factory, settled, "4", status=InvoiceStatus.DISBURSED, paid_at=settled.paid_at
    )
    disputed_invoice = await paid_invoice(factory, disputed, "2")
    await paid_invoice(factory, escrow, "1")
    dispute = Dispute(
        job_id=disputed.id,
        opened_by_user_id=world["buyer"].id,
        reason=DisputeReason.WRONG_RESULT,
        description="Not my document",
        status=DisputeStatus.OPEN,
        opened_at=datetime.now(UTC) - timedelta(hours=3),
    )
    await add(
        factory,
        transfer(
            TransferKind.ESCROW_RELEASE,
            "3.79",  # 4 − 0.2 platform − 0.01 network
            settled_invoice,
            confirmed_at=datetime.now(UTC) - timedelta(days=1),
            tx_hash="0xpayout",
        ),
        transfer(TransferKind.PLATFORM_FEE, "0.2", settled_invoice, to_address="0xfees"),
        transfer(
            TransferKind.REFUND,
            "0.5",
            disputed_invoice,
            to_address="0xUSER-REFUND-ADDRESS",
        ),
        dispute,
        SessionInputRequest(
            session_id=session.id,
            job_id=disputed.id,
            request_id="opts",
            message="How long?",
            schema={
                "type": "object",
                "properties": {"words": {"type": "integer", "title": "Length"}},
            },
            status=InputRequestStatus.ANSWERED,
            prefill={"words": SECRET_ANSWER},
            values_redacted={"words": SECRET_ANSWER},
            answered_at=datetime.now(UTC) - timedelta(hours=4, minutes=30),
        ),
        Review(
            job_id=settled.id,
            reviewer_id=world["buyer"].id,
            agent_id=a.id,
            rating=4,
            body="Solid",
            status=ReviewStatus.PUBLISHED,
            author_kind=ReviewAuthorKind.USER,
        ),
    )
    other_owner = user()
    await add(factory, other_owner)
    other_agent = agent(other_owner, name="Rival Bot")
    await add(factory, other_agent)
    return {
        **world,
        "session": session,
        "settled": settled,
        "disputed": disputed,
        "escrow": escrow,
        "settled_invoice": settled_invoice,
        "dispute": dispute,
        "other_owner": other_owner,
        "other_agent": other_agent,
    }


def keys_in(value: Any) -> set[str]:
    """Every dict key in a JSON value, at any depth."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in keys_in(v)}
    if isinstance(value, list):
        return {k for v in value for k in keys_in(v)}
    return set()


# ── Privacy and scoping (D-88, D-123) ────────────────────────────────────────


async def test_owner_jobs_never_carry_arguments_answers_or_the_user(
    owner_world: dict[str, Any], client: tuple[httpx.AsyncClient, Any]
) -> None:
    http, caller = client
    caller.user = owner_world["owner"]
    w = owner_world

    listed = await http.get("/api/owner/jobs")
    detail = await http.get(f"/api/owner/jobs/{w['disputed'].id}")
    by_session = await http.get("/api/owner/jobs", params={"sessionId": str(w["session"].id)})
    other_session = await http.get("/api/owner/jobs", params={"sessionId": str(uuid.uuid4())})

    for response in (listed, detail):
        assert response.status_code == 200, response.text
        text = response.text
        assert SECRET_ARGUMENT not in text and SECRET_ANSWER not in text
        assert w["buyer"].email not in text and str(w["buyer"].id) not in text
        assert str(w["session"].id) not in text
        assert not (keys_in(response.json()) & FORBIDDEN_KEYS)
    body = detail.json()
    pseudonym = client_pseudonym(w["buyer"].id, w["agent"].id)
    assert body["client"] == pseudonym and pseudonym.startswith("Client ")
    assert body["inputs"] == [
        {
            "requestId": "opts",
            "message": "How long?",
            "fields": ["Length"],
            "status": "ANSWERED",
            "requestedAt": body["inputs"][0]["requestedAt"],
            "answeredAt": body["inputs"][0]["answeredAt"],
        }
    ]
    assert body["dispute"]["canRespond"] is True and body["dispute"]["agentResponse"] is None
    assert body["invoice"]["payout"] == "1.89"  # 2 − 0.1 platform − 0.01 network
    assert [i["client"] for i in listed.json()["items"]] == [pseudonym] * 3
    assert by_session.json()["meta"]["total"] == 3 and other_session.json()["meta"]["total"] == 0


async def test_another_owner_gets_404s_and_empty_lists(
    owner_world: dict[str, Any], client: tuple[httpx.AsyncClient, Any]
) -> None:
    http, caller = client
    w = owner_world
    caller.user = w["other_owner"]

    job = await http.get(f"/api/owner/jobs/{w['settled'].id}")
    invoice = await http.get(f"/api/owner/invoices/{w['settled_invoice'].id}")
    analytics = await http.get(f"/api/agents/{w['agent'].id}/analytics")
    review = await http.get(f"/api/agents/{w['agent'].id}/tier-review")
    overview = await http.get("/api/owner/overview", params={"agentId": str(w["agent"].id)})
    jobs = await http.get("/api/owner/jobs", params={"agentId": str(w["agent"].id)})
    invoices = await http.get("/api/owner/invoices")
    reply = await http.post(
        f"/api/agents/{w['agent'].id}/disputes/{w['dispute'].id}/response", json={"text": "x"}
    )

    assert [r.status_code for r in (job, invoice, analytics, review, overview)] == [404] * 5
    assert jobs.json()["items"] == [] and invoices.json()["items"] == []
    assert reply.status_code in (403, 404)


async def test_the_pseudonym_is_stable_per_agent_and_differs_across_agents() -> None:
    user_id, agent_id = uuid.uuid4(), uuid.uuid4()
    first = client_pseudonym(user_id, agent_id)
    assert first == client_pseudonym(user_id, agent_id)
    assert len(first) == len("Client ABCD")
    assert all(c in "0123456789ABCDEF" for c in first.removeprefix("Client "))
    others = {client_pseudonym(user_id, uuid.uuid4()) for _ in range(20)}
    assert others - {first}, "another agent sees another label"


# ── Invoices (FE-27) ─────────────────────────────────────────────────────────


async def test_an_owner_invoice_shows_legs_and_refund_amounts_only(
    owner_world: dict[str, Any], client: tuple[httpx.AsyncClient, Any]
) -> None:
    http, caller = client
    caller.user = owner_world["owner"]
    w = owner_world

    settled = (await http.get(f"/api/owner/invoices/{w['settled_invoice'].id}")).json()
    listed = (await http.get("/api/owner/invoices", params={"status": "paid"})).json()
    disputed_id = next(
        i["id"]
        for i in (await http.get("/api/owner/invoices")).json()["items"]
        if i["job"]["seq"] == 2
    )
    disputed = await http.get(f"/api/owner/invoices/{disputed_id}")

    assert [(leg["kind"], leg["amount"]) for leg in settled["legs"]] == [
        ("ESCROW_RELEASE", "3.79"),
        ("PLATFORM_FEE", "0.2"),
    ]
    assert settled["payout"] == {
        "amount": "3.79",
        "token": "USDC",
        "chain": "ARC",
        "status": "CONFIRMED",
    }
    assert settled["escrowAddress"] == "0xabab…abab"
    assert settled["serviceFee"] == "4" and settled["platformFee"] == "0.2"
    assert len(listed["items"]) == 3
    assert disputed.json()["refunds"] == [
        {"amount": "0.5", "status": "CONFIRMED", "at": disputed.json()["refunds"][0]["at"]}
    ]
    assert "USER-REFUND-ADDRESS" not in disputed.text


# ── Overview and analytics (FE-20, FE-21) ────────────────────────────────────


async def test_the_overview_and_agent_analytics(
    factory: Factory, owner_world: dict[str, Any]
) -> None:
    w = owner_world
    today = datetime.now(UTC).date()
    async with factory() as db:
        overview = await owner_overview(
            db, w["owner"].id, first=today - timedelta(days=6), last=today
        )
        row = await db.get(Agent, w["agent"].id)
        assert row is not None
        analytics = await agent_analytics(db, row, first=today - timedelta(days=6), last=today)

    kpis = overview["kpis"]
    assert kpis["netEarnings"] == "3.79"
    # escrow: the disputed job (1.89) and the running one (1 − 0.05 − 0.01 = 0.94)
    assert kpis["pendingEscrow"] == "2.83"
    assert kpis["heldPayouts"] == {"amount": "0", "count": 0}
    assert (kpis["jobs"], kpis["jobsCompleted"]) == (3, 1)
    assert kpis["successRate"] == 0.5  # 1 completed of completed + disputed
    assert kpis["disputeRate"] == 0.5  # 1 dispute of 2 deliveries
    assert kpis["avgRating"] == "4"
    assert overview["payoutsByChain"] == [{"chain": "ARC", "amount": "3.79"}]
    kinds = {item["kind"] for item in overview["attention"]}
    assert "dispute_awaiting_reply" in kinds
    assert sum(sum(p["byAgent"].values()) for p in overview["series"]["jobsByAgent"]) == 3

    assert analytics["kpis"]["earned"] == "3.79"
    assert (analytics["kpis"]["completed"], analytics["kpis"]["disputed"]) == (1, 1)
    assert analytics["byAction"] == [{"action": "summarize", "jobs": 3, "earned": "3.79"}]
    assert [b["count"] for b in analytics["ratings"]] == [0, 0, 0, 1, 0]
    assert analytics["recentReviews"][0]["rating"] == 4
    assert analytics["kpis"]["avgDurationSec"] is not None


async def test_attention_lists_what_to_fix(factory: Factory, owner_world: dict[str, Any]) -> None:
    w = owner_world
    async with factory() as db:
        payout = await db.scalar(
            select(AgentPayoutAddress).where(AgentPayoutAddress.agent_id == w["agent"].id)
        )
        assert payout is not None
        payout.readiness_status = ReadinessStatus.NOT_READY
        payout.readiness_detail = "No USDC trustline."
        db.add(
            AgentTierReview(
                agent_id=w["agent"].id,
                requested_tier=AgentTier.LEVEL_2,
                note="",
                links=[],
                status=TierReviewStatus.PENDING,
            )
        )
        await db.commit()
        today = date.today()
        overview = await owner_overview(db, w["owner"].id, first=today, last=today)
    kinds = sorted(item["kind"] for item in overview["attention"])
    assert kinds == ["dispute_awaiting_reply", "payout_not_ready", "tier_review_pending"]
    assert "trustline" in next(
        i["message"] for i in overview["attention"] if i["kind"] == "payout_not_ready"
    )


# ── Dispute reply (D-53) ─────────────────────────────────────────────────────


async def test_the_owner_replies_once(
    owner_world: dict[str, Any], client: tuple[httpx.AsyncClient, Any]
) -> None:
    http, caller = client
    caller.user = owner_world["owner"]
    url = f"/api/agents/{owner_world['agent'].id}/disputes/{owner_world['dispute'].id}/response"
    first = await http.post(url, json={"text": "We summarised the file you sent."})
    second = await http.post(url, json={"text": "Again"})
    detail = await http.get(f"/api/owner/jobs/{owner_world['disputed'].id}")

    assert first.status_code == 200 and first.json()["agentResponse"].startswith("We summarised")
    assert second.status_code == 409
    assert detail.json()["dispute"]["canRespond"] is False


# ── Tier reviews (FE-23) ─────────────────────────────────────────────────────


async def test_tier_reviews_from_request_to_decision(
    factory: Factory, owner_world: dict[str, Any], client: tuple[httpx.AsyncClient, Any]
) -> None:
    http, caller = client
    caller.user = owner_world["owner"]
    url = f"/api/agents/{owner_world['agent'].id}/tier-review"

    lower = await http.post(url, json={"requestedTier": "LEVEL_1"})
    asked = await http.post(
        url,
        json={
            "requestedTier": "LEVEL_2",
            "note": "40 jobs, no disputes lost.",
            "links": ["https://example.com/a"],
        },
    )
    again = await http.post(url, json={"requestedTier": "LEVEL_3"})
    latest = await http.get(url)
    withdrawn = await http.delete(url)
    reasked = await http.post(url, json={"requestedTier": "LEVEL_2", "note": "Again"})

    assert lower.status_code == 422 and lower.json()["detail"]["code"] == "TIER_NOT_HIGHER"
    assert asked.status_code == 201 and asked.json()["status"] == "PENDING"
    assert again.status_code == 409 and again.json()["detail"]["code"] == "REVIEW_PENDING"
    assert latest.json()["links"] == ["https://example.com/a"]
    assert withdrawn.json()["status"] == "WITHDRAWN"
    assert reasked.status_code == 201

    async with factory() as db:
        finance = await accounts.create_admin(
            db,
            email="finance@example.com",
            password="admin password 123",
            role=AdminRole.FINANCE,
            actor_id=None,
            via="cli",
        )
        queue = await tier_reviews.list_reviews(db, TierReviewStatus.PENDING)
        review, agent_row = await tier_reviews.decide(
            db, queue[0][0].id, finance, approve=True, tier=None, note="Welcome to level 2."
        )
        await db.commit()
        assert (review.status, agent_row.tier) == (TierReviewStatus.APPROVED, AgentTier.LEVEL_2)
        with pytest.raises(tier_reviews.TierReviewError):
            await tier_reviews.decide(db, review.id, finance, approve=False, tier=None, note="")

    third = await http.post(url, json={"requestedTier": "LEVEL_3", "note": "More"})
    async with factory() as db:
        finance = await accounts.create_admin(
            db,
            email="finance2@example.com",
            password="admin password 123",
            role=AdminRole.FINANCE,
            actor_id=None,
            via="cli",
        )
        rejected, _ = await tier_reviews.decide(
            db,
            uuid.UUID(third.json()["id"]),
            finance,
            approve=False,
            tier=None,
            note="Come back after 100 jobs.",
        )
        await db.commit()
    events = await outbox_types(factory)
    assert rejected.status == TierReviewStatus.REJECTED
    assert "admin:admin_tier_review_requested" in events
    assert "notify:tier_changed" in events and "notify:tier_review_rejected" in events


async def test_the_admin_tier_review_routes(factory: Factory, world: dict[str, Any]) -> None:
    async with factory() as db:
        review = AgentTierReview(
            agent_id=world["agent"].id,
            requested_tier=AgentTier.LEVEL_2,
            note="Please",
            links=[],
            status=TierReviewStatus.PENDING,
        )
        db.add(review)
        await db.commit()
        _, ops = await signed_in_admin(db, "ops@example.com", AdminRole.OPS)
        _, finance = await signed_in_admin(db, "fin@example.com", AdminRole.FINANCE)
        await db.commit()
        async with admin_client(db) as http:
            queue = await http.get("/api/admin/tier-reviews", headers=ops)
            refused = await http.post(
                f"/api/admin/tier-reviews/{review.id}/decide",
                json={"approve": True},
                headers=ops,
            )
            decided = await http.post(
                f"/api/admin/tier-reviews/{review.id}/decide",
                json={"approve": True, "note": "Earned it."},
                headers=finance,
            )
        app.dependency_overrides.clear()
        audit = await db.scalar(
            select(AdminAuditLog).where(AdminAuditLog.action == "agent.tier_review_decide")
        )

    assert [(r["agent"]["name"], r["status"]) for r in queue.json()] == [
        ("Doc Summarizer", "PENDING")
    ]
    assert refused.status_code == 403
    assert decided.status_code == 200 and decided.json()["status"] == "APPROVED"
    assert decided.json()["agent"]["tier"] == "LEVEL_2"
    assert audit is not None and audit.after["tier"] == "LEVEL_2"


async def test_a_draft_agent_cant_ask_for_a_tier(
    factory: Factory, world: dict[str, Any], client: tuple[httpx.AsyncClient, Any]
) -> None:
    http, caller = client
    caller.user = world["owner"]
    draft = agent(world["owner"], name="Draft", status=AgentStatus.DRAFT)
    await add(factory, draft)
    response = await http.post(
        f"/api/agents/{draft.id}/tier-review", json={"requestedTier": "LEVEL_2"}
    )
    assert response.status_code == 409 and response.json()["detail"]["code"] == "NOT_ONBOARDED"


# ── Capabilities refresh (FE-22) ─────────────────────────────────────────────


def capabilities(**summarize: Any) -> dict[str, Any]:
    action = {
        "command": "summarize",
        "description": "summarize things",
        "input_schema": {
            "type": "object",
            "properties": {"document": {"type": "string"}},
            "required": ["document"],
        },
        "pricing": PRICE,
        "accepted_payment": ACCEPTS_ARC,
        "max_duration_minutes": 30,
        "funding": None,
        **summarize,
    }
    translate = {**action, "command": "translate", "description": "translate things"}
    return {"schema_version": 2, "message": "I summarize.", "actions": [action, translate]}


async def test_refreshing_capabilities_reports_the_diff(
    factory: Factory, owner_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    documents = [
        capabilities(description="Summaries with tables", max_duration_minutes=45),
        {"schema_version": 2, "message": "x", "actions": [{"command": "broken"}]},
    ]

    async def fetch(self: Any, base_url: str, key: str) -> dict[str, Any]:
        return documents.pop(0)

    monkeypatch.setattr("app.services.agent_validator.AgentValidator.fetch_capabilities", fetch)
    async with factory() as db:
        owner = await db.get(User, owner_world["owner"].id)
        assert owner is not None
        diff = await AgentService(db).refresh_capabilities(owner, owner_world["agent"].id)
        await db.commit()
        with pytest.raises(AgentValidationError):
            await AgentService(db).refresh_capabilities(owner, owner_world["agent"].id)
        row = await db.get(Agent, owner_world["agent"].id)
        assert row is not None
    assert diff == {
        "added": ["translate"],
        "changed": [
            {"name": "summarize", "fields": ["description", "maxDurationMinutes"]},
        ],
        "removed": [],
    }
    assert row.status == AgentStatus.ACTIVE


# ── Payouts and settings ─────────────────────────────────────────────────────


async def test_recheck_all_and_soft_delete(
    factory: Factory, owner_world: dict[str, Any], client: tuple[httpx.AsyncClient, Any]
) -> None:
    http, caller = client
    caller.user = owner_world["owner"]
    agent_id = owner_world["agent"].id

    rechecked = await http.post(f"/api/agents/{agent_id}/payout-addresses/recheck")
    blocked = await http.delete(f"/api/agents/{agent_id}")
    async with factory() as db:
        for job in await db.scalars(select(Job).where(Job.agent_id == agent_id)):
            job.status = J.SETTLED
        await db.commit()
    deleted = await http.delete(f"/api/agents/{agent_id}")
    cards = await http.get("/api/owner/agents")
    jobs = await http.get("/api/owner/jobs")
    detail = await http.get(f"/api/agents/{agent_id}")

    assert rechecked.status_code == 200 and rechecked.json()[0]["chain"] == "ARC"
    assert blocked.status_code == 409
    assert deleted.status_code == 204
    assert cards.json() == []
    assert jobs.json()["meta"]["total"] == 3, "history stays"
    assert detail.status_code == 404
    async with factory() as db:
        row = await db.get(Agent, agent_id)
        payouts = list(
            await db.scalars(
                select(AgentPayoutAddress).where(AgentPayoutAddress.agent_id == agent_id)
            )
        )
    assert row is not None and row.deleted_at is not None and row.status == AgentStatus.PAUSED
    assert all(p.replaced_at is not None for p in payouts)


async def test_agent_cards(
    owner_world: dict[str, Any], client: tuple[httpx.AsyncClient, Any]
) -> None:
    http, caller = client
    caller.user = owner_world["owner"]
    cards = (await http.get("/api/owner/agents")).json()
    assert [c["name"] for c in cards] == ["Doc Summarizer"]
    payout = cards[0]["payout"][0]
    assert (payout["chain"], payout["token"], payout["ready"]) == ("ARC", "USDC", True)
    assert cards[0]["pendingTierReview"] is None
    # live: 3 jobs, 1 completed of completed + disputed, one 4★ review, one payout
    assert (
        cards[0]["totalJobs"],
        cards[0]["successRate"],
        cards[0]["avgRating"],
        cards[0]["totalEarned"],
    ) == (3, "0.5", "4", "3.79")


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
    app.dependency_overrides[agent_routes.get_active_user] = current_user
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http, caller
    app.dependency_overrides.clear()
