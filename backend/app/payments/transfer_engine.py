"""The transfer engine (the settlement worker): the only code that sends money (Phase 8).

Creating a transfer: `create_transfer` inserts the `transfers` row and its PENDING
ledger transaction in the caller's database transaction, the same one as the
change that caused it. After commit the worker is woken (`settlement.process`);
the beat runs it every 15 seconds as the safety net.

The worker:
- claims a PENDING transfer with `FOR UPDATE SKIP LOCKED`, at most one in flight
  per source wallet (Stellar needs ordered sequence numbers, and two sends must
  never race one balance), and marks it SUBMITTING;
- sends it through the chain's gateway with a provider key derived from its
  idempotency key, so a retried submission is deduplicated by the provider;
- confirms it by polling the gateway, or when the indexer sees its tx hash:
  CONFIRMED, the ledger transaction CONFIRMED, the gas posted as GAS, the source
  balance refreshed, and `transfer.confirmed` in the outbox;
- retries failures with backoff. A submission error keeps the provider key; a
  transfer the chain rejected gets a new one (`generation`), since the old one is
  definitely dead. After `transfers.max_attempts` it is FAILED and FINANCE and
  SUPERADMIN are alerted; they retry or cancel it (a cancel voids the ledger hold).

HELD transfers wait for an explicit `release_hold` (Phase 9: a payout address not
ready, a refund address missing); `retarget` gives them their destination first.
A payout the chain rejects because the address can't receive the token is HELD
rather than retried (`transfer.held` tells the agent's owner).

Gas: escrow and FEES sends are fronted by the chain's GAS wallet (the provider's
fee payer); a user platform wallet, and the FEES wallet funding GAS, pay their own.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import event, exists, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session as SyncSession
from sqlalchemy.orm import aliased

from app.admin.notifier import MONEY_ROLES, AdminNotifier
from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import TRANSFERS_MAX_ATTEMPTS, platform_settings
from app.core.transitions import StateMachine, transition
from app.models.ledger import (
    LedgerAccount,
    LedgerAccountKind,
    LedgerDirection,
    LedgerTransaction,
    LedgerTxStatus,
    LedgerTxType,
)
from app.models.payments import CustodyWallet, PlatformWallet, PlatformWalletPurpose
from app.models.transfers import (
    HOLD_PAYOUT_ADDRESS,
    IN_FLIGHT_STATUSES,
    PAYOUT_KINDS,
    Transfer,
    TransferKind,
    TransferStatus,
)
from app.models.user_wallets import ActivationStatus, UserPlatformWallet
from app.models.wallets import EscrowWallet
from app.notifications.sender import NotificationSender
from app.outbox import OutboxWriter
from app.payments.balances import refresh_wallet
from app.payments.core.enums import Chain, ReadinessStatus, TransferState
from app.payments.core.money import Money, format_amount
from app.payments.core.types import CustodyWalletRef, TransferRef
from app.payments.ledger import LedgerService, Posting, account
from app.payments.registry import get_gateway

logger = logging.getLogger(__name__)

Factory = async_sessionmaker[AsyncSession]
SETTLEMENT_TASK = "settlement.process"
TRANSFER_CONFIRMED = "transfer.confirmed"
TRANSFER_HELD = "transfer.held"
_WAKE_REQUESTED = "settlement_requested"
BACKOFF_BASE_SECONDS = 15
BACKOFF_MAX_SECONDS = 1800

T = TransferStatus
TRANSFER_MACHINE: StateMachine[TransferStatus] = StateMachine(
    "transfer",
    {
        T.PENDING: {T.SUBMITTING, T.CANCELLED, T.HELD},
        T.HELD: {T.PENDING, T.CANCELLED},
        T.SUBMITTING: {T.SUBMITTED, T.PENDING, T.FAILED, T.CONFIRMED},
        T.SUBMITTED: {T.CONFIRMED, T.PENDING, T.FAILED, T.HELD},
        T.FAILED: {T.PENDING, T.CANCELLED},
    },
)


class TransferError(ValueError):
    """The transfer can't be created or changed."""


