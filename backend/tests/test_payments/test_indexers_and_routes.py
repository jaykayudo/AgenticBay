"""Indexers (stream, sweep, supervision, heartbeat), capabilities v2, the session's
payment chain, and the invoice and admin payment routes (Phase 7)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.core.platform_settings import SIM_CONFIRM_DELAY_SECONDS, platform_settings
from app.indexers import cursors, heartbeat
from app.indexers.base import Beat, ChainIndexer, DepositWriter
from app.indexers.runner import IndexerRunner
from app.indexers.simulated import SimulatedIndexer
from app.main import app
from app.models.admin import AdminAuditLog, AdminRole
from app.models.agents import AgentAction
from app.models.deposits import ChainDeposit, DepositConfirmation, DepositMatchStatus
from app.models.invoices import Invoice, InvoiceItemKind, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.outbox import OutboxEvent
from app.models.payments import AgentPayoutAddress
from app.models.sessions import Session
from app.models.users import User
from app.payments.core.enums import Chain, ReadinessStatus
from app.payments.invoices import CreatedInvoice, InvoiceService, ItemRequest
from app.payments.matcher import match_deposit
from app.payments.providers.simulated import state as sim_state
from app.services.capabilities import (
    CapabilitiesError,
    check_accepted_payment,
    parse_capabilities,
    price_range,
)
from app.sessions.errors import InvalidPhaseError
from app.sessions.outbound import Outbound
from app.sessions.payment_chain import (
    ChainNotAcceptedError,
    choose_payment_chain,
    payment_options,
)
from tests.admin_helpers import admin_client, signed_in_admin
from tests.fakes import FakeRedis
from tests.test_payments.conftest import make_job

Factory = async_sessionmaker[AsyncSession]


async def issue(factory: Factory, job: Job, amount: str = "1") -> CreatedInvoice:
    async with factory() as db:
        row = await db.get(Job, job.id)
        assert row is not None
        created = await InvoiceService(db).create(
            row,
            chain=Chain.ARC,
            items=[ItemRequest(InvoiceItemKind.SERVICE_FEE, amount, "USDC")],
            action="summarize",
            description=None,
        )
        row.status = JobStatus.AWAITING_PAYMENT
        await db.commit()
        return created


async def send(factory: Factory, to_address: str, amount: int, **kw: Any) -> str:
    async with factory() as db:
        transfer = await sim_state.record_transfer(
            db,
            chain=Chain.ARC,
            from_address="0x" + "22" * 20,
            to_address=to_address,
            to_ref="",
            token="USDC",
            amount=amount,
            external=True,
            **kw,
        )
        await db.commit()
        return transfer.tx_hash


# ── Simulated indexer ─────────────────────────────────────────────────────────


async def test_stream_stores_seen_then_sweep_finalizes(factory: Factory, db: AsyncSession) -> None:
    await platform_settings.set(db, SIM_CONFIRM_DELAY_SECONDS, 3600, reason="stay pending")
    job = await make_job(db)
    created = await issue(factory, job)
    tx_hash = await send(factory, created.target.address, 1_000_000, scenario="happy")
    indexer = SimulatedIndexer(Chain.ARC, factory)
    writer = DepositWriter(factory)

    assert await indexer.poll(writer) == 1
    assert await indexer.poll(writer) == 0, "the cursor moved past it"
    async with factory() as db2:
        deposit = await db2.scalar(select(ChainDeposit))
        cursor = await cursors.read(db2, indexer.name, "ARC")
    assert (deposit.tx_hash, deposit.confirmation) == (tx_hash, DepositConfirmation.SEEN)
    assert cursor is not None

    await platform_settings.set(db, SIM_CONFIRM_DELAY_SECONDS, 0, reason="confirm now")
    assert await indexer.sweep(writer) == 1

    async with factory() as db2:
        deposit = await db2.scalar(select(ChainDeposit))
    assert deposit.confirmation == DepositConfirmation.FINAL
    await match_deposit(deposit.id, factory=factory)
    async with factory() as db2:
        invoice = await db2.get(Invoice, created.invoice.id)
    assert invoice.status == InvoiceStatus.PAID


async def test_transfers_to_unwatched_addresses_are_ignored(
    factory: Factory, db: AsyncSession
) -> None:
    await send(factory, "0x" + "33" * 20, 5)
    indexer = SimulatedIndexer(Chain.ARC, factory)
    assert await indexer.sweep(DepositWriter(factory)) == 0


class _Flaky(ChainIndexer):
    name = "flaky"
    chain = Chain.ARC
    sweep_interval = 0.01

    def __init__(self) -> None:
        self.stream_runs = 0
        self.sweeps = 0

    async def stream(self, writer: DepositWriter, beat: Beat) -> None:
        self.stream_runs += 1
        raise RuntimeError("websocket dropped")

    async def sweep(self, writer: DepositWriter) -> int:
        self.sweeps += 1
        return 0


async def test_a_crash_restarts_only_that_task(factory: Factory, fake_redis: FakeRedis) -> None:
    flaky = _Flaky()
    runner = IndexerRunner([flaky], factory, backoff_base=0.01, backoff_max=0.02)
    stop = asyncio.Event()

    task = asyncio.create_task(runner.run(stop))
    await asyncio.sleep(0.2)
    stop.set()
    await task

    stream, sweep = runner.stats["flaky:stream"], runner.stats["flaky:sweep"]
    assert stream.crashes >= 2 and stream.starts == stream.crashes
    assert sweep.crashes == 0 and sweep.starts == 1, "the sweep loop kept running"
    assert flaky.sweeps >= 2
    assert await heartbeat.last_beat("flaky") is not None


async def test_a_stale_heartbeat_alerts_once(factory: Factory, db: AsyncSession) -> None:
    indexer = SimulatedIndexer(Chain.ARC, factory)
    long_ago = datetime.now(UTC) - timedelta(minutes=10)
    await heartbeat.beat(indexer.name, now=long_ago)

    assert await heartbeat.check(db, [indexer]) == [indexer.name]
    assert await heartbeat.check(db, [indexer]) == [], "once per outage"
    await db.commit()
    alerts = list(
        await db.scalars(
            select(OutboxEvent).where(OutboxEvent.event_type == "admin.notification_requested")
        )
    )
    assert [a.payload["event"] for a in alerts] == ["admin_indexer_stale"]
    assert sorted(alerts[0].payload["roles"]) == ["OPS", "SUPERADMIN"]

    await heartbeat.beat(indexer.name)
    assert await heartbeat.check(db, [indexer]) == []
    await heartbeat.beat(indexer.name, now=long_ago)
    assert await heartbeat.check(db, [indexer]) == [indexer.name], "a new outage alerts again"


# ── Capabilities v2 ───────────────────────────────────────────────────────────


def document(**action: Any) -> dict[str, Any]:
    base = {
        "command": "summarize",
        "description": "Summarize",
        "pricing": {"model": "FIXED", "amount": "2.50", "token": "USDC"},
        "accepted_payment": [{"chain": "SOLANA", "token": "USDC"}],
    }
    return {"schema_version": 2, "message": "I summarize.", "actions": [{**base, **action}]}


def test_a_valid_document_parses() -> None:
    caps = parse_capabilities(document())
    (action,) = caps.actions
    assert action.chains == {Chain.SOLANA} and action.pricing["amount"] == "2.50"


@pytest.mark.parametrize(
    ("doc", "message"),
    [
        ({"message": "old v1 text"}, "schema_version"),
        (document(funding={"required": True}), "funding"),
        (document(funding={"required": True, "max_principal": "0"}), "above 0"),
        (document(pricing={"model": "FIXED", "token": "USDC"}), "needs an amount"),
        (
            document(pricing={"model": "QUOTED", "amount": "1", "token": "USDC"}),
            "QUOTED",
        ),
        (document(accepted_payment=[]), "accepted_payment"),
        (document(pricing={"model": "FIXED", "amount": "2,50", "token": "USDC"}), "Invalid"),
        (document(accepted_payment=[{"chain": "DOGE", "token": "USDC"}]), "Invalid"),
    ],
)
def test_invalid_documents_are_refused(doc: dict[str, Any], message: str) -> None:
    with pytest.raises(CapabilitiesError, match=message):
        parse_capabilities(doc)


def test_accepted_chains_need_payout_addresses() -> None:
    caps = parse_capabilities(document())
    check_accepted_payment(caps, {Chain.SOLANA, Chain.ARC})
    with pytest.raises(CapabilitiesError, match="no payout address"):
        check_accepted_payment(caps, {Chain.ARC})


def test_price_range_spans_fixed_prices_and_flags_quoted() -> None:
    def row(pricing: dict[str, Any] | None) -> AgentAction:
        return AgentAction(name="x", description="x", pricing=pricing, is_active=True)

    actions = [
        row({"model": "FIXED", "amount": "2.5", "token": "USDC"}),
        row({"model": "FIXED", "amount": "0.5", "token": "USDC"}),
        row({"model": "QUOTED", "token": "USDC"}),
        row(None),
    ]
    assert price_range(actions) == {"min": "0.5", "max": "2.5", "token": "USDC", "quoted": True}
    assert price_range([row(None)]) is None


# ── Payment chain on the session ──────────────────────────────────────────────


async def test_payment_options_and_choice(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db)
    async with factory() as db2:
        session = await db2.get(Session, job.session_id)
        session.payment_chain = None
        await db2.commit()
        options = await payment_options(db2, session)
        assert options == {"chains": [], "actions": {"summarize": []}, "selected": None}, (
            "the agent has no payout address yet"
        )
        db2.add(
            AgentPayoutAddress(
                agent_id=job.agent_id,
                chain=Chain.ARC,
                token="USDC",
                address="0x52908400098527886E0F7030069857D2E4169EE7",
                readiness_status=ReadinessStatus.READY,
            )
        )
        await db2.commit()
        assert (await payment_options(db2, session))["chains"] == ["ARC"]
        with pytest.raises(ChainNotAcceptedError):
            await choose_payment_chain(db2, Outbound(db2), session, "SOLANA")
        assert await choose_payment_chain(db2, Outbound(db2), session, "arc") == "ARC"
        await db2.commit()

    await issue(factory, job)
    async with factory() as db2:
        session = await db2.get(Session, job.session_id)
        assert await choose_payment_chain(db2, Outbound(db2), session, "ARC") == "ARC"
        with pytest.raises(ChainNotAcceptedError):
            await choose_payment_chain(db2, Outbound(db2), session, "STELLAR")


async def test_the_chain_is_fixed_while_an_invoice_is_open(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    async with factory() as db2:
        for chain in (Chain.ARC, Chain.SOLANA):
            db2.add(
                AgentPayoutAddress(
                    agent_id=job.agent_id,
                    chain=chain,
                    token="USDC",
                    address=f"addr-{chain.value}",
                    readiness_status=ReadinessStatus.READY,
                )
            )
        action = await db2.scalar(select(AgentAction).where(AgentAction.agent_id == job.agent_id))
        action.accepted_payment = [
            {"chain": "ARC", "token": "USDC"},
            {"chain": "SOLANA", "token": "USDC"},
        ]
        await db2.commit()
    await issue(factory, job)
    async with factory() as db2:
        session = await db2.get(Session, job.session_id)
        with pytest.raises(InvalidPhaseError, match="invoice is open"):
            await choose_payment_chain(db2, Outbound(db2), session, "SOLANA")


# ── Routes ────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
async def paid_world(factory: Factory, db: AsyncSession) -> dict[str, Any]:
    """An invoice paid by one deposit, plus one orphan deposit."""
    await platform_settings.set(db, SIM_CONFIRM_DELAY_SECONDS, 0, reason="tests")
    job = await make_job(db)
    created = await issue(factory, job)
    tx_hash = await send(factory, created.target.address, 1_000_000)
    indexer = SimulatedIndexer(Chain.ARC, factory)
    await indexer.sweep(DepositWriter(factory))
    async with factory() as db2:
        deposit = await db2.scalar(select(ChainDeposit).where(ChainDeposit.tx_hash == tx_hash))
    await match_deposit(deposit.id, factory=factory)
    orphan_job = await make_job(db)
    other = await issue(factory, orphan_job)
    async with factory() as db2:  # make it unclaimable: too early for the invoice
        row = await db2.get(Invoice, other.invoice.id)
        row.created_at = datetime.now(UTC) + timedelta(hours=1)
        await db2.commit()
    orphan_hash = await send(factory, other.target.address, 7)
    await indexer.sweep(DepositWriter(factory))
    async with factory() as db2:
        orphan = await db2.scalar(select(ChainDeposit).where(ChainDeposit.tx_hash == orphan_hash))
    await match_deposit(orphan.id, factory=factory)
    return {"job": job, "invoice": created.invoice, "tx_hash": tx_hash, "orphan": orphan}


@pytest.mark.parametrize("role", list(AdminRole))
async def test_every_admin_reads_invoices_and_indexers(
    db: AsyncSession, paid_world: dict[str, Any], role: AdminRole
) -> None:
    _, headers = await signed_in_admin(db, "a@ops.io", role)
    async with admin_client(db) as client:
        by_hash = await client.get(
            "/api/admin/invoices", params={"q": paid_world["tx_hash"]}, headers=headers
        )
        detail = await client.get(
            f"/api/admin/invoices/{paid_world['invoice'].id}", headers=headers
        )
        indexers = await client.get("/api/admin/indexers", headers=headers)

    assert [i["invoiceId"] for i in by_hash.json()] == [str(paid_world["invoice"].id)]
    body = detail.json()
    assert body["status"] == "PAID" and len(body["deposits"]) == 1
    (ledger,) = body["ledger"]
    assert ledger["type"] == "INVOICE_PAYMENT"
    assert sum(int(e["amountBase"]) for e in ledger["entries"]) == 0
    assert {i["name"] for i in indexers.json()} == {
        "simulated-arc",
        "simulated-solana",
        "simulated-stellar",
    }


@pytest.mark.parametrize(
    ("role", "allowed"),
    [(AdminRole.SUPERADMIN, True), (AdminRole.FINANCE, True), (AdminRole.OPS, False)],
)
async def test_deposits_queue_and_fees_are_for_money_roles(
    db: AsyncSession, paid_world: dict[str, Any], role: AdminRole, allowed: bool
) -> None:
    _, headers = await signed_in_admin(db, "m@ops.io", role)
    async with admin_client(db) as client:
        queue = await client.get("/api/admin/deposits", headers=headers)
        fee = await client.put(
            "/api/admin/network-fees/ARC/USDC",
            json={"amountBase": "15000", "reason": "gas went up"},
            headers=headers,
        )
    if not allowed:
        assert (queue.status_code, fee.status_code) == (403, 403)
        return
    assert [d["id"] for d in queue.json()] == [str(paid_world["orphan"].id)]
    assert fee.json()["amountBase"] == "15000"


async def test_resolving_a_queued_deposit_is_audited(
    db: AsyncSession, paid_world: dict[str, Any]
) -> None:
    _, headers = await signed_in_admin(db, "f@ops.io", AdminRole.FINANCE)
    orphan_id = paid_world["orphan"].id
    async with admin_client(db) as client:
        resolved = await client.post(
            f"/api/admin/deposits/{orphan_id}/resolve",
            json={"note": "returned by hand"},
            headers=headers,
        )
        again = await client.post(
            f"/api/admin/deposits/{orphan_id}/resolve", json={"note": "x"}, headers=headers
        )
        queue = await client.get("/api/admin/deposits", headers=headers)

    assert resolved.status_code == 200 and again.status_code == 409
    assert queue.json() == []
    actions = [a.action for a in await db.scalars(select(AdminAuditLog))]
    assert "deposit.resolve" in actions


@pytest.fixture
async def user_client(
    factory: Factory, db: AsyncSession
) -> AsyncIterator[tuple[httpx.AsyncClient, Job]]:
    job = await make_job(db)
    buyer = await db.get(User, job.buyer_id)

    async def session_override() -> AsyncIterator[AsyncSession]:
        async with factory() as s:
            yield s

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_caller_user] = lambda: buyer
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        yield client, job


async def test_the_payment_hint_sweeps_and_matches(
    factory: Factory, db: AsyncSession, user_client: tuple[httpx.AsyncClient, Job]
) -> None:
    client, job = user_client
    await platform_settings.set(db, SIM_CONFIRM_DELAY_SECONDS, 0, reason="tests")
    created = await issue(factory, job)
    await send(factory, created.target.address, 1_000_000)

    before = await client.get(f"/api/invoices/{created.invoice.id}")
    assert before.json()["status"] == "PENDING"

    hinted = await client.post(
        f"/api/invoices/{created.invoice.id}/payment-hint", json={"txHash": "0xwhatever"}
    )

    body = hinted.json()
    assert body["status"] == "PAID" and body["deposits"][0]["matchStatus"] == "MATCHED"
    listed = await client.get(f"/api/sessions/{job.session_id}/invoices")
    assert [i["status"] for i in listed.json()] == ["PAID"]
    options = await client.get(f"/api/sessions/{job.session_id}/payment-options")
    assert options.json()["selected"] == "ARC"
    someone_else = await client.get(f"/api/invoices/{uuid.uuid4()}")
    assert someone_else.status_code == 404
    async with factory() as db2:
        assert (await db2.get(Invoice, created.invoice.id)).status == InvoiceStatus.PAID
        deposits = list(await db2.scalars(select(ChainDeposit)))
    assert [d.match_status for d in deposits] == [DepositMatchStatus.MATCHED]
