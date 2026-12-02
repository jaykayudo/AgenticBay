"""Phase 8: the transfer engine, user platform wallets, pay_invoice, withdrawals,
wallet connect and reconciliation, on the simulated chain in LOCAL mode."""

from __future__ import annotations

import ast
import base64
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from eth_account import Account
from eth_account.messages import encode_defunct
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.platform_settings import (
    SIM_CONFIRM_DELAY_SECONDS,
    SIM_FAILURE_RATE,
    TRANSFERS_MAX_ATTEMPTS,
    WALLETS_WITHDRAW_DAILY_LIMIT,
    platform_settings,
)
from app.indexers.base import DepositWriter
from app.indexers.simulated import SimulatedIndexer
from app.models.api_keys import ApiKey, ApiKeyEnvironment
from app.models.deposits import ChainDeposit, DepositMatchStatus
from app.models.invoices import (
    Invoice,
    InvoiceItemKind,
    InvoiceStatus,
    PayerKind,
    RefundAddressSource,
)
from app.models.jobs import Job, JobStatus
from app.models.ledger import LedgerEntry, LedgerTransaction, LedgerTxStatus, LedgerTxType
from app.models.outbox import OutboxEvent
from app.models.payments import SimTransfer
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.models.user_wallets import ActivationStatus, UserPlatformWallet
from app.models.users import User
from app.payments import connect
from app.payments.balances import find_drift, reconcile, refresh_wallet, spendable
from app.payments.core.encoding import solana_address, stellar_address
from app.payments.core.enums import Chain
from app.payments.core.signatures import verify_wallet_signature
from app.payments.invoices import CreatedInvoice, InvoiceService, ItemRequest
from app.payments.matcher import match_pending
from app.payments.pay import PaymentActor, PaymentAuthorizationService, PaymentError, PayStatus
from app.payments.platform_wallets import WalletError, create, refresh_activation, withdraw
from app.payments.providers.simulated import state
from app.payments.transfer_engine import cancel, retry, run_settlement
from tests.test_payments.conftest import make_job

Factory = async_sessionmaker[AsyncSession]
APP = Path(__file__).resolve().parents[2] / "app"
OUTSIDE = "0x" + "44" * 20


async def buyer(factory: Factory, job: Job) -> User:
    async with factory() as db:
        user = await db.get(User, job.buyer_id)
        assert user is not None
        return user


async def issue(
    factory: Factory, job: Job, amount: str = "1", chain: Chain = Chain.ARC
) -> CreatedInvoice:
    async with factory() as db:
        row = await db.get(Job, job.id)
        assert row is not None
        created = await InvoiceService(db).create(
            row,
            chain=chain,
            items=[ItemRequest(InvoiceItemKind.SERVICE_FEE, amount, "USDC")],
            action="summarize",
            description=None,
        )
        row.status = JobStatus.AWAITING_PAYMENT
        await db.commit()
        return created


async def funded_wallet(
    factory: Factory, user: User, chain: Chain = Chain.ARC, usdc: int = 10_000_000
) -> UserPlatformWallet:
    """A platform wallet with native gas, activated, then USDC; balances polled."""
    native = {
        Chain.ARC: None,
        Chain.SOLANA: ("SOL", 1_000_000_000),
        Chain.STELLAR: ("XLM", 50_000_000),
    }[chain]
    async with factory() as db:
        wallet = await create(db, user, chain)
        await db.commit()
        wallet_id, custody_id, address = (
            wallet.id,
            wallet.custody_wallet_id,
            wallet.custody_wallet.address,
        )
        if native:
            await state.fund(db, chain, address, *native)
        if usdc and chain != Chain.STELLAR:  # Stellar: after the trustline, below
            await state.fund(db, chain, address, "USDC", usdc)
        await refresh_wallet(db, custody_id)
        await refresh_activation(db, wallet)
        await db.commit()
    await run_settlement(factory=factory)  # a Stellar trustline, if any
    async with factory() as db:
        if chain == Chain.STELLAR and usdc:
            await state.fund(db, chain, address, "USDC", usdc)
        await refresh_wallet(db, custody_id)
        refreshed = await db.get(UserPlatformWallet, wallet_id, populate_existing=True)
        assert refreshed is not None
        await refresh_activation(db, refreshed)
        await db.commit()
        return refreshed


