"""Phase 9: release on acceptance, refunds (D-40 order, holds, unclaimed), the network
fee sweep, dispute resolution, approvals and gas funding, on the simulated chain.

Amounts: a 10 USDC service fee, the default 5 % platform fee (P = 0.5) and a flat
network fee N = 0.01, so the agent gets S − P − N = 9.49 and FEES P + N = 0.51.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.admin import accounts
from app.admin.auth import AUD_ACCESS, AUD_STEP_UP, _encode, decode_token
from app.admin.deps import AdminForbiddenError
from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.core.platform_settings import (
    FEES_NETWORK_FEE_DRIFT_RATIO,
    SIM_FAILURE_RATE,
    WALLETS_GAS_LOW_THRESHOLD,
    platform_settings,
)
from app.indexers.base import DepositWriter
from app.indexers.simulated import SimulatedIndexer
from app.main import app
from app.models.admin import AdminAuditLog, AdminRole, AdminUser
from app.models.approvals import ApprovalKind, ApprovalRequest, ApprovalStatus
from app.models.disputes import Dispute, DisputeOutcome, DisputeReason, DisputeStatus
from app.models.invoices import Invoice, InvoiceItemKind, InvoiceStatus, RefundAddressSource
from app.models.jobs import CancelOutcome, Job, JobStatus
from app.models.ledger import LedgerAccount
from app.models.outbox import OutboxEvent
from app.models.payments import (
    AgentPayoutAddress,
    CustodyWallet,
    PlatformWallet,
    PlatformWalletPurpose,
    SimBalance,
)
from app.models.transfers import HOLD_PAYOUT_ADDRESS, Transfer, TransferKind, TransferStatus
from app.models.users import User
from app.models.wallets import EscrowWallet, EscrowWalletStatus
from app.notifications import delivery, inapp
from app.outbox.dispatcher import dispatch_pending
from app.payments import alerts, approvals, balances, platform_wallets
from app.payments.accounts import NETWORK_FEE_DUE_SUB_REF, unclaimed_sub_ref
from app.payments.approvals import ApprovalError
from app.payments.balances import find_drift, refresh_wallet
from app.payments.core.encoding import stellar_address
from app.payments.core.enums import Chain, TransferState
from app.payments.custody.service import bootstrap_platform
from app.payments.invoices import CreatedInvoice, InvoiceService, ItemRequest
from app.payments.network_fees import invalidate, set_network_fee
from app.payments.payout import add_address, check_readiness
from app.payments.providers.simulated import state
from app.payments.refunds import RefundService, process_held_refunds, sweep_network_fees
from app.payments.release import (
    ReleaseService,
    ResolutionError,
    plan_resolution,
    resolve_dispute,
)
from app.payments.transfer_engine import run_settlement
from app.sessions.disputes import DisputeService
from app.sessions.errors import InvalidPhaseError
from app.sessions.jobs import JobService
from app.sessions.outbound import Outbound
from tests.admin_helpers import admin_client, signed_in_admin
from tests.fakes import FakeRedis
from tests.test_payments.conftest import make_job
from tests.test_payments.test_transfers_and_wallets import funded_wallet

Factory = async_sessionmaker[AsyncSession]

PRICE, S = "10", 10_000_000
N = 10_000
P = 500_000
AGENT_ARC = "0x52908400098527886E0F7030069857D2E4169EE7"
REFUND_ARC = "0x" + "77" * 20
TREASURY_ARC = "0x" + "88" * 20
PAYERS = {Chain.ARC: "0x" + "11" * 20, Chain.STELLAR: stellar_address(b"\x11" * 32)}
SCALE = {Chain.ARC: 1, Chain.STELLAR: 10}  # USDC has 6 decimals on Arc, 7 on Stellar
GAS_FLOAT = {Chain.ARC: ("USDC", 50_000_000), Chain.STELLAR: ("XLM", 1_000_000_000)}
PASSWORD = "admin password 123"


@pytest.fixture(autouse=True)
def quiet(monkeypatch: pytest.MonkeyPatch, fake_redis: FakeRedis) -> list[tuple[str, str]]:
    """No broker and no real Redis in unit tests: record emails instead of queueing them."""

    async def _get_redis() -> FakeRedis:
        return fake_redis

    for module in (alerts, balances, platform_wallets):
        monkeypatch.setattr(module, "get_redis", _get_redis)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(delivery, "enqueue_email", lambda event, to, data: sent.append((event, to)))
    monkeypatch.setattr(delivery, "enqueue_push", lambda user_id, payload: None)

    async def _publish(user_id: Any, payload: dict[str, Any]) -> int:
        return 0

    monkeypatch.setattr(inapp, "publish", _publish)
    return sent


# ── Helpers ───────────────────────────────────────────────────────────────────


async def platform(factory: Factory, chain: Chain = Chain.ARC) -> None:
    """FEES and GAS wallets (GAS funded), and the chain's flat network fee."""
    async with factory() as db:
        wallets = await bootstrap_platform(db, chain)
        gas = next(w for w in wallets if w.purpose == PlatformWalletPurpose.GAS)
        custody = await db.get(CustodyWallet, gas.custody_wallet_id)
        assert custody is not None
        await state.fund(db, chain, custody.address, *GAS_FLOAT[chain])
        await set_network_fee(
            db, chain=chain, token="USDC", amount_base=N * SCALE[chain], by=None, reason="t"
        )
        await db.commit()
    await invalidate(chain, "USDC")