def backoff_seconds(attempts: int) -> int:
    """15 s, 30 s, 60 s … capped at 30 minutes."""
    return int(min(BACKOFF_BASE_SECONDS * 2 ** max(attempts - 1, 0), BACKOFF_MAX_SECONDS))


# ── Creating ──────────────────────────────────────────────────────────────────


async def create_transfer(
    db: AsyncSession,
    *,
    kind: TransferKind,
    source: CustodyWallet,
    token: str,
    to_address: str,
    to_ref: str | None,
    amount_base: int,
    idempotency_key: str,
    ledger_type: LedgerTxType | None,
    from_account: LedgerAccount | None = None,
    to_account: LedgerAccount | None = None,
    postings: Sequence[Posting] | None = None,
    network_fee_base: int = 0,
    invoice_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    hold_reason: str | None = None,
    from_sub_ref: str = "",
    requested_by_admin_id: uuid.UUID | None = None,
    metadata: dict[str, Any] | None = None,
) -> Transfer:
    """Queue a transfer with its PENDING ledger transaction (the caller's transaction).

    The ledger gets `from_account −amount · to_account +amount`, or `postings` when
    one transfer credits several sub-accounts (the fee transfer: `platform_fee` and
    `network_fee`) or debits several (the network fee sweep).
    """
    existing = await db.scalar(select(Transfer).where(Transfer.idempotency_key == idempotency_key))
    if existing is not None:
        return existing
    chain = source.chain
    ledger_tx_id = None
    if ledger_type is not None:
        if postings is None:
            if from_account is None or to_account is None:
                raise TransferError("a transfer that moves money needs both ledger accounts")
            postings = [Posting(from_account, -amount_base), Posting(to_account, amount_base)]
        if amount_base <= 0:
            raise TransferError("a transfer that moves money needs a positive amount")
        ledger_tx = await LedgerService(db).post(
            ledger_type,
            chain=chain,
            token=token,
            postings=postings,
            idempotency_key=f"transfer:{idempotency_key}",
            status=LedgerTxStatus.PENDING,
            direction=LedgerDirection.OUTBOUND,
            invoice_id=invoice_id,
            job_id=job_id,
            metadata=metadata,
        )
        ledger_tx_id = ledger_tx.id
    transfer = Transfer(
        id=uuid.uuid4(),
        kind=kind,
        chain=chain,
        token=token,
        from_custody_wallet_id=source.id,
        from_sub_ref=from_sub_ref,
        gas_payer_custody_wallet_id=None
        if kind == TransferKind.GAS_FUNDING
        else await gas_payer_for(db, source),
        to_address=to_address,
        to_ref=to_ref or None,
        amount_base=amount_base,
        network_fee_base=network_fee_base,
        status=TransferStatus.HELD if hold_reason else TransferStatus.PENDING,
        hold_reason=hold_reason,
        idempotency_key=idempotency_key,
        ledger_transaction_id=ledger_tx_id,
        invoice_id=invoice_id,
        job_id=job_id,
        user_id=user_id,
        requested_by_admin_id=requested_by_admin_id,
        next_attempt_at=datetime.now(UTC),
        created_at=datetime.now(UTC),
    )
    db.add(transfer)
    await db.flush()
    if ledger_tx_id is not None:
        ledger_row = await db.get(LedgerTransaction, ledger_tx_id)
        assert ledger_row is not None
        ledger_row.transfer_id = transfer.id
        await db.flush()
    db.sync_session.info[_WAKE_REQUESTED] = True
    return transfer


async def gas_payer_for(db: AsyncSession, source: CustodyWallet) -> uuid.UUID | None:
    """The chain's GAS wallet for escrow and FEES sends; None when the source pays."""
    escrow = await db.scalar(
        select(EscrowWallet.id).where(EscrowWallet.custody_wallet_id == source.id)
    )
    fees = await db.scalar(
        select(PlatformWallet.id).where(
            PlatformWallet.custody_wallet_id == source.id,
            PlatformWallet.purpose == PlatformWalletPurpose.FEES,
        )
    )
    if escrow is None and fees is None:
        return None
    gas: uuid.UUID | None = await db.scalar(
        select(PlatformWallet.custody_wallet_id).where(
            PlatformWallet.chain == source.chain,
            PlatformWallet.purpose == PlatformWalletPurpose.GAS,
        )
    )
    return gas


