"""Ledger, invoices and the matcher (Phase 7), on the simulated chain in LOCAL mode.

The matcher cases are the entry 09 list: an old transfer on a reused pooled
address never confirms a newer invoice; split payments add up; overpayment is
PAID plus an excess refund; a late payment is LATE plus a refund; the same
transfer reported twice is stored once.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.platform_settings import (
    DEPOSIT_DUST_THRESHOLD,
    INVOICE_MIN_AMOUNT,
    INVOICES_PARTIAL_EXTENSION_MINUTES,
    platform_settings,
)
from app.indexers import sink
from app.indexers.sink import ObservedDeposit
from app.models.deposits import ChainDeposit, DepositConfirmation, DepositMatchStatus, DepositSource
from app.models.invoices import Invoice, InvoiceItemKind, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.ledger import (
    LedgerAccount,
    LedgerAccountKind,
    LedgerEntry,
    LedgerTransaction,
    LedgerTxStatus,
    LedgerTxType,
)
from app.models.network_fees import NetworkFeeHistory
from app.models.outbox import OutboxEvent
from app.models.sessions import MessageDirection, SessionMessage
from app.models.wallets import EscrowWallet, EscrowWalletStatus
from app.outbox.dispatcher import dispatch_pending
from app.payments.core.enums import Chain
from app.payments.core.escrow import release_cooldowns
from app.payments.custody.service import bootstrap_escrow
from app.payments.invoices import CreatedInvoice, InvoiceError, InvoiceService, ItemRequest
from app.payments.ledger import LedgerError, LedgerService, Posting, account, recompute_balances
from app.payments.matcher import attach_orphan, aware, expire_due, match_deposit, match_pending
from app.payments.network_fees import (
    NetworkFeeError,
    chains_with_network_fee,
    invalidate,
    network_fee_base,
    set_network_fee,
)
from app.payments.payout import buyable_chains
from app.sessions.outbound import Outbound
from tests.test_payments.conftest import make_job

Factory = async_sessionmaker[AsyncSession]
PAYER = "0x" + "11" * 20


async def issue(
    factory: Factory, job: Job, amount: str = "1", chain: Chain = Chain.ARC
) -> CreatedInvoice:
    async with factory() as db:
        job = await db.get(Job, job.id)
        assert job is not None
        created = await InvoiceService(db).create(
            job,
            chain=chain,
            items=[ItemRequest(InvoiceItemKind.SERVICE_FEE, amount, "USDC")],
            action="summarize",
            description="Summary",
        )
        job.status = JobStatus.AWAITING_PAYMENT
        await db.commit()
        return created


async def pay(
    factory: Factory,
    created: CreatedInvoice,
    amount_base: int,
    *,
    block_time: datetime | None = None,
    confirmation: DepositConfirmation = DepositConfirmation.FINAL,
    tx_hash: str | None = None,
    to_ref: str | None = None,
) -> uuid.UUID:
    """Store a deposit to the invoice's target (as the indexer would) and match it."""
    observed = ObservedDeposit(
        chain=created.invoice.chain,
        token="USDC",
        tx_hash=tx_hash or f"0x{uuid.uuid4().hex}",
        event_index=0,
        to_address=created.target.address,
        to_ref=to_ref if to_ref is not None else (created.target.to_ref or None),
        from_address=PAYER,
        amount_base=amount_base,
        block_time=block_time or datetime.now(UTC),
        source=DepositSource.SIMULATED,
        confirmation=confirmation,
    )
    async with factory() as db:
        result = await sink.put(db, observed)
        await db.commit()
    await match_deposit(result.deposit_id, factory=factory)
    return result.deposit_id


async def reload(factory: Factory, model: type, row_id: uuid.UUID) -> object:
    async with factory() as db:
        return await db.get(model, row_id)


async def event_types(factory: Factory) -> list[str]:
    async with factory() as db:
        rows = await db.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at))
        return [
            f"{r.event_type}:{r.payload.get('event') or r.payload.get('reason') or ''}"
            for r in rows
        ]