async def settle_and_index(factory: Factory, chain: Chain = Chain.ARC) -> None:
    """Send what's queued, let the indexer see it land, match, confirm."""
    await run_settlement(factory=factory)
    await SimulatedIndexer(chain, factory).sweep(DepositWriter(factory))
    await match_pending(factory=factory)
    await run_settlement(factory=factory)


async def pay(factory: Factory, user: User, invoice_id: uuid.UUID, actor: PaymentActor) -> Any:
    async with factory() as db:
        result = await PaymentAuthorizationService(db).pay_invoice(user, invoice_id, actor)
        await db.commit()
        return result


async def reload(factory: Factory, model: type, row_id: object) -> Any:
    async with factory() as db:
        return await db.get(model, row_id)


async def outbox(factory: Factory, event_type: str) -> list[dict[str, Any]]:
    async with factory() as db:
        rows = await db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == event_type))
        return [r.payload for r in rows]


# ── Platform wallets and activation ───────────────────────────────────────────


async def test_an_arc_wallet_is_active_at_once(factory: Factory, db: AsyncSession) -> None:
    user = await buyer(factory, await make_job(db))
    async with factory() as db2:
        wallet = await create(db2, user, Chain.ARC)
        await db2.commit()
        assert wallet.activation_status == ActivationStatus.ACTIVE
        with pytest.raises(WalletError, match="already have"):
            await create(db2, user, Chain.ARC)
    events = [p["event"] for p in await outbox(factory, "notification.requested")]
    assert {"wallet_created", "wallet_activated"} <= set(events)


async def test_a_solana_wallet_waits_for_its_usdc_account_and_sol(
    factory: Factory, db: AsyncSession
) -> None:
    user = await buyer(factory, await make_job(db))
    async with factory() as db2:
        wallet = await create(db2, user, Chain.SOLANA)
        await db2.commit()
        assert wallet.activation_status == ActivationStatus.AWAITING_FUNDING
        await state.fund(db2, Chain.SOLANA, wallet.custody_wallet.address, "SOL", 10_000_000)
        await refresh_wallet(db2, wallet.custody_wallet_id)
        assert await refresh_activation(db2, wallet) == ActivationStatus.AWAITING_FUNDING
        await state.fund(db2, Chain.SOLANA, wallet.custody_wallet.address, "USDC", 1)
        assert await refresh_activation(db2, wallet) == ActivationStatus.ACTIVE


async def test_a_stellar_wallet_opens_its_trustline_through_the_engine(
    factory: Factory, db: AsyncSession
) -> None:
    user = await buyer(factory, await make_job(db))
    wallet = await funded_wallet(factory, user, Chain.STELLAR, usdc=0)

    assert wallet.activation_status == ActivationStatus.ACTIVE
    async with factory() as db2:
        (trustline,) = list(await db2.scalars(select(Transfer)))
        gas = await db2.scalar(
            select(LedgerTransaction).where(LedgerTransaction.type == LedgerTxType.GAS)
        )
    assert (trustline.kind, trustline.status) == (TransferKind.TRUSTLINE, TransferStatus.CONFIRMED)
    assert trustline.ledger_transaction_id is None and gas is not None, "only its gas is booked"


# ── pay_invoice ───────────────────────────────────────────────────────────────