async def drain(factory: Factory, chain: Chain = Chain.ARC, rounds: int = 8) -> None:
    """Send, confirm, index and dispatch until things settle."""
    for _ in range(rounds):
        await run_settlement(factory=factory)
        await SimulatedIndexer(chain, factory).sweep(DepositWriter(factory))
        await dispatch_pending(session_factory=factory)


async def issue(factory: Factory, job: Job, chain: Chain) -> CreatedInvoice:
    async with factory() as db:
        row = await db.get(Job, job.id)
        assert row is not None
        created = await InvoiceService(db).create(
            row,
            chain=chain,
            items=[ItemRequest(InvoiceItemKind.SERVICE_FEE, PRICE, "USDC")],
            action="summarize",
            description=None,
        )
        row.status = JobStatus.AWAITING_PAYMENT
        await db.commit()
        return created


async def deposit(factory: Factory, created: CreatedInvoice, amount: int) -> None:
    """An outside payer sends `amount` to the invoice's deposit target (final at once)."""
    chain = created.invoice.chain
    async with factory() as db:
        sent = await state.record_transfer(
            db,
            chain=chain,
            from_address=PAYERS[chain],
            to_address=created.target.address,
            to_ref=created.target.to_ref or "",
            token="USDC",
            amount=amount,
            external=True,
        )
        await state.credit(db, chain, created.target.address, "USDC", amount)
        sent.status = TransferState.CONFIRMED
        sent.confirmed_at = datetime.now(UTC)
        await db.commit()
    await drain(factory, chain, rounds=2)


async def paid_job(
    factory: Factory,
    db: AsyncSession,
    *,
    chain: Chain = Chain.ARC,
    payout: str | None = AGENT_ARC,
    amount: int | None = None,
) -> tuple[Job, Invoice]:
    """A job whose invoice an outside payer paid: IN_PROGRESS, invoice PAID."""
    job = await make_job(db, price=PRICE, chain=chain.value)
    if payout is not None:
        async with factory() as s:
            await add_address(s, job.agent_id, chain=chain, address=payout)
            await s.commit()
    created = await issue(factory, job, chain)
    await deposit(factory, created, amount if amount is not None else S * SCALE[chain])
    invoice = await reload(factory, Invoice, created.invoice.id)
    assert invoice.status == InvoiceStatus.PAID
    return job, invoice


async def deliver(factory: Factory, job: Job) -> None:
    async with factory() as s:
        await JobService(s).deliver(job.id, {"message": "done"})
        await s.commit()


async def accept(factory: Factory, job: Job, *, automatic: bool = False) -> None:
    await deliver(factory, job)
    async with factory() as s:
        service = JobService(s)
        await (service.auto_accept(job.id) if automatic else service.accept(job.id))
        await s.commit()


async def reload(factory: Factory, model: type, row_id: object) -> Any:
    async with factory() as s:
        return await s.get(model, row_id)


async def transfers(factory: Factory, **where: Any) -> list[Transfer]:
    async with factory() as s:
        stmt = select(Transfer).order_by(Transfer.created_at)
        for key, value in where.items():
            stmt = stmt.where(getattr(Transfer, key) == value)
        return list(await s.scalars(stmt))


async def sim(factory: Factory, chain: Chain, address: str, token: str = "USDC") -> int:
    async with factory() as s:
        row = await s.get(SimBalance, (chain, address, token))
        return int(row.balance_base) if row else 0


async def fees_address(factory: Factory, chain: Chain = Chain.ARC) -> str:
    async with factory() as s:
        wallet = await s.scalar(
            select(PlatformWallet).where(
                PlatformWallet.chain == chain, PlatformWallet.purpose == PlatformWalletPurpose.FEES
            )
        )
        assert wallet is not None
        return wallet.custody_wallet.address


async def ledger(factory: Factory, address: str, sub_ref: str) -> int:
    async with factory() as s:
        row = await s.scalar(
            select(LedgerAccount).where(
                LedgerAccount.address == address, LedgerAccount.sub_ref == sub_ref
            )
        )
        return int(row.balance_base) if row else 0


async def escrow_status(factory: Factory, invoice: Invoice) -> EscrowWalletStatus:
    async with factory() as s:
        row = await s.get(Invoice, invoice.id)
        assert row is not None and row.deposit_target is not None
        escrow = await s.get(EscrowWallet, row.deposit_target.escrow_wallet_id)
        assert escrow is not None
        return escrow.status


async def poll_all(factory: Factory) -> None:
    """Every custody wallet's balances, one after another (SQLite has one writer)."""
    async with factory() as s:
        for wallet_id in list(await s.scalars(select(CustodyWallet.id))):
            await refresh_wallet(s, wallet_id)
        await s.commit()


async def no_drift(factory: Factory) -> None:
    await poll_all(factory)
    async with factory() as s:
        assert await find_drift(s) == []


async def outbox(factory: Factory, event_type: str) -> list[dict[str, Any]]:
    async with factory() as s:
        rows = await s.scalars(select(OutboxEvent).where(OutboxEvent.event_type == event_type))
        return [r.payload for r in rows]


async def notified(factory: Factory) -> list[str]:
    return [p["event"] for p in await outbox(factory, "notification.requested")]


async def admin(factory: Factory, email: str, role: AdminRole) -> AdminUser:
    async with factory() as s:
        row = await accounts.create_admin(
            s, email=email, password=PASSWORD, role=role, actor_id=None, via="cli"
        )
        await s.commit()
        return row


# ── Release on acceptance (D-23) ──────────────────────────────────────────────