async def refunds(factory: Factory) -> list[tuple[str, str]]:
    async with factory() as db:
        rows = await db.scalars(
            select(OutboxEvent).where(OutboxEvent.event_type == "refund.requested")
        )
        return [(r.payload["reason"], r.payload["amount_base"]) for r in rows]


async def ledger_sums_to_zero(factory: Factory) -> None:
    async with factory() as db:
        rows = (
            await db.execute(
                select(LedgerEntry.transaction_id, func.sum(LedgerEntry.amount_base)).group_by(
                    LedgerEntry.transaction_id
                )
            )
        ).all()
    assert rows and all(int(total) == 0 for _, total in rows)


# ── Ledger ────────────────────────────────────────────────────────────────────


async def test_ledger_posts_balanced_transactions_once(db: AsyncSession) -> None:
    a = await account(
        db, chain=Chain.ARC, token="USDC", address="A", kind=LedgerAccountKind.EXTERNAL
    )
    b = await account(
        db,
        chain=Chain.ARC,
        token="USDC",
        address="B",
        sub_ref="x",
        kind=LedgerAccountKind.CUSTODIAL,
    )
    again = await account(
        db, chain=Chain.ARC, token="USDC", address="A", kind=LedgerAccountKind.EXTERNAL
    )
    assert again.id == a.id, "accounts are created on first sight"
    ledger = LedgerService(db)

    tx = await ledger.post(
        LedgerTxType.DEPOSIT,
        chain=Chain.ARC,
        token="USDC",
        postings=[Posting(a, -5), Posting(b, 5)],
        idempotency_key="k",
    )
    same = await ledger.post(
        LedgerTxType.DEPOSIT,
        chain=Chain.ARC,
        token="USDC",
        postings=[Posting(a, -5), Posting(b, 5)],
        idempotency_key="k",
    )

    assert same.id == tx.id
    assert await ledger.balance(b.id) == 5
    await db.refresh(b)
    assert int(b.balance_base) == 5
    assert await ledger.set_status(tx.id, LedgerTxStatus.REVERSED)
    await db.refresh(b)
    assert int(b.balance_base) == 0


async def test_ledger_refuses_unbalanced_and_cross_chain_postings(db: AsyncSession) -> None:
    a = await account(
        db, chain=Chain.ARC, token="USDC", address="A", kind=LedgerAccountKind.EXTERNAL
    )
    b = await account(
        db, chain=Chain.ARC, token="USDC", address="B", kind=LedgerAccountKind.CUSTODIAL
    )
    s = await account(
        db, chain=Chain.SOLANA, token="USDC", address="S", kind=LedgerAccountKind.CUSTODIAL
    )
    ledger = LedgerService(db)
    with pytest.raises(LedgerError, match="sum to zero"):
        await ledger.post(
            LedgerTxType.DEPOSIT,
            chain=Chain.ARC,
            token="USDC",
            postings=[Posting(a, -5), Posting(b, 4)],
            idempotency_key="u",
        )
    with pytest.raises(LedgerError, match="SOLANA"):
        await ledger.post(
            LedgerTxType.DEPOSIT,
            chain=Chain.ARC,
            token="USDC",
            postings=[Posting(a, -5), Posting(s, 5)],
            idempotency_key="c",
        )


async def test_recompute_finds_and_fixes_drift(db: AsyncSession) -> None:
    a = await account(
        db, chain=Chain.ARC, token="USDC", address="A", kind=LedgerAccountKind.EXTERNAL
    )
    b = await account(
        db, chain=Chain.ARC, token="USDC", address="B", kind=LedgerAccountKind.CUSTODIAL
    )
    await LedgerService(db).post(
        LedgerTxType.DEPOSIT,
        chain=Chain.ARC,
        token="USDC",
        postings=[Posting(a, -7), Posting(b, 7)],
        idempotency_key="d",
    )
    b.balance_base = Decimal(999)
    await db.flush()

    (drift,) = await recompute_balances(db)

    assert (drift.cached, drift.actual) == (999, 7)
    assert await recompute_balances(db) == []


# ── Invoices ──────────────────────────────────────────────────────────────────