def request_settlement() -> None:
    """Wake a settlement worker now. Never raises: the beat is the safety net."""
    if not settings.OUTBOX_DISPATCH_ON_COMMIT:
        return
    try:
        celery_app.send_task(SETTLEMENT_TASK, kwargs={"_trigger": "EVENT"})
    except Exception:
        logger.warning("Could not enqueue %s; the beat will run it", SETTLEMENT_TASK)


@event.listens_for(SyncSession, "after_commit")
def _wake_after_commit(session: SyncSession) -> None:
    if session.info.pop(_WAKE_REQUESTED, False):
        request_settlement()


@event.listens_for(SyncSession, "after_rollback")
def _forget_after_rollback(session: SyncSession) -> None:
    session.info.pop(_WAKE_REQUESTED, None)


# ── The worker ────────────────────────────────────────────────────────────────


@dataclass
class SettlementReport:
    """What one worker run did."""

    submitted: int = 0
    confirmed: int = 0
    retrying: int = 0
    failed: int = 0
    skipped: list[uuid.UUID] = field(default_factory=list)


def _wallet_ref(wallet: CustodyWallet) -> CustodyWalletRef:
    return CustodyWalletRef(wallet.id, wallet.chain, wallet.provider, wallet.address)


async def _claim(factory: Factory, skip: list[uuid.UUID]) -> uuid.UUID | None:
    """Mark the next sendable transfer SUBMITTING; None when there is none."""
    while True:
        claimed, transfer_id = await _claim_once(factory, skip)
        if claimed or transfer_id is None:
            return transfer_id
        skip.append(transfer_id)  # its wallet is busy; look at the next one


async def _claim_once(factory: Factory, skip: list[uuid.UUID]) -> tuple[bool, uuid.UUID | None]:
    other = aliased(Transfer)
    busy = exists().where(
        other.from_custody_wallet_id == Transfer.from_custody_wallet_id,
        other.status.in_(IN_FLIGHT_STATUSES),
    )
    async with factory() as db:
        stmt = (
            select(Transfer)
            .where(
                Transfer.status == TransferStatus.PENDING,
                Transfer.next_attempt_at <= datetime.now(UTC),
                ~busy,
            )
            .order_by(Transfer.created_at)
            .limit(1)
            .with_for_update(skip_locked=True, of=Transfer)
        )
        if skip:
            stmt = stmt.where(Transfer.id.not_in(skip))
        transfer = await db.scalar(stmt)
        if transfer is None:
            return False, None
        # One in flight per source wallet: lock the wallet, then look again.
        wallet = await db.scalar(
            select(CustodyWallet)
            .where(CustodyWallet.id == transfer.from_custody_wallet_id)
            .with_for_update(skip_locked=True)
        )
        still_busy = await db.scalar(
            select(Transfer.id).where(
                Transfer.from_custody_wallet_id == transfer.from_custody_wallet_id,
                Transfer.status.in_(IN_FLIGHT_STATUSES),
            )
        )
        if wallet is None or still_busy is not None:
            return False, transfer.id
        transfer.status = TransferStatus.SUBMITTING
        transfer.attempts += 1
        await db.commit()
        return True, transfer.id