@pytest.mark.parametrize("automatic", [False, True])
async def test_acceptance_pays_the_agent_and_the_platform(
    factory: Factory, db: AsyncSession, automatic: bool
) -> None:
    await platform(factory)
    job, invoice = await paid_job(factory, db)

    await accept(factory, job, automatic=automatic)
    await drain(factory)

    (release,) = await transfers(factory, kind=TransferKind.ESCROW_RELEASE)
    (fee,) = await transfers(factory, kind=TransferKind.PLATFORM_FEE)
    fees = await fees_address(factory)
    assert (release.status, int(release.amount_base)) == (TransferStatus.CONFIRMED, S - P - N)
    assert release.to_address == AGENT_ARC and release.gas_payer_custody_wallet_id is not None
    assert (fee.status, int(fee.amount_base)) == (TransferStatus.CONFIRMED, P + N)
    assert await sim(factory, Chain.ARC, AGENT_ARC) == S - P - N
    assert (
        await ledger(factory, fees, "platform_fee"),
        await ledger(factory, fees, "network_fee"),
    ) == (P, N)
    assert await ledger(factory, invoice.deposit_target.address, f"invoice:{invoice.id}") == 0
    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.DISBURSED
    assert (await reload(factory, Job, job.id)).status == JobStatus.SETTLED
    assert await escrow_status(factory, invoice) == EscrowWalletStatus.COOLDOWN
    assert "payout_sent" in await notified(factory)
    await no_drift(factory)


async def test_a_free_job_settles_on_acceptance(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db)
    async with factory() as s:
        await JobService(s).working(job.id)
        await s.commit()

    await accept(factory, job)
    await dispatch_pending(session_factory=factory)

    assert (await reload(factory, Job, job.id)).status == JobStatus.SETTLED


async def test_a_disputed_job_is_not_released(factory: Factory, db: AsyncSession) -> None:
    await platform(factory)
    job, _ = await paid_job(factory, db)
    await deliver(factory, job)
    async with factory() as s:
        await DisputeService(s).open(
            job.id, job.buyer_id, reason=DisputeReason.WRONG_RESULT, description="wrong"
        )
        assert await JobService(s).auto_accept(job.id) is None
        await s.commit()
    await drain(factory)

    assert await transfers(factory, kind=TransferKind.ESCROW_RELEASE) == []


async def test_a_payout_waits_for_a_ready_address(factory: Factory, db: AsyncSession) -> None:
    await platform(factory, Chain.STELLAR)
    agent_address = stellar_address(os.urandom(32))  # no account yet: NOT_READY
    job, invoice = await paid_job(factory, db, chain=Chain.STELLAR, payout=agent_address)

    await accept(factory, job)
    await drain(factory, Chain.STELLAR)

    (held,) = await transfers(factory, kind=TransferKind.ESCROW_RELEASE)
    assert (held.status, held.hold_reason, held.to_address) == (
        TransferStatus.HELD,
        HOLD_PAYOUT_ADDRESS,
        "",
    )
    assert "payout_held" in await notified(factory)
    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.RELEASING

    async with factory() as s:  # the owner opens the account and the trustline, then rechecks
        await state.fund(s, Chain.STELLAR, agent_address, "XLM", 20_000_000)
        await state.balance_row(s, Chain.STELLAR, agent_address, "USDC", create=True)
        payout = await s.scalar(
            select(AgentPayoutAddress).where(AgentPayoutAddress.address == agent_address)
        )
        assert payout is not None
        await check_readiness(s, payout)
        await s.commit()
    await drain(factory, Chain.STELLAR)

    sent = await reload(factory, Transfer, held.id)
    assert (sent.status, sent.to_address) == (TransferStatus.CONFIRMED, agent_address)
    assert await sim(factory, Chain.STELLAR, agent_address) == (S - P - N) * 10
    assert (await reload(factory, Job, job.id)).status == JobStatus.SETTLED


async def test_a_bounced_payout_is_held_and_never_paid_twice(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory, Chain.STELLAR)
    agent_address = stellar_address(os.urandom(32))
    async with factory() as s:
        await state.fund(s, Chain.STELLAR, agent_address, "XLM", 20_000_000)
        await state.balance_row(s, Chain.STELLAR, agent_address, "USDC", create=True)
        await s.commit()
    job, _ = await paid_job(factory, db, chain=Chain.STELLAR, payout=agent_address)
    async with factory() as s:  # the trustline is removed after the address was checked
        await s.execute(
            delete(SimBalance).where(
                SimBalance.address == agent_address, SimBalance.token == "USDC"
            )
        )
        await s.commit()

    await accept(factory, job)
    await drain(factory, Chain.STELLAR)

    (release,) = await transfers(factory, kind=TransferKind.ESCROW_RELEASE)
    assert (release.status, release.generation) == (TransferStatus.HELD, 1)
    payout = await reload(factory, AgentPayoutAddress, (await _payout_id(factory, agent_address)))
    assert payout.readiness_status.value == "NOT_READY"

    async with factory() as s:
        await state.balance_row(s, Chain.STELLAR, agent_address, "USDC", create=True)
        row = await s.get(AgentPayoutAddress, payout.id)
        assert row is not None
        await check_readiness(s, row)
        await s.commit()
    await drain(factory, Chain.STELLAR)

    assert (await reload(factory, Transfer, release.id)).status == TransferStatus.CONFIRMED
    assert await sim(factory, Chain.STELLAR, agent_address) == (S - P - N) * 10, "paid once"