async def test_invoice_snapshots_fees_and_allocates_escrow(
    factory: Factory, db: AsyncSession
) -> None:
    await set_network_fee(
        db, chain=Chain.ARC, token="USDC", amount_base=20_000, by=None, reason="t"
    )
    await db.commit()
    job = await make_job(db)

    created = await issue(factory, job, "2.5")

    invoice = created.invoice
    (item,) = invoice.items
    assert (int(invoice.total_base), invoice.status) == (2_500_000, InvoiceStatus.PENDING)
    assert (item.fee_rate_bps, int(item.platform_fee_base), int(item.network_fee_base)) == (
        500,
        125_000,
        20_000,
    )
    assert invoice.deposit_target is not None
    assert invoice.deposit_target.address == created.target.address
    escrow = await reload(factory, EscrowWallet, created.target.escrow_wallet_id)
    assert escrow.status == EscrowWalletStatus.LOCKED and escrow.locked_invoice_id == invoice.id
    assert "invoice.created:" in await event_types(factory)
    assert "notification.requested:invoice_generated" in await event_types(factory)


@pytest.mark.parametrize(
    ("items", "code"),
    [
        ([ItemRequest(InvoiceItemKind.PRINCIPAL, "1", "USDC")], "FUNDING_NOT_SUPPORTED"),
        ([ItemRequest(InvoiceItemKind.SERVICE_FEE, "1", "EURC")], "TOKEN_NOT_ACCEPTED"),
        ([ItemRequest(InvoiceItemKind.SERVICE_FEE, "1.0000001", "USDC")], "INVALID_AMOUNT"),
        ([ItemRequest(InvoiceItemKind.SERVICE_FEE, "0", "USDC")], "INVALID_AMOUNT"),
    ],
)
async def test_bad_items_are_refused(db: AsyncSession, items: list[ItemRequest], code: str) -> None:
    job = await make_job(db)
    with pytest.raises(InvoiceError) as caught:
        await InvoiceService(db).create(
            job, chain=Chain.ARC, items=items, action=None, description=None
        )
    assert caught.value.code == code


async def test_minimum_amount_and_network_fee_rules(db: AsyncSession) -> None:
    await platform_settings.set(db, INVOICE_MIN_AMOUNT, {"ARC": {"USDC": "1000000"}}, reason="t")
    job = await make_job(db)
    with pytest.raises(InvoiceError) as caught:
        await InvoiceService(db).create(
            job,
            chain=Chain.ARC,
            items=[ItemRequest(InvoiceItemKind.SERVICE_FEE, "0.5", "USDC")],
            action=None,
            description=None,
        )
    assert caught.value.code == "AMOUNT_TOO_SMALL"

    with pytest.raises(NetworkFeeError, match="greater than"):
        await set_network_fee(
            db, chain=Chain.ARC, token="USDC", amount_base=1_000_000, by=None, reason="too big"
        )
    fee = await set_network_fee(
        db, chain=Chain.ARC, token="USDC", amount_base=10_000, by=None, reason="ok"
    )
    await set_network_fee(
        db, chain=Chain.ARC, token="USDC", amount_base=12_000, by=None, reason="up"
    )
    await db.commit()

    assert await network_fee_base(db, Chain.ARC, "USDC") == 12_000
    history = list(
        await db.scalars(
            select(NetworkFeeHistory).where(NetworkFeeHistory.network_fee_id == fee.id)
        )
    )
    # 0: the fixture opens every chain with a zero fee
    assert [int(h.new_amount_base) for h in history] == [0, 10_000, 12_000]


async def test_no_invoice_and_no_offer_on_a_chain_without_a_network_fee(db: AsyncSession) -> None:
    await set_network_fee(
        db, chain=Chain.ARC, token="USDC", amount_base=0, is_active=False, by=None, reason="off"
    )
    await db.commit()
    await invalidate(Chain.ARC, "USDC")
    job = await make_job(db)

    assert await network_fee_base(db, Chain.ARC, "USDC") is None
    assert Chain.ARC not in await chains_with_network_fee(db)
    assert await buyable_chains(db, job.agent_id) == []
    with pytest.raises(InvoiceError) as caught:
        await InvoiceService(db).create(
            job,
            chain=Chain.ARC,
            items=[ItemRequest(InvoiceItemKind.SERVICE_FEE, "1", "USDC")],
            action=None,
            description=None,
        )
    assert caught.value.code == "NETWORK_FEE_NOT_SET"