async def _submit(factory: Factory, transfer_id: uuid.UUID, report: SettlementReport) -> None:
    try:
        async with factory() as db:
            transfer = await db.get(Transfer, transfer_id, populate_existing=True)
            assert transfer is not None
            wallet = await db.get(CustodyWallet, transfer.from_custody_wallet_id)
            assert wallet is not None
            gateway = get_gateway(transfer.chain)
            provider_key = f"{transfer.idempotency_key}#{transfer.generation}"
            if transfer.kind == TransferKind.TRUSTLINE:
                ref = await gateway.transfers.open_trustline(
                    db, _wallet_ref(wallet), gateway.config.token(transfer.token), provider_key
                )
            else:
                fee_payer = None
                if transfer.gas_payer_custody_wallet_id is not None:
                    payer = await db.get(CustodyWallet, transfer.gas_payer_custody_wallet_id)
                    fee_payer = _wallet_ref(payer) if payer is not None else None
                ref = await gateway.transfers.send(
                    db,
                    _wallet_ref(wallet),
                    transfer.to_address,
                    transfer.to_ref or "",
                    Money(int(transfer.amount_base), gateway.config.token(transfer.token)),
                    provider_key,
                    fee_payer=fee_payer,
                )
            transfer.status = TransferStatus.SUBMITTED
            transfer.provider_ref = ref.id
            transfer.tx_hash = ref.tx_hash
            transfer.submitted_at = datetime.now(UTC)
            transfer.last_error = None
            if transfer.ledger_transaction_id is not None:
                await LedgerService(db).set_status(
                    transfer.ledger_transaction_id, LedgerTxStatus.SUBMITTED
                )
                ledger_row = await db.get(LedgerTransaction, transfer.ledger_transaction_id)
                if ledger_row is not None:
                    ledger_row.tx_hash = ref.tx_hash
                    ledger_row.provider_ref = ref.id
            await db.commit()
        report.submitted += 1
    except Exception as exc:
        logger.warning("Sending transfer %s failed: %s", transfer_id, exc)
        async with factory() as db:
            await _retry_or_fail(db, transfer_id, str(exc)[:2000], report, new_generation=False)
            await db.commit()


async def _retry_or_fail(
    db: AsyncSession,
    transfer_id: uuid.UUID,
    error: str,
    report: SettlementReport,
    *,
    new_generation: bool,
) -> None:
    transfer = await db.get(Transfer, transfer_id, populate_existing=True, with_for_update=True)
    if transfer is None or transfer.status not in IN_FLIGHT_STATUSES:
        return
    max_attempts = await platform_settings.get(db, TRANSFERS_MAX_ATTEMPTS)
    transfer.last_error = error
    if new_generation:
        transfer.generation += 1
        transfer.provider_ref = None
        transfer.tx_hash = None
    if transfer.attempts >= max_attempts:
        transfer.status = TransferStatus.FAILED
        report.failed += 1
        AdminNotifier.notify(
            db,
            "admin_transfer_failed",
            MONEY_ROLES,
            {
                "transfer_id": str(transfer.id),
                "kind": transfer.kind.value,
                "chain": transfer.chain.value,
                "amount": _amount(transfer),
                "token": transfer.token,
                "to_address": transfer.to_address,
                "attempts": transfer.attempts,
                "last_error": error,
                "admin_url": f"{settings.FRONTEND_URL.rstrip('/')}/admin/transfers/{transfer.id}",
            },
            about=transfer.id,
        )
        if transfer.kind == TransferKind.WITHDRAWAL and transfer.user_id is not None:
            NotificationSender(db).withdrawal_event(
                "withdrawal_failed", transfer.user_id, **_withdrawal_data(transfer)
            )
        logger.error(
            "Transfer %s FAILED after %d attempts: %s", transfer.id, transfer.attempts, error
        )
    else:
        transfer.status = TransferStatus.PENDING
        transfer.next_attempt_at = datetime.now(UTC) + timedelta(
            seconds=backoff_seconds(transfer.attempts)
        )
        report.retrying += 1
    await db.flush()


async def _poll(factory: Factory, transfer_id: uuid.UUID, report: SettlementReport) -> None:
    async with factory() as db:
        transfer = await db.get(Transfer, transfer_id, populate_existing=True)
        if transfer is None or transfer.status != TransferStatus.SUBMITTED:
            return
        if transfer.provider_ref is None:
            return
        status = await get_gateway(transfer.chain).transfers.get(
            db, TransferRef(transfer.chain, transfer.provider_ref, transfer.tx_hash)
        )
        if status.state == TransferState.CONFIRMED:
            if await confirm(db, transfer, fee=status.fee, tx_hash=status.tx_hash):
                report.confirmed += 1
        elif status.state == TransferState.FAILED:
            error = status.error or "rejected by the chain"
            if not await _hold_unreceivable(db, transfer, error):
                await _retry_or_fail(db, transfer.id, error, report, new_generation=True)
        await db.commit()