async def _payout_id(factory: Factory, address: str) -> uuid.UUID:
    async with factory() as s:
        found = await s.scalar(
            select(AgentPayoutAddress.id).where(AgentPayoutAddress.address == address)
        )
        assert found is not None
        return found


async def test_a_failed_release_is_retried_without_paying_twice(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory)
    job, _ = await paid_job(factory, db)
    async with factory() as s:
        await platform_settings.set(s, SIM_FAILURE_RATE, 1.0, reason="t")

    await accept(factory, job)
    await drain(factory, rounds=3)
    (release,) = await transfers(factory, kind=TransferKind.ESCROW_RELEASE)
    assert release.generation >= 1 and release.status != TransferStatus.CONFIRMED

    async with factory() as s:
        await platform_settings.set(s, SIM_FAILURE_RATE, 0.0, reason="t")
        await s.execute(
            Transfer.__table__.update()
            .where(Transfer.id == release.id)
            .values(next_attempt_at=datetime.now(UTC))
        )
        await s.commit()
    for _ in range(4):
        async with factory() as s:  # skip the backoff
            await s.execute(
                Transfer.__table__.update()
                .where(Transfer.status == TransferStatus.PENDING)
                .values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
            )
            await s.commit()
        await drain(factory, rounds=1)

    assert (await reload(factory, Transfer, release.id)).status == TransferStatus.CONFIRMED
    assert await sim(factory, Chain.ARC, AGENT_ARC) == S - P - N
    await no_drift(factory)


# ── Refunds (D-40, D-44) ──────────────────────────────────────────────────────


async def test_a_refund_goes_to_the_platform_wallet_first(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory)
    job, invoice = await paid_job(factory, db)
    async with factory() as s:
        user = await s.get(User, job.buyer_id)
    wallet = await funded_wallet(factory, user, usdc=1_000_000)

    async with factory() as s:  # the agent misses its deadline
        await JobService(s).deadline_passed(job.id)
        await s.commit()
    await drain(factory)

    (refund,) = await transfers(factory, kind=TransferKind.REFUND)
    address = wallet.custody_wallet.address
    assert (refund.to_address, int(refund.amount_base)) == (address, S - N)
    assert refund.status == TransferStatus.CONFIRMED
    assert await sim(factory, Chain.ARC, address) == 1_000_000 + S - N
    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.REFUNDED
    escrow = invoice.deposit_target.address
    assert await ledger(factory, escrow, NETWORK_FEE_DUE_SUB_REF) == N
    assert await escrow_status(factory, invoice) == EscrowWalletStatus.COOLDOWN
    assert "refund_issued" in await notified(factory)

    assert await sweep_network_fees(factory=factory) == 1
    assert await sweep_network_fees(factory=factory) == 0, "nothing left to sweep"
    await drain(factory)
    fees = await fees_address(factory)
    assert await ledger(factory, escrow, NETWORK_FEE_DUE_SUB_REF) == 0
    assert await ledger(factory, fees, "network_fee") == N
    await no_drift(factory)


async def test_a_refund_goes_to_the_confirmed_address(factory: Factory, db: AsyncSession) -> None:
    await platform(factory)
    job, invoice = await paid_job(factory, db)
    async with factory() as s:
        row = await s.get(Invoice, invoice.id)
        assert row is not None
        row.refund_address = REFUND_ARC
        row.refund_address_source = RefundAddressSource.CONFIRMED
        await JobService(s).fail(job.id, "upstream down")
        await s.commit()
    await drain(factory)

    (refund,) = await transfers(factory, kind=TransferKind.REFUND)
    assert (refund.to_address, refund.status) == (REFUND_ARC, TransferStatus.CONFIRMED)
    assert await sim(factory, Chain.ARC, REFUND_ARC) == S - N


async def test_a_refund_with_nowhere_to_go_is_held_then_unclaimed_then_resolved(
    factory: Factory, db: AsyncSession, quiet: list[tuple[str, str]]
) -> None:
    await platform(factory)
    job, invoice = await paid_job(factory, db)
    async with factory() as s:
        await JobService(s).fail(job.id, "upstream down")
        await s.commit()
    await drain(factory)

    (held,) = await transfers(factory, kind=TransferKind.REFUND)
    row = await reload(factory, Invoice, invoice.id)
    assert held.status == TransferStatus.HELD and row.status == InvoiceStatus.REFUND_HELD
    assert row.refund_hold_until is not None and "refund_held" in await notified(factory)
    until = row.refund_hold_until.replace(tzinfo=UTC)

    assert await process_held_refunds(now=until - timedelta(hours=3), factory=factory) == {
        "resumed": 0,
        "reminded": 0,
        "unclaimed": 0,
    }
    reminded = await process_held_refunds(now=until - timedelta(hours=1), factory=factory)
    assert reminded["reminded"] == 1 and "refund_hold_ending" in await notified(factory)
    moved = await process_held_refunds(now=until + timedelta(minutes=1), factory=factory)
    assert moved["unclaimed"] == 1
    await drain(factory)

    (unclaimed,) = await transfers(factory, kind=TransferKind.REFUND_UNCLAIMED)
    fees = await fees_address(factory)
    assert (unclaimed.status, int(unclaimed.amount_base)) == (TransferStatus.CONFIRMED, S - N)
    assert (await reload(factory, Transfer, held.id)).status == TransferStatus.CANCELLED
    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.REFUND_UNCLAIMED
    assert await ledger(factory, fees, unclaimed_sub_ref(invoice.id)) == S - N
    assert await escrow_status(factory, invoice) == EscrowWalletStatus.COOLDOWN
    assert "refund_moved_to_support" in await notified(factory)

    finance = await admin(factory, "fin@ops.io", AdminRole.FINANCE)
    root = await admin(factory, "root@ops.io", AdminRole.SUPERADMIN)
    async with factory() as s:
        request = await approvals.request_approval(
            s,
            finance,
            ApprovalKind.REFUND_RESOLVED,
            {"invoice_id": str(invoice.id), "address": REFUND_ARC},
            reason="User wrote to support",
        )
        await s.commit()
    async with factory() as s:
        with pytest.raises(AdminForbiddenError):
            await approvals.approve(s, finance, request.id)
        approved = await approvals.approve(s, root, request.id)
        await s.commit()
    assert approved.status == ApprovalStatus.EXECUTING
    await drain(factory)
    assert ("admin_approval_requested", "root@ops.io") in quiet
    assert ("admin_approval_decided", "fin@ops.io") in quiet

    assert (await reload(factory, ApprovalRequest, request.id)).status == ApprovalStatus.EXECUTED
    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.REFUNDED
    assert await sim(factory, Chain.ARC, REFUND_ARC) == S - N
    assert await ledger(factory, fees, unclaimed_sub_ref(invoice.id)) == 0
    await no_drift(factory)