# ── Matcher (entry 09) ────────────────────────────────────────────────────────


async def test_exact_payment_pays_the_invoice_and_starts_the_job(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    created = await issue(factory, job)

    await pay(factory, created, 1_000_000)

    invoice = await reload(factory, Invoice, created.invoice.id)
    assert (invoice.status, int(invoice.received_base)) == (InvoiceStatus.PAID, 1_000_000)
    assert invoice.paid_at is not None and invoice.detected_at is not None
    assert (await reload(factory, Job, job.id)).status == JobStatus.IN_PROGRESS
    assert "invoice.paid:" in await event_types(factory)
    await ledger_sums_to_zero(factory)
    async with factory() as db2:
        escrow = await db2.scalar(
            select(LedgerAccount).where(LedgerAccount.sub_ref == f"invoice:{invoice.id}")
        )
        tx = await db2.scalar(select(LedgerTransaction))
    assert int(escrow.balance_base) == 1_000_000
    assert (tx.type, tx.status, tx.invoice_id) == (
        LedgerTxType.INVOICE_PAYMENT,
        LedgerTxStatus.CONFIRMED,
        invoice.id,
    )


async def test_a_split_payment_adds_up_to_paid(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db)
    created = await issue(factory, job)

    await pay(factory, created, 400_000)
    partial = await reload(factory, Invoice, created.invoice.id)
    assert partial.status == InvoiceStatus.PARTIALLY_PAID
    assert (await reload(factory, Job, job.id)).status == JobStatus.AWAITING_PAYMENT
    assert "notification.requested:invoice_partially_paid" in await event_types(factory)

    await pay(factory, created, 600_000)

    assert (await reload(factory, Invoice, created.invoice.id)).status == InvoiceStatus.PAID
    assert await refunds(factory) == []


async def test_an_overpayment_is_paid_plus_an_excess_refund(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    created = await issue(factory, job)

    await pay(factory, created, 1_250_000)
    after = await pay(factory, created, 300_000)  # the invoice is already paid

    assert (await reload(factory, Invoice, created.invoice.id)).status == InvoiceStatus.PAID
    assert (await reload(factory, ChainDeposit, after)).match_status == DepositMatchStatus.EXCESS
    assert sorted(await refunds(factory)) == [("EXCESS", "250000"), ("EXCESS", "300000")]
    await ledger_sums_to_zero(factory)


async def test_a_late_payment_is_late_plus_a_refund(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db)
    created = await issue(factory, job)
    async with factory() as db2:
        row = await db2.get(Invoice, created.invoice.id)
        row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        await db2.commit()
    assert await expire_due(factory=factory) == 1
    assert (await reload(factory, Job, job.id)).status == JobStatus.EXPIRED

    deposit = await pay(factory, created, 1_000_000)

    assert (await reload(factory, ChainDeposit, deposit)).match_status == DepositMatchStatus.LATE
    assert (await reload(factory, Invoice, created.invoice.id)).status == InvoiceStatus.EXPIRED
    assert await refunds(factory) == [("LATE", "1000000")]


async def test_a_partial_payment_is_refunded_when_the_invoice_expires(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    created = await issue(factory, job)
    await pay(factory, created, 300_000)

    assert await expire_due(now=datetime.now(UTC) + timedelta(days=1), factory=factory) == 1

    assert (await reload(factory, Invoice, created.invoice.id)).status == InvoiceStatus.EXPIRED
    assert await refunds(factory) == [("PARTIAL", "300000")]


async def test_the_same_transfer_reported_twice_is_stored_once(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    created = await issue(factory, job)

    first = await pay(factory, created, 1_000_000, tx_hash="0xsame")
    second = await pay(factory, created, 1_000_000, tx_hash="0xsame")

    assert first == second
    async with factory() as db2:
        assert await db2.scalar(select(func.count()).select_from(ChainDeposit)) == 1
        observed = await db2.scalar(
            select(func.count())
            .select_from(OutboxEvent)
            .where(OutboxEvent.event_type == "deposit.observed")
        )
    assert observed == 1
    assert (await reload(factory, Invoice, created.invoice.id)).status == InvoiceStatus.PAID


async def test_an_old_transfer_on_a_reused_address_does_not_pay_the_new_invoice(
    factory: Factory, db: AsyncSession
) -> None:
    (only,) = await bootstrap_escrow(db, Chain.ARC, 1)
    await db.commit()
    old_job = await make_job(db)
    old = await issue(factory, old_job)
    sent_back_then = datetime.now(UTC)
    async with factory() as db2:
        row = await db2.get(Invoice, old.invoice.id)
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await db2.commit()
    await expire_due(factory=factory)
    async with factory() as db2:
        await release_cooldowns(db2, now=datetime.now(UTC) + timedelta(days=8))
        await db2.commit()
    new_job = await make_job(db)
    new = await issue(factory, new_job)
    assert new.target.address == old.target.address, "the pooled address was reused"

    await pay(factory, new, 1_000_000, block_time=sent_back_then)

    assert (await reload(factory, Invoice, new.invoice.id)).status == InvoiceStatus.PENDING
    async with factory() as db2:
        deposit = await db2.scalar(select(ChainDeposit))
    assert (deposit.invoice_id, deposit.match_status) == (old.invoice.id, DepositMatchStatus.LATE)


async def test_a_seen_deposit_only_marks_the_invoice_detected(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    created = await issue(factory, job)

    await pay(
        factory, created, 1_000_000, tx_hash="0xpending", confirmation=DepositConfirmation.SEEN
    )

    seen = await reload(factory, Invoice, created.invoice.id)
    assert (seen.status, seen.detected_at is not None) == (InvoiceStatus.PENDING, True)

    await pay(factory, created, 1_000_000, tx_hash="0xpending")  # now final

    assert (await reload(factory, Invoice, created.invoice.id)).status == InvoiceStatus.PAID


async def test_dust_is_tolerated(factory: Factory, db: AsyncSession) -> None:
    await platform_settings.set(db, DEPOSIT_DUST_THRESHOLD, {"ARC": {"USDC": "10"}}, reason="t")
    job = await make_job(db)
    created = await issue(factory, job)

    await pay(factory, created, 999_990)

    assert (await reload(factory, Invoice, created.invoice.id)).status == InvoiceStatus.PAID


async def test_a_shared_account_matches_by_muxed_id(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db, chain="STELLAR")
    created = await issue(factory, job, chain=Chain.STELLAR)
    assert created.target.to_ref == "1"

    stray = await pay(factory, created, 10_000_000, to_ref="999")
    await pay(factory, created, 10_000_000)

    assert (await reload(factory, ChainDeposit, stray)).match_status == DepositMatchStatus.ORPHAN
    assert (await reload(factory, Invoice, created.invoice.id)).status == InvoiceStatus.PAID


async def test_an_orphan_is_queued_and_can_be_attached(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db)
    created = await issue(factory, job)
    orphan = await pay(
        factory, created, 1_000_000, block_time=datetime.now(UTC) - timedelta(days=1)
    )
    assert (await reload(factory, ChainDeposit, orphan)).match_status == DepositMatchStatus.ORPHAN
    assert "admin.notification_requested:admin_orphan_deposit" in await event_types(factory)

    async with factory() as db2:
        out = Outbound(db2)
        outcome = await attach_orphan(
            db2, out, orphan, created.invoice.id, admin_id=uuid.uuid4(), note="paid early"
        )
        await db2.commit()

    assert outcome.invoice_status == InvoiceStatus.PAID
    await ledger_sums_to_zero(factory)
    async with factory() as db2:
        types = [t.type for t in await db2.scalars(select(LedgerTransaction))]
    assert sorted(types) == [LedgerTxType.ADJUSTMENT, LedgerTxType.UNMATCHED_DEPOSIT]


async def test_cancelling_the_job_cancels_its_unpaid_invoice(
    factory: Factory, db: AsyncSession
) -> None:
    from app.sessions.jobs import JobService  # noqa: PLC0415

    job = await make_job(db)
    created = await issue(factory, job)
    async with factory() as db2:
        await JobService(db2, Outbound(db2)).request_cancel(job.id)
        await db2.commit()

    assert (await reload(factory, Invoice, created.invoice.id)).status == InvoiceStatus.CANCELLED
    escrow = await reload(factory, EscrowWallet, created.target.escrow_wallet_id)
    assert escrow.status == EscrowWalletStatus.COOLDOWN


async def test_the_outbox_path_matches_and_notifies(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db)
    created = await issue(factory, job)
    observed = ObservedDeposit(
        chain=Chain.ARC,
        token="USDC",
        tx_hash="0xviaoutbox",
        event_index=0,
        to_address=created.target.address,
        to_ref=None,
        from_address=PAYER,
        amount_base=1_000_000,
        block_time=datetime.now(UTC),
        source=DepositSource.SIMULATED,
        confirmation=DepositConfirmation.FINAL,
    )
    async with factory() as db2:
        await sink.put(db2, observed)
        await db2.commit()

    await dispatch_pending(session_factory=factory)  # deposit.observed → matcher
    await dispatch_pending(session_factory=factory)  # invoice.paid → notifications

    assert (await reload(factory, Invoice, created.invoice.id)).status == InvoiceStatus.PAID
    types = await event_types(factory)
    assert "notification.requested:invoice_paid" in types
    assert "notification.requested:payment_received" in types
    assert await match_pending(factory=factory) == 0


# ── Partial payments: longer to pay, and the invoice card (follow-up to Phase 7) ──


async def to_user_messages(factory: Factory, session_id: uuid.UUID) -> list[dict]:
    async with factory() as db:
        rows = await db.scalars(
            select(SessionMessage)
            .where(
                SessionMessage.session_id == session_id,
                SessionMessage.direction == MessageDirection.ORC_TO_UA,
            )
            .order_by(SessionMessage.seq)
        )
        return [dict(r.payload) for r in rows]


async def test_a_partial_payment_extends_the_invoice_and_updates_the_card(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    created = await issue(factory, job)
    async with factory() as db2:  # nearly expired
        row = await db2.get(Invoice, created.invoice.id)
        row.expires_at = datetime.now(UTC) + timedelta(minutes=1)
        await db2.commit()

    await pay(factory, created, 400_000, tx_hash="0xpending", confirmation=DepositConfirmation.SEEN)
    assert [m["type"] for m in await to_user_messages(factory, job.session_id)] == [], (
        "a deposit that isn't final changes nothing on the card"
    )
    await pay(factory, created, 400_000, tx_hash="0xpending")  # now final

    invoice = await reload(factory, Invoice, created.invoice.id)
    assert aware(invoice.expires_at) > datetime.now(UTC) + timedelta(minutes=59)
    partial, update = await to_user_messages(factory, job.session_id)
    assert partial["type"] == "INVOICE_PARTIALLY_PAID"
    assert partial["data"]["remaining"] == "0.6" and partial["data"]["expires_at"]
    assert update["type"] == "INVOICE_UPDATE" and update["data"]["provisional"] is True
    assert update["data"]["invoice"]["status"] == "PARTIALLY_PAID"
    request = update["data"]["payment_request"]
    assert (request["amount"], request["address"]) == ("0.6", created.target.address)
    assert request["uri"].startswith("ethereum:")

    await pay(factory, created, 600_000)

    final = (await to_user_messages(factory, job.session_id))[-1]
    assert final["type"] == "INVOICE_UPDATE"
    assert final["data"]["invoice"]["status"] == "PAID" and final["data"]["payment_request"] is None


async def test_the_extension_can_be_switched_off(factory: Factory, db: AsyncSession) -> None:
    await platform_settings.set(db, INVOICES_PARTIAL_EXTENSION_MINUTES, 0, reason="t")
    job = await make_job(db)
    created = await issue(factory, job)
    before = (await reload(factory, Invoice, created.invoice.id)).expires_at

    await pay(factory, created, 400_000)

    assert (await reload(factory, Invoice, created.invoice.id)).expires_at == before