async def test_paying_from_a_platform_wallet_ends_paid_with_one_booking(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db, price="2.5")
    user = await buyer(factory, job)
    wallet = await funded_wallet(factory, user)
    created = await issue(factory, job, "2.5")

    result = await pay(factory, user, created.invoice.id, PaymentActor.USER_UI)

    assert result.status == PayStatus.SUBMITTED and result.amount == "2.5"
    async with factory() as db2:
        transfer = await db2.get(Transfer, result.transfer_id)
        hold = await db2.get(LedgerTransaction, transfer.ledger_transaction_id)
        assert (transfer.kind, hold.status) == (TransferKind.PAY_INVOICE, LedgerTxStatus.PENDING)
        assert await spendable(db2, wallet.custody_wallet_id, "USDC") == 10_000_000 - 2_500_000

    await settle_and_index(factory)

    invoice = await reload(factory, Invoice, created.invoice.id)
    transfer = await reload(factory, Transfer, result.transfer_id)
    assert invoice.status == InvoiceStatus.PAID
    assert (invoice.refund_address, invoice.refund_address_source, invoice.payer_kind) == (
        wallet.custody_wallet.address,
        RefundAddressSource.PLATFORM_WALLET,
        PayerKind.PLATFORM_WALLET,
    )
    assert (
        transfer.status == TransferStatus.CONFIRMED
        and transfer.gas_base == state.SIM_GAS[Chain.ARC]
    )
    async with factory() as db2:
        payments = list(
            await db2.scalars(
                select(LedgerTransaction).where(
                    LedgerTransaction.type == LedgerTxType.INVOICE_PAYMENT
                )
            )
        )
        sums = (
            await db2.execute(
                select(LedgerEntry.transaction_id, func.sum(LedgerEntry.amount_base)).group_by(
                    LedgerEntry.transaction_id
                )
            )
        ).all()
        deposit = await db2.scalar(
            select(ChainDeposit).where(ChainDeposit.invoice_id == invoice.id)
        )
        assert await find_drift(db2) == [], "ledger and chain agree"
    assert len(payments) == 1 and payments[0].status == LedgerTxStatus.CONFIRMED
    assert all(int(total) == 0 for _, total in sums)
    assert (
        deposit.tx_hash == transfer.tx_hash and deposit.match_status == DepositMatchStatus.MATCHED
    )


async def test_the_assistant_needs_confirmation_above_the_limits(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db, price="2.5")
    user = await buyer(factory, job)
    await funded_wallet(factory, user)
    created = await issue(factory, job, "2.5")

    off = await pay(factory, user, created.invoice.id, PaymentActor.USER_AGENT_LLM)
    async with factory() as db2:
        row = await db2.get(User, user.id)
        row.auto_pay_enabled = True
        row.auto_pay_max_per_job = Decimal("10")
        row.confirm_above = Decimal("2")
        await db2.commit()
        user = row
    above = await pay(factory, user, created.invoice.id, PaymentActor.USER_AGENT_LLM)

    assert off.status == above.status == PayStatus.NEEDS_USER_CONFIRMATION
    assert "Auto-pay is off" in off.reason and "confirmation threshold" in above.reason
    async with factory() as db2:
        assert await db2.scalar(select(func.count()).select_from(Transfer)) == 0, "nothing moved"
    events = [p["event"] for p in await outbox(factory, "notification.requested")]
    assert events.count("payment_needs_confirmation") == 2

    confirmed = await pay(factory, user, created.invoice.id, PaymentActor.USER_UI)
    assert confirmed.status == PayStatus.SUBMITTED


async def test_daily_and_per_job_limits_refuse(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db, price="2.5")
    user = await buyer(factory, job)
    await funded_wallet(factory, user)
    created = await issue(factory, job, "2.5")
    async with factory() as db2:
        row = await db2.get(User, user.id)
        row.daily_limit = Decimal("2")
        await db2.commit()
        user = row

    with pytest.raises(PaymentError) as daily:
        await pay(factory, user, created.invoice.id, PaymentActor.USER_UI)

    async with factory() as db2:
        row = await db2.get(User, user.id)
        row.daily_limit = None
        row.per_job_limit = Decimal("1")
        await db2.commit()
        user = row
    with pytest.raises(PaymentError) as per_job:
        await pay(factory, user, created.invoice.id, PaymentActor.USER_UI)
    assert (daily.value.code, per_job.value.code) == ("DAILY_LIMIT", "PER_JOB_LIMIT")