async def test_a_held_refund_goes_once_the_user_confirms_an_address(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory)
    job, invoice = await paid_job(factory, db)
    async with factory() as s:
        await JobService(s).fail(job.id, "upstream down")
        await s.commit()
    await drain(factory)

    async with factory() as s:
        row = await s.get(Invoice, invoice.id, with_for_update=True)
        assert row is not None
        row.refund_address = REFUND_ARC
        row.refund_address_source = RefundAddressSource.CONFIRMED
        await s.flush()
        assert await RefundService(s).resume(row) == 1
        await s.commit()
    await drain(factory)

    row = await reload(factory, Invoice, invoice.id)
    assert (row.status, row.refund_hold_until) == (InvoiceStatus.REFUNDED, None)
    assert await sim(factory, Chain.ARC, REFUND_ARC) == S - N


@pytest.mark.parametrize(
    ("outcome", "kinds"),
    [
        (CancelOutcome.REFUND_ALL, {TransferKind.REFUND: S - N}),
        (CancelOutcome.REFUND_SERVICE_FEE, {TransferKind.REFUND: S - N}),
        (None, {TransferKind.REFUND: S - N}),  # failed
        (
            CancelOutcome.NO_REFUND,
            {TransferKind.ESCROW_RELEASE: S - P - N, TransferKind.PLATFORM_FEE: P + N},
        ),
    ],
)
async def test_each_cancel_outcome_moves_the_right_amount(
    factory: Factory,
    db: AsyncSession,
    outcome: CancelOutcome | None,
    kinds: dict[TransferKind, int],
) -> None:
    await platform(factory)
    job, _ = await paid_job(factory, db)
    async with factory() as s:
        row = await s.get(Invoice, (await _invoice_id(factory, job)), with_for_update=True)
        assert row is not None
        row.refund_address = REFUND_ARC
        row.refund_address_source = RefundAddressSource.CONFIRMED
        await s.flush()
        await ReleaseService(s).refund_job(job.id, outcome)
        await s.commit()

    moved = {t.kind: int(t.amount_base) for t in await transfers(factory) if t.invoice_id}
    moved.pop(TransferKind.PAY_INVOICE, None)
    assert moved == kinds


async def _invoice_id(factory: Factory, job: Job) -> uuid.UUID:
    async with factory() as s:
        found = await s.scalar(select(Invoice.id).where(Invoice.job_id == job.id))
        assert found is not None
        return found


async def test_an_excess_payment_is_refunded_on_its_own(factory: Factory, db: AsyncSession) -> None:
    await platform(factory)
    job, invoice = await paid_job(factory, db, amount=S + 2_000_000)  # 12 for a 10 invoice
    async with factory() as s:
        row = await s.get(Invoice, invoice.id)
        assert row is not None
        row.refund_address = REFUND_ARC
        row.refund_address_source = RefundAddressSource.CONFIRMED
        await s.commit()
    await drain(factory)
    await accept(factory, job)
    await drain(factory)

    (refund,) = await transfers(factory, kind=TransferKind.REFUND)
    assert int(refund.amount_base) == 2_000_000 - N
    assert await sim(factory, Chain.ARC, AGENT_ARC) == S - P - N
    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.DISBURSED
    await no_drift(factory)


# ── Disputes (D-53) ───────────────────────────────────────────────────────────


async def disputed(factory: Factory, job: Job, *, review: bool = True) -> uuid.UUID:
    await deliver(factory, job)
    async with factory() as s:
        service = DisputeService(s)
        dispute = await service.open(
            job.id, job.buyer_id, reason=DisputeReason.POOR_QUALITY, description="meh"
        )
        if review:
            await service.start_review(dispute.id)
        await s.commit()
        return dispute.id


async def resolve(
    factory: Factory,
    dispute_id: uuid.UUID,
    who: AdminUser,
    outcome: DisputeOutcome,
    agent: str,
    user: str,
) -> Any:
    async with factory() as s:
        out = Outbound(s)
        dispute = await resolve_dispute(
            s, out, dispute_id, who, outcome=outcome, agent_amount=agent, user_amount=user, note="n"
        )
        await s.commit()
        return dispute