async def _hold_unreceivable(db: AsyncSession, transfer: Transfer, error: str) -> bool:
    """A rejected payout whose address can't receive the token waits (HELD) for the
    owner to fix the address, instead of burning its attempts."""
    if transfer.kind not in PAYOUT_KINDS:
        return False
    gateway = get_gateway(transfer.chain)
    readiness = await gateway.addresses.check_can_receive(
        db, transfer.to_address, gateway.config.token(transfer.token)
    )
    if readiness.status == ReadinessStatus.READY:
        return False
    moved = await transition(
        db,
        Transfer,
        transfer.id,
        TransferStatus.HELD,
        machine=TRANSFER_MACHINE,
        from_states={TransferStatus.SUBMITTED},
        values={
            "hold_reason": HOLD_PAYOUT_ADDRESS,
            "last_error": error,
            # The rejected send is dead: the next one needs a new provider key
            "generation": transfer.generation + 1,
            "provider_ref": None,
            "tx_hash": None,
        },
    )
    if moved:
        OutboxWriter.add(
            db,
            TRANSFER_HELD,
            aggregate_type="transfer",
            aggregate_id=transfer.id,
            payload={
                "transfer_id": str(transfer.id),
                "reason": HOLD_PAYOUT_ADDRESS,
                "detail": readiness.detail,
            },
        )
    return moved


async def run_settlement(
    *, factory: Factory = AsyncSessionLocal, limit: int = 100
) -> SettlementReport:
    """One worker pass: send what's due, then confirm what's submitted."""
    report = SettlementReport()
    for _ in range(limit):
        transfer_id = await _claim(factory, report.skipped)
        if transfer_id is None:
            break
        await _submit(factory, transfer_id, report)
    async with factory() as db:
        submitted = list(
            await db.scalars(
                select(Transfer.id)
                .where(Transfer.status == TransferStatus.SUBMITTED)
                .order_by(Transfer.submitted_at)
                .limit(limit)
            )
        )
    for transfer_id in submitted:
        try:
            await _poll(factory, transfer_id, report)
        except Exception:
            logger.exception("Polling transfer %s failed", transfer_id)
    return report


# ── Confirming ────────────────────────────────────────────────────────────────


async def confirm(
    db: AsyncSession, transfer: Transfer, *, fee: Money | None, tx_hash: str | None = None
) -> bool:
    """SUBMITTED → CONFIRMED with its ledger, gas, balance refresh and outbox event."""
    if fee is not None:
        # Gas in the units its balance is kept in (Arc: native USDC → the 6-decimal USDC)
        fee = get_gateway(transfer.chain).config.in_balance_units(fee, round_up=True)
    moved = await transition(
        db,
        Transfer,
        transfer.id,
        TransferStatus.CONFIRMED,
        machine=TRANSFER_MACHINE,
        from_states=IN_FLIGHT_STATUSES,
        values={
            "confirmed_at": datetime.now(UTC),
            "tx_hash": tx_hash or transfer.tx_hash,
            "gas_base": fee.amount_base if fee else None,
        },
    )
    if not moved:
        return False
    await db.refresh(transfer)
    if transfer.ledger_transaction_id is not None:
        await LedgerService(db).set_status(transfer.ledger_transaction_id, LedgerTxStatus.CONFIRMED)
    if fee is not None and fee.amount_base > 0:
        await _post_gas(db, transfer, fee)
    await refresh_wallet(db, transfer.from_custody_wallet_id)
    if transfer.gas_payer_custody_wallet_id is not None:
        await refresh_wallet(db, transfer.gas_payer_custody_wallet_id)
    await _after_confirmed(db, transfer)
    OutboxWriter.add(
        db,
        TRANSFER_CONFIRMED,
        aggregate_type="transfer",
        aggregate_id=transfer.id,
        payload={"transfer_id": str(transfer.id), "kind": transfer.kind.value},
    )
    return True


async def refresh_from_provider(db: AsyncSession, transfer: Transfer) -> None:
    """A provider said this transfer moved (a Circle outbound webhook): ask it now and
    confirm if it is final; anything else is left to the settlement worker's poll."""
    if transfer.status not in IN_FLIGHT_STATUSES or transfer.provider_ref is None:
        return
    status = await get_gateway(transfer.chain).transfers.get(
        db, TransferRef(transfer.chain, transfer.provider_ref, transfer.tx_hash)
    )
    if status.state == TransferState.CONFIRMED:
        await confirm(db, transfer, fee=status.fee, tx_hash=status.tx_hash)
    else:
        request_settlement()