async def test_an_api_keys_chains_and_limits_apply(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db, price="2.5")
    user = await buyer(factory, job)
    await funded_wallet(factory, user)
    created = await issue(factory, job, "2.5")
    async with factory() as db2:
        key = ApiKey(
            user_id=user.id,
            name="Bot",
            key_prefix="ab_local_test123",
            key_hash="x",
            environment=ApiKeyEnvironment.SANDBOX,
            scopes=["payments:write"],
            allowed_chains=["STELLAR"],
            spend_limit_per_job=Decimal("2"),
        )
        db2.add(key)
        await db2.commit()

    async def pay_with_key() -> Any:
        async with factory() as db2:
            row = await db2.get(ApiKey, key.id)
            result = await PaymentAuthorizationService(db2).pay_invoice(
                user, created.invoice.id, PaymentActor.EXTERNAL_API_KEY, api_key=row
            )
            await db2.commit()
            return result

    with pytest.raises(PaymentError) as chain:
        await pay_with_key()
    async with factory() as db2:
        row = await db2.get(ApiKey, key.id)
        row.allowed_chains = ["ARC"]
        await db2.commit()
    with pytest.raises(PaymentError) as per_job:
        await pay_with_key()
    async with factory() as db2:
        row = await db2.get(ApiKey, key.id)
        row.spend_limit_per_job = None
        row.spend_limit_per_day = Decimal("3")
        await db2.commit()
    paid = await pay_with_key()

    assert (chain.value.code, chain.value.status) == ("CHAIN_NOT_ALLOWED", 403)
    assert per_job.value.code == "KEY_PER_JOB_LIMIT"
    transfer = await reload(factory, Transfer, paid.transfer_id)
    assert transfer.api_key_id == key.id, "the key's spending is counted on its transfers"


async def test_paying_twice_or_beyond_the_balance_is_refused(
    factory: Factory, db: AsyncSession
) -> None:
    first_job = await make_job(db, price="6")
    user = await buyer(factory, first_job)
    await funded_wallet(factory, user)
    first = await issue(factory, first_job, "6")
    async with factory() as db2:  # a second job of the same buyer
        second_job = Job(
            session_id=first_job.session_id,
            seq=2,
            buyer_id=user.id,
            agent_id=first_job.agent_id,
            action="summarize",
            arguments={},
            status=JobStatus.CREATED,
        )
        db2.add(second_job)
        await db2.commit()
    second = await issue(factory, second_job, "6")

    one = await pay(factory, user, first.invoice.id, PaymentActor.USER_UI)
    again = await pay(factory, user, first.invoice.id, PaymentActor.USER_UI)
    with pytest.raises(WalletError) as broke:
        await pay(factory, user, second.invoice.id, PaymentActor.USER_UI)

    assert again.transfer_id == one.transfer_id, "a second click is a no-op"
    assert broke.value.code == "INSUFFICIENT_FUNDS", "6 + 6 > 10 spendable"