async def test_full_to_user_charges_no_platform_fee(factory: Factory, db: AsyncSession) -> None:
    await platform(factory)
    job, invoice = await paid_job(factory, db)
    async with factory() as s:
        user = await s.get(User, job.buyer_id)
    wallet = await funded_wallet(factory, user, usdc=0)
    dispute_id = await disputed(factory, job)
    finance = await admin(factory, "fin@ops.io", AdminRole.FINANCE)

    dispute = await resolve(factory, dispute_id, finance, DisputeOutcome.FULL_TO_USER, "0", PRICE)
    await drain(factory)

    fees = await fees_address(factory)
    assert (dispute.status, dispute.platform_fee_base) == (DisputeStatus.RESOLVED, 0)
    (refund,) = await transfers(factory, kind=TransferKind.DISPUTE_REFUND)
    assert int(refund.amount_base) == S - N and refund.status == TransferStatus.CONFIRMED
    assert await sim(factory, Chain.ARC, wallet.custody_wallet.address) == S - N
    assert (
        await ledger(factory, fees, "platform_fee"),
        await ledger(factory, fees, "network_fee"),
    ) == (0, N)
    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.REFUNDED
    assert (await reload(factory, Job, job.id)).status == JobStatus.RESOLVED
    assert (await notified(factory)).count("dispute_resolved") == 2
    await no_drift(factory)


async def test_a_split_charges_the_fee_on_the_agents_part_only(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory)
    job, invoice = await paid_job(factory, db)
    async with factory() as s:
        row = await s.get(Invoice, invoice.id)
        assert row is not None
        row.refund_address = REFUND_ARC
        row.refund_address_source = RefundAddressSource.CONFIRMED
        await s.commit()
    dispute_id = await disputed(factory, job)
    root = await admin(factory, "root@ops.io", AdminRole.SUPERADMIN)
    async with factory() as s:  # the console's preview: nothing moves
        dispute_row = await s.get(Dispute, dispute_id)
        assert dispute_row is not None
        preview = (
            await plan_resolution(
                s,
                Outbound(s),
                dispute_row,
                outcome=DisputeOutcome.SPLIT,
                agent_amount="6",
                user_amount="4",
            )
        ).serialize()
        await s.rollback()

    dispute = await resolve(factory, dispute_id, root, DisputeOutcome.SPLIT, "6", "4")
    await drain(factory)

    fee = 300_000  # 5 % of the agent's 6
    assert (preview["agentReceivesBase"], preview["userReceivesBase"]) == (
        str(6_000_000 - fee - N),
        str(4_000_000 - N),
    ), "the preview is what resolution pays"
    assert preview["platformFeeBase"] == str(fee)
    fees = await fees_address(factory)
    assert dispute.platform_fee_base == fee
    assert await sim(factory, Chain.ARC, AGENT_ARC) == 6_000_000 - fee - N
    assert await sim(factory, Chain.ARC, REFUND_ARC) == 4_000_000 - N
    assert (
        await ledger(factory, fees, "platform_fee"),
        await ledger(factory, fees, "network_fee"),
    ) == (fee, 2 * N)
    assert await ledger(factory, invoice.deposit_target.address, f"invoice:{invoice.id}") == 0
    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.DISBURSED
    await no_drift(factory)


async def test_resolution_is_checked(factory: Factory, db: AsyncSession) -> None:
    await platform(factory)
    job, _ = await paid_job(factory, db)
    dispute_id = await disputed(factory, job, review=False)
    ops = await admin(factory, "ops@ops.io", AdminRole.OPS)
    finance = await admin(factory, "fin@ops.io", AdminRole.FINANCE)

    with pytest.raises(AdminForbiddenError):
        await resolve(factory, dispute_id, ops, DisputeOutcome.SPLIT, "5", "5")
    with pytest.raises(InvalidPhaseError):
        await resolve(factory, dispute_id, finance, DisputeOutcome.SPLIT, "5", "5")
    async with factory() as s:
        await DisputeService(s).start_review(dispute_id)
        await s.commit()
    for agent, user, outcome, code in [
        ("5", "4", DisputeOutcome.SPLIT, "AMOUNTS_MISMATCH"),
        ("10", "0", DisputeOutcome.SPLIT, "OUTCOME_MISMATCH"),
        ("0.01", "9.99", DisputeOutcome.SPLIT, "LEG_TOO_SMALL"),
    ]:
        with pytest.raises(ResolutionError) as caught:
            await resolve(factory, dispute_id, finance, outcome, agent, user)
        assert caught.value.code == code
    assert await transfers(factory, kind=TransferKind.DISPUTE_RELEASE) == []


# ── Approvals, treasury, gas funding (D-60) ───────────────────────────────────


async def revenue(factory: Factory, db: AsyncSession) -> None:
    """FEES earns P + N from one accepted job."""
    await platform(factory)
    job, _ = await paid_job(factory, db)
    await accept(factory, job)
    await drain(factory)