async def confirm_by_tx_hash(db: AsyncSession, chain: Chain, tx_hash: str) -> Transfer | None:
    """The indexer saw one of our transfers land: confirm it (gas comes from the poll)."""
    transfer = await db.scalar(
        select(Transfer).where(Transfer.chain == chain, Transfer.tx_hash == tx_hash)
    )
    if transfer is None:
        return None
    if transfer.status in IN_FLIGHT_STATUSES and transfer.provider_ref is not None:
        status = await get_gateway(chain).transfers.get(
            db, TransferRef(chain, transfer.provider_ref, tx_hash)
        )
        if status.state == TransferState.CONFIRMED:
            await confirm(db, transfer, fee=status.fee, tx_hash=tx_hash)
    return transfer


async def _post_gas(db: AsyncSession, transfer: Transfer, fee: Money) -> None:
    wallet = await db.get(
        CustodyWallet, transfer.gas_payer_custody_wallet_id or transfer.from_custody_wallet_id
    )
    assert wallet is not None
    token = fee.token.symbol.value
    payer = await account(
        db,
        chain=wallet.chain,
        token=token,
        address=wallet.address,
        kind=LedgerAccountKind.CUSTODIAL,
        custody_wallet_id=wallet.id,
    )
    network = await account(
        db, chain=wallet.chain, token=token, address="network", kind=LedgerAccountKind.NETWORK
    )
    await LedgerService(db).post(
        LedgerTxType.GAS,
        chain=wallet.chain,
        token=token,
        postings=[Posting(payer, -fee.amount_base), Posting(network, fee.amount_base)],
        idempotency_key=f"gas:{transfer.id}",
        direction=LedgerDirection.OUTBOUND,
        tx_hash=transfer.tx_hash,
        metadata={"transfer_id": str(transfer.id)},
    )
    ledger_row = await db.scalar(
        select(LedgerTransaction).where(LedgerTransaction.idempotency_key == f"gas:{transfer.id}")
    )
    if ledger_row is not None:
        ledger_row.transfer_id = transfer.id


async def _after_confirmed(db: AsyncSession, transfer: Transfer) -> None:
    if transfer.kind == TransferKind.TRUSTLINE:
        wallet = await db.scalar(
            select(UserPlatformWallet).where(
                UserPlatformWallet.custody_wallet_id == transfer.from_custody_wallet_id
            )
        )
        if wallet is not None and wallet.activation_status == ActivationStatus.ACTIVATING:
            wallet.activation_status = ActivationStatus.ACTIVE
            wallet.activated_at = datetime.now(UTC)
            NotificationSender(db).wallet_event(
                "wallet_activated",
                wallet.user_id,
                chain=wallet.chain.value,
                address=wallet.custody_wallet.address,
            )
    elif transfer.kind == TransferKind.WITHDRAWAL and transfer.user_id is not None:
        NotificationSender(db).withdrawal_event(
            "withdrawal_completed", transfer.user_id, **_withdrawal_data(transfer)
        )


def _amount(transfer: Transfer) -> str:
    token = get_gateway(transfer.chain).config.token(transfer.token)
    return format_amount(Money(int(transfer.amount_base), token))


def _withdrawal_data(transfer: Transfer) -> dict[str, Any]:
    config = get_gateway(transfer.chain).config
    return {
        "transfer_id": transfer.id,
        "chain": transfer.chain.value,
        "token": transfer.token,
        "amount": _amount(transfer),
        "to_address": transfer.to_address,
        "explorer_url": config.explorer_url(transfer.tx_hash or ""),
    }


# ── Admin and holds ───────────────────────────────────────────────────────────