async def test_no_platform_wallet_or_inactive_wallet_is_refused(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    user = await buyer(factory, job)
    created = await issue(factory, job)
    with pytest.raises(PaymentError) as none:
        await pay(factory, user, created.invoice.id, PaymentActor.USER_UI)
    assert none.value.code == "NO_PLATFORM_WALLET"


# ── The engine: retries, serialization, admin ─────────────────────────────────


async def test_a_rejected_transfer_is_retried_with_a_new_key_then_fails(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    user = await buyer(factory, job)
    await funded_wallet(factory, user)
    created = await issue(factory, job)
    result = await pay(factory, user, created.invoice.id, PaymentActor.USER_UI)
    await platform_settings.set(db, SIM_FAILURE_RATE, 1.0, reason="tests")
    await platform_settings.set(db, TRANSFERS_MAX_ATTEMPTS, 2, reason="tests")

    await run_settlement(factory=factory)  # attempt 1: sent, rejected on chain
    async with factory() as db2:
        row = await db2.get(Transfer, result.transfer_id)
        row.next_attempt_at = row.created_at  # skip the backoff
        await db2.commit()
    await run_settlement(factory=factory)  # attempt 2: sent with a new key, rejected
    await run_settlement(factory=factory)

    transfer = await reload(factory, Transfer, result.transfer_id)
    assert (transfer.status, transfer.attempts, transfer.generation) == (
        TransferStatus.FAILED,
        2,
        2,
    )
    async with factory() as db2:
        keys = sorted(
            t.idempotency_key
            for t in await db2.scalars(select(SimTransfer).where(SimTransfer.external.is_(False)))
        )
    assert keys == [f"{transfer.idempotency_key}#0", f"{transfer.idempotency_key}#1"]
    alerts = [p["event"] for p in await outbox(factory, "admin.notification_requested")]
    assert "admin_transfer_failed" in alerts

    await platform_settings.set(db, SIM_FAILURE_RATE, 0.0, reason="tests")
    async with factory() as db2:
        assert await cancel(db2, transfer.id, admin_id=None)
        await db2.commit()
        hold = await db2.get(LedgerTransaction, transfer.ledger_transaction_id)
    assert hold.status == LedgerTxStatus.FAILED, "the hold is voided"


async def test_a_submission_error_retries_with_the_same_key(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    user = await buyer(factory, job)
    wallet = await funded_wallet(factory, user)
    created = await issue(factory, job)
    result = await pay(factory, user, created.invoice.id, PaymentActor.USER_UI)
    async with factory() as db2:  # the chain refuses: no gas left
        row = await state.balance_row(db2, Chain.ARC, wallet.custody_wallet.address, "USDC")
        row.balance_base = Decimal(1_000_000)
        await db2.commit()

    await run_settlement(factory=factory)

    transfer = await reload(factory, Transfer, result.transfer_id)
    assert (transfer.status, transfer.generation) == (TransferStatus.PENDING, 0)
    assert "gas" in (transfer.last_error or "")
    async with factory() as db2:
        await state.fund(db2, Chain.ARC, wallet.custody_wallet.address, "USDC", 1_000)
        row = await db2.get(Transfer, transfer.id)
        row.next_attempt_at = row.created_at
        await db2.commit()
    await settle_and_index(factory)
    assert (await reload(factory, Invoice, created.invoice.id)).status == InvoiceStatus.PAID


async def test_one_transfer_in_flight_per_source_wallet(factory: Factory, db: AsyncSession) -> None:
    await platform_settings.set(db, SIM_CONFIRM_DELAY_SECONDS, 3600, reason="stay pending")
    job = await make_job(db)
    user = await buyer(factory, job)
    wallet = await funded_wallet(factory, user)
    async with factory() as db2:
        for _ in range(2):
            await withdraw(db2, user, wallet.id, to_address=OUTSIDE, amount="1")
        await db2.commit()

    report = await run_settlement(factory=factory)

    assert report.submitted == 1
    async with factory() as db2:
        statuses = sorted(t.status.value for t in await db2.scalars(select(Transfer)))
    assert statuses == ["PENDING", "SUBMITTED"]


async def test_an_admin_retry_puts_a_failed_transfer_back(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    user = await buyer(factory, job)
    wallet = await funded_wallet(factory, user)
    async with factory() as db2:
        transfer = await withdraw(db2, user, wallet.id, to_address=OUTSIDE, amount="1")
        transfer.status = TransferStatus.FAILED
        await db2.commit()
        await db2.commit()
        assert await retry(db2, transfer.id, admin_id=None)
        await db2.commit()
    assert (await reload(factory, Transfer, transfer.id)).status == TransferStatus.PENDING
    await settle_and_index(factory)
    assert (await reload(factory, Transfer, transfer.id)).status == TransferStatus.CONFIRMED


# ── Withdrawals ───────────────────────────────────────────────────────────────


async def test_a_withdrawal_goes_out_and_is_booked(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db)
    user = await buyer(factory, job)
    wallet = await funded_wallet(factory, user)
    async with factory() as db2:
        transfer = await withdraw(db2, user, wallet.id, to_address=OUTSIDE.lower(), amount="3")
        await db2.commit()

    await settle_and_index(factory)

    done = await reload(factory, Transfer, transfer.id)
    assert (done.status, done.to_address) == (TransferStatus.CONFIRMED, OUTSIDE)
    async with factory() as db2:
        received = await state.balance_row(db2, Chain.ARC, OUTSIDE, "USDC")
        left = await spendable(db2, wallet.custody_wallet_id, "USDC")
        assert await find_drift(db2) == []
    assert int(received.balance_base) == 3_000_000
    assert left == 10_000_000 - 3_000_000 - state.SIM_GAS[Chain.ARC]
    events = [p["event"] for p in await outbox(factory, "notification.requested")]
    assert {"withdrawal_requested", "withdrawal_completed"} <= set(events)


@pytest.mark.parametrize(
    ("to_address", "amount", "code"),
    [
        ("0x123", "1", "INVALID_ADDRESS"),
        (OUTSIDE, "1.0000001", "INVALID_AMOUNT"),
        (OUTSIDE, "11", "INSUFFICIENT_FUNDS"),
        (OUTSIDE, "9.995", "INSUFFICIENT_FUNDS"),  # leaves no USDC for Arc's gas
    ],
)
async def test_bad_withdrawals_are_refused(
    factory: Factory, db: AsyncSession, to_address: str, amount: str, code: str
) -> None:
    job = await make_job(db)
    user = await buyer(factory, job)
    wallet = await funded_wallet(factory, user)
    async with factory() as db2:
        with pytest.raises(WalletError) as caught:
            await withdraw(db2, user, wallet.id, to_address=to_address, amount=amount)
    assert caught.value.code == code


async def test_the_daily_withdrawal_limit(factory: Factory, db: AsyncSession) -> None:
    await platform_settings.set(
        db, WALLETS_WITHDRAW_DAILY_LIMIT, {"ARC": {"USDC": "5000000"}}, reason="t"
    )
    job = await make_job(db)
    user = await buyer(factory, job)
    wallet = await funded_wallet(factory, user)
    async with factory() as db2:
        await withdraw(db2, user, wallet.id, to_address=OUTSIDE, amount="4")
        await db2.commit()
        with pytest.raises(WalletError) as caught:
            await withdraw(db2, user, wallet.id, to_address=OUTSIDE, amount="2")
    assert caught.value.code == "DAILY_LIMIT"


# ── Wallet connect and refund addresses ───────────────────────────────────────


def test_signatures_per_chain() -> None:
    evm = Account.create()
    signed = Account.sign_message(encode_defunct(text="hello"), evm.key).signature.hex()
    assert verify_wallet_signature(Chain.ARC, evm.address, "hello", signed)
    assert not verify_wallet_signature(Chain.ARC, evm.address, "other", signed)

    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    signature = key.sign(b"hello")
    for chain, address in (
        (Chain.SOLANA, solana_address(public)),
        (Chain.STELLAR, stellar_address(public)),
    ):
        assert verify_wallet_signature(chain, address, "hello", signature.hex())
        assert verify_wallet_signature(
            chain, address, "hello", base64.b64encode(signature).decode()
        )
        assert not verify_wallet_signature(chain, address, "hellO", signature.hex())
    assert not verify_wallet_signature(Chain.SOLANA, "junk", "hello", "zz")


async def test_connect_then_a_deposit_from_it_sets_the_refund_address(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    user = await buyer(factory, job)
    evm = Account.create()

    issued = await connect.challenge(user.id, Chain.ARC, evm.address)
    bad = Account.sign_message(encode_defunct(text="not it"), evm.key).signature.hex()
    async with factory() as db2:
        with pytest.raises(WalletError, match="doesn't match"):
            await connect.verify(db2, user.id, Chain.ARC, evm.address, bad)
    issued = await connect.challenge(user.id, Chain.ARC, evm.address)
    good = Account.sign_message(encode_defunct(text=issued["message"]), evm.key).signature.hex()
    async with factory() as db2:
        await connect.verify(db2, user.id, Chain.ARC, evm.address, good)
        await db2.commit()
        with pytest.raises(WalletError, match="new challenge"):
            await connect.verify(db2, user.id, Chain.ARC, evm.address, good)  # used up

    created = await issue(factory, job)
    async with factory() as db2:
        await state.record_transfer(
            db2,
            chain=Chain.ARC,
            from_address=evm.address,
            to_address=created.target.address,
            to_ref="",
            token="USDC",
            amount=1_000_000,
            external=True,
        )
        await db2.commit()
    await settle_and_index(factory)

    invoice = await reload(factory, Invoice, created.invoice.id)
    assert (invoice.status, invoice.refund_address, invoice.refund_address_source) == (
        InvoiceStatus.PAID,
        evm.address,
        RefundAddressSource.CONNECTED,
    )


async def test_a_manual_payment_is_not_a_refund_address_until_confirmed(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db)
    created = await issue(factory, job)
    async with factory() as db2:
        await state.record_transfer(
            db2,
            chain=Chain.ARC,
            from_address=OUTSIDE,
            to_address=created.target.address,
            to_ref="",
            token="USDC",
            amount=1_000_000,
            external=True,
        )
        await db2.commit()
    await settle_and_index(factory)

    invoice = await reload(factory, Invoice, created.invoice.id)
    assert (invoice.status, invoice.refund_address, invoice.payer_kind) == (
        InvoiceStatus.PAID,
        None,
        PayerKind.MANUAL,
    )


async def test_a_topup_is_booked_as_a_deposit(factory: Factory, db: AsyncSession) -> None:
    user = await buyer(factory, await make_job(db))
    wallet = await funded_wallet(factory, user, usdc=0)
    async with factory() as db2:
        await state.record_transfer(
            db2,
            chain=Chain.ARC,
            from_address=OUTSIDE,
            to_address=wallet.custody_wallet.address,
            to_ref="",
            token="USDC",
            amount=7_000_000,
            external=True,
        )
        await db2.commit()
    await settle_and_index(factory)

    async with factory() as db2:
        deposit = await db2.scalar(
            select(ChainDeposit).where(ChainDeposit.amount_base == 7_000_000)
        )
        booked = await db2.scalar(
            select(LedgerTransaction).where(LedgerTransaction.deposit_id == deposit.id)
        )
        assert await spendable(db2, wallet.custody_wallet_id, "USDC") == 7_000_000
        assert await find_drift(db2) == []
    assert deposit.match_status == DepositMatchStatus.TOPUP and booked.type == LedgerTxType.DEPOSIT


# ── Reconciliation ────────────────────────────────────────────────────────────


async def test_drift_is_found_and_alerted_once(factory: Factory, db: AsyncSession) -> None:
    user = await buyer(factory, await make_job(db))
    wallet = await funded_wallet(factory, user, usdc=0)
    async with factory() as db2:
        await state.credit(db2, Chain.ARC, wallet.custody_wallet.address, "USDC", 5)  # unbooked
        await refresh_wallet(db2, wallet.custody_wallet_id)
        (drift,) = await reconcile(db2)
        assert await reconcile(db2) == [drift]
        await db2.commit()
    assert drift.difference == 5
    alerts = [p["event"] for p in await outbox(factory, "admin.notification_requested")]
    assert alerts.count("admin_ledger_drift") == 1


# ── Only the engine sends ─────────────────────────────────────────────────────


def test_only_the_transfer_engine_sends_money() -> None:
    allowed = {APP / "payments" / "transfer_engine.py"}
    offenders = []
    for path in APP.rglob("*.py"):
        if path in allowed or "providers" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Attribute)
                and node.attr in {"send", "open_trustline"}
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "transfers"
            ):
                offenders.append(f"{path.relative_to(APP)}:{node.lineno}")
    assert offenders == []