async def test_fee_withdrawals_need_four_eyes_and_an_allowlisted_address(
    factory: Factory, db: AsyncSession
) -> None:
    await revenue(factory, db)
    finance = await admin(factory, "fin@ops.io", AdminRole.FINANCE)
    root = await admin(factory, "root@ops.io", AdminRole.SUPERADMIN)
    other = await admin(factory, "root2@ops.io", AdminRole.SUPERADMIN)

    async with factory() as s:
        with pytest.raises(AdminForbiddenError):
            await approvals.add_treasury(
                s, finance, chain=Chain.ARC, token="USDC", address=TREASURY_ARC, label="T"
            )
        treasury = await approvals.add_treasury(
            s, root, chain=Chain.ARC, token="USDC", address=TREASURY_ARC, label="Treasury"
        )
        retired = await approvals.add_treasury(
            s, root, chain=Chain.ARC, token="USDC", address="0x" + "99" * 20, label="Old"
        )
        await approvals.deactivate_treasury(s, root, retired.id)
        await s.commit()

    async def ask(who: AdminUser, **payload: Any) -> ApprovalRequest:
        async with factory() as s:
            row = await approvals.request_approval(
                s, who, ApprovalKind.FEE_WITHDRAWAL, payload, reason="monthly"
            )
            await s.commit()
            return row

    for payload, code in [
        ({"treasury_address_id": str(uuid.uuid4()), "amount": "0.1"}, "TREASURY_NOT_ALLOWED"),
        ({"treasury_address_id": str(retired.id), "amount": "0.1"}, "TREASURY_NOT_ALLOWED"),
        (
            {
                "treasury_address_id": str(treasury.id),
                "amount": "0.1",
                "sub_account": unclaimed_sub_ref(uuid.uuid4()),
            },
            "NOT_REVENUE",
        ),
        ({"treasury_address_id": str(treasury.id), "amount": "0.6"}, "INSUFFICIENT_FUNDS"),
    ]:
        with pytest.raises(ApprovalError) as caught:
            await ask(finance, **payload)
        assert caught.value.code == code

    own = await ask(root, treasury_address_id=str(treasury.id), amount="0.2")
    async with factory() as s:
        with pytest.raises(ApprovalError) as caught:
            await approvals.approve(s, root, own.id)
        assert caught.value.code == "SAME_ADMIN"
    async with factory() as s:  # the database refuses it too
        row = await s.get(ApprovalRequest, own.id)
        assert row is not None
        row.approved_by = root.id
        with pytest.raises(IntegrityError):
            await s.commit()

    request = await ask(finance, treasury_address_id=str(treasury.id), amount="0.5")
    async with factory() as s:
        await approvals.approve(s, other, request.id)
        await s.commit()
    await drain(factory)

    assert (await reload(factory, ApprovalRequest, request.id)).status == ApprovalStatus.EXECUTED
    assert await sim(factory, Chain.ARC, TREASURY_ARC) == P
    assert await ledger(factory, await fees_address(factory), "platform_fee") == 0
    await no_drift(factory)


async def test_a_ledger_adjustment_is_booked_on_approval(
    factory: Factory, db: AsyncSession
) -> None:
    await revenue(factory, db)
    finance = await admin(factory, "fin@ops.io", AdminRole.FINANCE)
    root = await admin(factory, "root@ops.io", AdminRole.SUPERADMIN)
    fees = await fees_address(factory)
    async with factory() as s:
        ids = {
            row.sub_ref: row.id
            for row in await s.scalars(select(LedgerAccount).where(LedgerAccount.address == fees))
        }
    entries = [
        {"account_id": str(ids["platform_fee"]), "amount_base": "-100"},
        {"account_id": str(ids["network_fee"]), "amount_base": "100"},
    ]
    async with factory() as s:
        with pytest.raises(ApprovalError):
            await approvals.request_approval(
                s,
                finance,
                ApprovalKind.LEDGER_ADJUSTMENT,
                {"chain": "ARC", "token": "USDC", "postings": entries[:1]},
                reason="x",
            )
        row = await approvals.request_approval(
            s,
            finance,
            ApprovalKind.LEDGER_ADJUSTMENT,
            {"chain": "ARC", "token": "USDC", "postings": entries, "memo": "reclass"},
            reason="reclass",
        )
        await approvals.approve(s, root, row.id)
        await s.commit()

    assert (await reload(factory, ApprovalRequest, row.id)).status == ApprovalStatus.EXECUTED
    assert await ledger(factory, fees, "network_fee") == N + 100


async def test_gas_funding_and_money_alerts(factory: Factory, db: AsyncSession) -> None:
    await revenue(factory, db)
    finance = await admin(factory, "fin@ops.io", AdminRole.FINANCE)
    async with factory() as s:
        gas_wallet = await s.scalar(
            select(PlatformWallet).where(PlatformWallet.purpose == PlatformWalletPurpose.GAS)
        )
        assert gas_wallet is not None
        gas_address = gas_wallet.custody_wallet.address
        before = await sim(factory, Chain.ARC, gas_address)
        with pytest.raises(ApprovalError):
            await approvals.fund_gas(s, finance, chain=Chain.ARC, amount="1")
        transfer = await approvals.fund_gas(s, finance, chain=Chain.ARC, amount="0.005")
        assert transfer.gas_payer_custody_wallet_id is None, "FEES pays its own gas here"
        await s.commit()
    await drain(factory)
    assert await sim(factory, Chain.ARC, gas_address) == before + 5_000

    async with factory() as s:
        await platform_settings.set(s, WALLETS_GAS_LOW_THRESHOLD, {"ARC": str(10**12)}, reason="t")
        await platform_settings.set(s, FEES_NETWORK_FEE_DRIFT_RATIO, 1000.0, reason="t")
    await poll_all(factory)
    async with factory() as s:
        first = await alerts.run_alerts(s)
        again = await alerts.run_alerts(s)
        await s.commit()
    assert (first["low_gas"], first["fee_drift"], first["residue"]) == (1, 1, 0)
    assert (again["low_gas"], again["fee_drift"]) == (0, 0), "once per occurrence"
    report = await _report(factory)
    assert report["fees"]["availableBase"]["platform_fee"] == str(P)