async def retry(db: AsyncSession, transfer_id: uuid.UUID, *, admin_id: uuid.UUID) -> bool:
    """FAILED → PENDING with fresh attempts (same provider key: the provider dedupes)."""
    moved = await transition(
        db,
        Transfer,
        transfer_id,
        TransferStatus.PENDING,
        machine=TRANSFER_MACHINE,
        from_states={TransferStatus.FAILED},
        values={
            "attempts": 0,
            "next_attempt_at": datetime.now(UTC),
            "approved_by_admin_id": admin_id,
        },
    )
    if moved:
        db.sync_session.info[_WAKE_REQUESTED] = True
    return moved


async def cancel(db: AsyncSession, transfer_id: uuid.UUID, *, admin_id: uuid.UUID | None) -> bool:
    """FAILED, HELD or PENDING → CANCELLED; the ledger hold is voided (FAILED)."""
    transfer = await db.get(Transfer, transfer_id, populate_existing=True, with_for_update=True)
    if transfer is None:
        return False
    moved = await transition(
        db,
        Transfer,
        transfer_id,
        TransferStatus.CANCELLED,
        machine=TRANSFER_MACHINE,
        from_states={TransferStatus.FAILED, TransferStatus.HELD, TransferStatus.PENDING},
        values={"approved_by_admin_id": admin_id},
    )
    if moved and transfer.ledger_transaction_id is not None:
        await LedgerService(db).set_status(transfer.ledger_transaction_id, LedgerTxStatus.FAILED)
    return moved


async def retarget(
    db: AsyncSession, transfer: Transfer, to_address: str, to_account: LedgerAccount
) -> None:
    """Give a HELD transfer its destination (and its ledger credit with it)."""
    if transfer.status != TransferStatus.HELD:
        raise TransferError("only a held transfer can change its destination")
    transfer.to_address = to_address
    if transfer.ledger_transaction_id is not None:
        await LedgerService(db).retarget(transfer.ledger_transaction_id, to_account)
    await db.flush()


async def release_hold(db: AsyncSession, transfer_id: uuid.UUID) -> bool:
    """HELD → PENDING once whatever it waited for is in place (fresh attempts)."""
    moved = await transition(
        db,
        Transfer,
        transfer_id,
        TransferStatus.PENDING,
        machine=TRANSFER_MACHINE,
        from_states={TransferStatus.HELD},
        values={"hold_reason": None, "attempts": 0, "next_attempt_at": datetime.now(UTC)},
    )
    if moved:
        db.sync_session.info[_WAKE_REQUESTED] = True
    return moved


def serialize_transfer(transfer: Transfer) -> dict[str, Any]:
    """A transfer for the API (amounts as decimal strings and base units)."""
    config = get_gateway(transfer.chain).config
    return {
        "id": str(transfer.id),
        "kind": transfer.kind.value,
        "status": transfer.status.value,
        "chain": transfer.chain.value,
        "token": transfer.token,
        "amount": _amount(transfer),
        "amountBase": str(int(transfer.amount_base)),
        "toAddress": transfer.to_address,
        "toRef": transfer.to_ref,
        "txHash": transfer.tx_hash,
        "explorerUrl": config.explorer_url(transfer.tx_hash or ""),
        "gasBase": str(int(transfer.gas_base)) if transfer.gas_base is not None else None,
        "attempts": transfer.attempts,
        "holdReason": transfer.hold_reason,
        "networkFeeBase": str(int(transfer.network_fee_base or 0)),
        "lastError": transfer.last_error,
        "invoiceId": str(transfer.invoice_id) if transfer.invoice_id else None,
        "jobId": str(transfer.job_id) if transfer.job_id else None,
        "userId": str(transfer.user_id) if transfer.user_id else None,
        "createdAt": transfer.created_at,
        "submittedAt": transfer.submitted_at,
        "confirmedAt": transfer.confirmed_at,
    }


__all__ = [
    "SETTLEMENT_TASK",
    "TRANSFER_CONFIRMED",
    "TRANSFER_HELD",
    "TRANSFER_MACHINE",
    "SettlementReport",
    "TransferError",
    "backoff_seconds",
    "cancel",
    "confirm",
    "confirm_by_tx_hash",
    "create_transfer",
    "gas_payer_for",
    "refresh_from_provider",
    "release_hold",
    "retarget",
    "retry",
    "run_settlement",
    "serialize_transfer",
]