async def _report(factory: Factory) -> dict[str, Any]:
    async with factory() as s:
        (arc,) = [r for r in await alerts.fee_report(s) if r["chain"] == "ARC"]
        return arc


async def test_an_invoice_releasing_too_long_is_alerted(factory: Factory, db: AsyncSession) -> None:
    await platform(factory)
    job, _ = await paid_job(factory, db, payout=None)  # no payout address: the release waits
    await accept(factory, job)
    await dispatch_pending(session_factory=factory)

    async with factory() as s:
        early = await alerts.releasing_too_long(s, datetime.now(UTC))
        late = await alerts.releasing_too_long(s, datetime.now(UTC) + timedelta(hours=7))
        await s.commit()
    assert (early, late) == (0, 1)


# ── Over HTTP ─────────────────────────────────────────────────────────────────


def step_up(admin_row: AdminUser, headers: dict[str, str]) -> dict[str, str]:
    """A step-up token for this admin's session (TOTP itself is tested in test_admin_auth)."""
    access = headers["Authorization"].removeprefix("Bearer ")
    claims = decode_token(access, AUD_ACCESS)
    token = _encode({"sub": str(admin_row.id), "sid": str(claims.session_id)}, AUD_STEP_UP, 300)
    return {**headers, "X-Admin-Step-Up": token}


async def test_admin_money_routes(factory: Factory, db: AsyncSession) -> None:
    await revenue(factory, db)
    job, _ = await paid_job(factory, db)
    dispute_id = await disputed(factory, job)
    _, ops = await signed_in_admin(db, "ops@ops.io", AdminRole.OPS)
    _, fin = await signed_in_admin(db, "fin@ops.io", AdminRole.FINANCE)
    root, root_headers = await signed_in_admin(db, "root@ops.io", AdminRole.SUPERADMIN)
    await db.commit()

    try:
        async with admin_client(db) as http:
            body = {"outcome": "SPLIT", "agentAmount": "6", "userAmount": "4", "note": "n"}
            denied = await http.post(
                f"/api/admin/disputes/{dispute_id}/resolve", json=body, headers=ops
            )
            resolved = await http.post(
                f"/api/admin/disputes/{dispute_id}/resolve", json=body, headers=fin
            )
            treasury_denied = await http.post(
                "/api/admin/treasury-addresses",
                json={"chain": "ARC", "address": TREASURY_ARC},
                headers=fin,
            )
            treasury = await http.post(
                "/api/admin/treasury-addresses",
                json={"chain": "ARC", "address": TREASURY_ARC, "label": "Main"},
                headers=root_headers,
            )
            asked = await http.post(
                "/api/admin/approvals",
                json={
                    "kind": "FEE_WITHDRAWAL",
                    "payload": {"treasury_address_id": treasury.json()["id"], "amount": "0.1"},
                    "reason": "monthly",
                },
                headers=fin,
            )
            approval_id = asked.json()["id"]
            no_step_up = await http.post(
                f"/api/admin/approvals/{approval_id}/approve", headers=root_headers
            )
            approved = await http.post(
                f"/api/admin/approvals/{approval_id}/approve",
                headers=step_up(root, root_headers),
            )
            reads = [
                await http.get(path, headers=ops)
                for path in (
                    "/api/admin/approvals",
                    "/api/admin/treasury-addresses",
                    "/api/admin/refunds?state=HELD",
                    "/api/admin/refunds?state=UNCLAIMED",
                    "/api/admin/fees/report",
                )
            ]
            gas_denied = await http.post(
                "/api/admin/gas-funding",
                json={"chain": "ARC", "amount": "0.001", "reason": "top up"},
                headers=ops,
            )
    finally:
        app.dependency_overrides.clear()

    assert (denied.status_code, resolved.status_code) == (403, 200), resolved.text
    assert resolved.json()["status"] == "RESOLVED"
    assert (treasury_denied.status_code, treasury.status_code) == (403, 201)
    assert asked.status_code == 201, asked.text
    assert (no_step_up.status_code, approved.status_code) == (403, 200), approved.text
    assert approved.json()["status"] == "EXECUTING"
    assert [r.status_code for r in reads] == [200] * 5
    assert gas_denied.status_code == 403
    async with factory() as s:
        actions = set(await s.scalars(select(AdminAuditLog.action)))
    assert {"dispute.resolve", "treasury.add", "approval.request", "approval.approve"} <= actions


async def test_confirming_an_address_sends_a_held_refund(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory)
    job, invoice = await paid_job(factory, db)
    async with factory() as s:
        await JobService(s).fail(job.id, "upstream down")
        await s.commit()
    await drain(factory)

    async def session_override() -> AsyncIterator[AsyncSession]:
        async with factory() as s:
            yield s

    async def caller() -> User:
        async with factory() as s:
            user = await s.get(User, job.buyer_id)
            assert user is not None
            return user

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_caller_user] = caller
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as http:
            put = await http.put(
                f"/api/invoices/{invoice.id}/refund-address", json={"address": REFUND_ARC}
            )
    finally:
        app.dependency_overrides.clear()
    await drain(factory)

    assert put.status_code == 200, put.text
    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.REFUNDED
    assert await sim(factory, Chain.ARC, REFUND_ARC) == S - N
