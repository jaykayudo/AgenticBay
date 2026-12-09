"""User platform wallets (D-38): custodial wallets users fund and pay from.

No wallet is created at sign-up: `create` makes one per chain on request.
Activating it is the user's job, and `refresh_activation` follows the chain:
- Arc: active at once.
- Solana: active when the USDC token account exists and there's SOL for gas.
- Stellar: once the account exists (it holds XLM), we open the USDC trustline
  with a TRUSTLINE transfer signed by our key and paid from the user's XLM; the
  wallet is ACTIVE when that confirms.

Withdrawals and payments check spendable and gas under a lock on the wallet row,
and create their transfer (with its ledger hold) inside that lock, so two
requests can't both spend the same money.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.platform_settings import (
    WALLETS_MIN_NATIVE_BALANCE,
    WALLETS_WITHDRAW_DAILY_LIMIT,
    platform_settings,
)
from app.core.redis import get_redis
from app.models.ledger import LedgerAccountKind, LedgerTxType
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.models.user_wallets import ActivationStatus, UserPlatformWallet
from app.models.users import User
from app.notifications.sender import NotificationSender
from app.payments.balances import polled, refresh_wallet, spendable
from app.payments.core.addresses import AddressFormatError
from app.payments.core.enums import Chain, ReadinessStatus
from app.payments.core.money import Money, MoneyError, format_amount, parse_amount
from app.payments.ledger import account
from app.payments.registry import enabled_chains, get_gateway
from app.payments.transfer_engine import create_transfer

logger = logging.getLogger(__name__)


class WalletError(ValueError):
    """A wallet request was refused; `code` says why."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


async def min_native(db: AsyncSession, chain: Chain) -> int:
    """Native balance a platform wallet needs for gas on `chain` (base units)."""
    minimums = await platform_settings.get(db, WALLETS_MIN_NATIVE_BALANCE)
    return int(minimums.get(chain.value, "0"))


def _native_shares_token(chain: Chain) -> bool:
    """Arc pays gas in USDC: gas and payments draw on the same balance."""
    config = get_gateway(chain).config
    return config.native_token.symbol == config.usdc.symbol


async def gas_status(db: AsyncSession, wallet: UserPlatformWallet) -> dict[str, Any]:
    """The native balance, the minimum, and whether the wallet is low on gas (R-10)."""
    config = get_gateway(wallet.chain).config
    native = config.native_token.symbol.value
    balance = await polled(db, wallet.custody_wallet_id, native)
    minimum = await min_native(db, wallet.chain)
    unit = config.usdc if _native_shares_token(wallet.chain) else config.native_token
    return {
        "token": native,
        "balance": format_amount(Money(balance, unit)),
        "minimum": format_amount(Money(minimum, unit)),
        "low": balance < minimum,
    }


async def platform_wallet(
    db: AsyncSession, user_id: uuid.UUID, chain: Chain, *, lock: bool = False
) -> UserPlatformWallet | None:
    """The user's wallet on `chain`, optionally locked for a spend."""
    stmt = select(UserPlatformWallet).where(
        UserPlatformWallet.user_id == user_id, UserPlatformWallet.chain == chain
    )
    if lock:
        stmt = stmt.with_for_update(of=UserPlatformWallet)
    wallet: UserPlatformWallet | None = await db.scalar(stmt)
    return wallet


async def create(db: AsyncSession, user: User, chain: Chain) -> UserPlatformWallet:
    """A new platform wallet on `chain` (one per chain); its address is to be funded."""
    if chain not in enabled_chains():
        raise WalletError("CHAIN_NOT_ENABLED", f"{chain.value} isn't enabled here.", 422)
    if await platform_wallet(db, user.id, chain) is not None:
        raise WalletError("WALLET_EXISTS", f"You already have a wallet on {chain.value}.")
    gateway = get_gateway(chain)
    ref = await gateway.wallets.create_wallet(
        db, label=f"user {user.id} {chain.value}", open_accounts=False
    )
    wallet = UserPlatformWallet(
        id=uuid.uuid4(),
        user_id=user.id,
        custody_wallet_id=ref.id,
        chain=chain,
        activation_status=ActivationStatus.AWAITING_FUNDING,
    )
    db.add(wallet)
    await db.flush()
    await db.refresh(wallet, ["custody_wallet"])
    await refresh_wallet(db, ref.id)
    await refresh_activation(db, wallet)
    NotificationSender(db).wallet_event(
        "wallet_created",
        user.id,
        chain=chain.value,
        address=ref.address,
        native_token=gateway.config.native_token.symbol.value,
        needs_usdc_account=chain != Chain.ARC,
    )
    return wallet


async def refresh_activation(db: AsyncSession, wallet: UserPlatformWallet) -> ActivationStatus:
    """Move the wallet towards ACTIVE as the chain allows (idempotent)."""
    if wallet.activation_status in (ActivationStatus.ACTIVE, ActivationStatus.FROZEN):
        return wallet.activation_status
    gateway = get_gateway(wallet.chain)
    address = wallet.custody_wallet.address
    usdc = gateway.config.usdc
    native = await polled(db, wallet.custody_wallet_id, gateway.config.native_token.symbol.value)
    can_receive = await gateway.addresses.check_can_receive(db, address, usdc)
    target: ActivationStatus | None = None
    if wallet.chain == Chain.ARC:
        target = ActivationStatus.ACTIVE
    elif wallet.chain == Chain.SOLANA:
        if can_receive.status == ReadinessStatus.READY and native > 0:
            target = ActivationStatus.ACTIVE
    elif wallet.chain == Chain.STELLAR:
        if can_receive.status == ReadinessStatus.READY:
            target = ActivationStatus.ACTIVE
        elif native > 0 and wallet.activation_status == ActivationStatus.AWAITING_FUNDING:
            await create_transfer(
                db,
                kind=TransferKind.TRUSTLINE,
                source=wallet.custody_wallet,
                token=usdc.symbol.value,
                to_address=address,
                to_ref=None,
                amount_base=0,
                idempotency_key=f"trustline:{wallet.id}",
                ledger_type=None,
                user_id=wallet.user_id,
            )
            wallet.activation_status = ActivationStatus.ACTIVATING
    if target == ActivationStatus.ACTIVE:
        wallet.activation_status = ActivationStatus.ACTIVE
        wallet.activated_at = datetime.now(UTC)
        NotificationSender(db).wallet_event(
            "wallet_activated", wallet.user_id, chain=wallet.chain.value, address=address
        )
    await db.flush()
    return wallet.activation_status


async def warn_low_gas(db: AsyncSession, wallet: UserPlatformWallet) -> bool:
    """Send `low_native_balance` once per low spell; True if sent now."""
    gas = await gas_status(db, wallet)
    key = f"wallets:low_gas:{wallet.id}"
    try:
        redis = await get_redis()
        if not gas["low"] or wallet.activation_status != ActivationStatus.ACTIVE:
            await redis.delete(key)
            return False
        if not await redis.set(key, "1", nx=True, ex=7 * 24 * 3600):
            return False
    except RedisError:
        return False
    NotificationSender(db).wallet_event(
        "low_native_balance",
        wallet.user_id,
        chain=wallet.chain.value,
        address=wallet.custody_wallet.address,
        native_token=gas["token"],
        balance=gas["balance"],
        minimum=gas["minimum"],
    )
    return True


async def ensure_can_spend(db: AsyncSession, wallet: UserPlatformWallet, amount_base: int) -> None:
    """The wallet is ACTIVE, holds `amount_base` spendable USDC, and has gas."""
    if wallet.activation_status != ActivationStatus.ACTIVE:
        raise WalletError(
            "WALLET_NOT_ACTIVE",
            f"Your {wallet.chain.value} wallet isn't active yet "
            f"({wallet.activation_status.value}).",
        )
    config = get_gateway(wallet.chain).config
    token = config.usdc.symbol.value
    gas = await min_native(db, wallet.chain)
    available = await spendable(db, wallet.custody_wallet_id, token)
    if _native_shares_token(wallet.chain):
        needed = amount_base + gas
        if available < needed:
            raise WalletError(
                "INSUFFICIENT_FUNDS",
                f"Not enough USDC: {format_amount(Money(max(available, 0), config.usdc))} "
                f"spendable, {format_amount(Money(needed, config.usdc))} needed with gas.",
            )
        return
    if available < amount_base:
        raise WalletError(
            "INSUFFICIENT_FUNDS",
            f"Not enough USDC: {format_amount(Money(max(available, 0), config.usdc))} spendable.",
        )
    native = await polled(db, wallet.custody_wallet_id, config.native_token.symbol.value)
    if native < gas:
        raise WalletError(
            "LOW_GAS",
            f"Not enough {config.native_token.symbol.value} for gas; send some to "
            f"{wallet.custody_wallet.address}.",
        )


MEMO_ID_MAX = 2**64 - 1
MEMO_TEXT_MAX_BYTES = 28


def withdrawal_memo(chain: Chain, to_ref: str | None) -> str | None:
    """A withdrawal's memo, checked (FE-31): Stellar only; a memo id (digits, a
    64-bit number) or a text memo of at most 28 bytes. None when not given."""
    if to_ref is None or not to_ref.strip():
        return None
    if chain != Chain.STELLAR:
        raise WalletError("MEMO_NOT_SUPPORTED", "Only Stellar withdrawals take a memo.", 422)
    memo = to_ref.strip()
    if memo.isdigit():
        if int(memo) > MEMO_ID_MAX:
            raise WalletError("INVALID_MEMO", "A memo id is at most 18446744073709551615.", 422)
        return str(int(memo))
    if len(memo.encode()) > MEMO_TEXT_MAX_BYTES:
        raise WalletError(
            "INVALID_MEMO", f"A text memo is at most {MEMO_TEXT_MAX_BYTES} bytes.", 422
        )
    return memo


async def daily_withdrawal(db: AsyncSession, user: User, chain: Chain) -> tuple[int | None, int]:
    """The chain's daily USDC withdrawal limit (None: no limit) and what the user
    withdrew in the last 24 hours, both in base units."""
    usdc = get_gateway(chain).config.usdc
    limits = await platform_settings.get(db, WALLETS_WITHDRAW_DAILY_LIMIT)
    limit = (limits.get(chain.value) or {}).get(usdc.symbol.value)
    since = datetime.now(UTC) - timedelta(days=1)
    used = await db.scalar(
        select(func.coalesce(func.sum(Transfer.amount_base), 0)).where(
            Transfer.user_id == user.id,
            Transfer.kind == TransferKind.WITHDRAWAL,
            Transfer.chain == chain,
            Transfer.status != TransferStatus.CANCELLED,
            Transfer.created_at >= since,
        )
    )
    return (int(limit) if limit is not None else None), int(used or 0)


async def withdraw_check(
    db: AsyncSession, user: User, wallet: UserPlatformWallet, to_address: str | None
) -> dict[str, Any]:
    """What the withdraw form checks as the user types: spendable, the daily limit
    left, gas, and whether the destination can receive USDC. Nothing is reserved."""
    gateway = get_gateway(wallet.chain)
    usdc = gateway.config.usdc
    limit, used = await daily_withdrawal(db, user, wallet.chain)
    available = max(await spendable(db, wallet.custody_wallet_id, usdc.symbol.value), 0)
    if _native_shares_token(wallet.chain):
        available = max(available - await min_native(db, wallet.chain), 0)
    address: dict[str, Any] | None = None
    if to_address:
        try:
            destination = gateway.addresses.validate(to_address)
        except AddressFormatError as exc:
            address = {"valid": False, "ready": False, "detail": str(exc)}
        else:
            if destination == wallet.custody_wallet.address:
                address = {"valid": False, "ready": False, "detail": "That's this wallet."}
            else:
                readiness = await gateway.addresses.check_can_receive(db, destination, usdc)
                address = {
                    "valid": True,
                    "ready": readiness.status == ReadinessStatus.READY,
                    "detail": readiness.detail or None,
                }
    return {
        "token": usdc.symbol.value,
        "spendable": format_amount(Money(available, usdc)),
        "dailyLimit": format_amount(Money(limit, usdc)) if limit is not None else None,
        "dailyLeft": format_amount(Money(max(limit - used, 0), usdc))
        if limit is not None
        else None,
        "gas": await gas_status(db, wallet),
        "active": wallet.activation_status == ActivationStatus.ACTIVE,
        "memo": wallet.chain == Chain.STELLAR,
        "address": address,
    }


async def withdraw(
    db: AsyncSession,
    user: User,
    wallet_id: uuid.UUID,
    *,
    to_address: str,
    amount: str,
    to_ref: str | None = None,
) -> Transfer:
    """A WITHDRAWAL transfer, checked and held under a lock on the wallet (GAP-WAL-08).
    `to_ref` is a Stellar memo (FE-31), sent with the payment."""
    wallet = await db.scalar(
        select(UserPlatformWallet)
        .where(UserPlatformWallet.id == wallet_id, UserPlatformWallet.user_id == user.id)
        .with_for_update(of=UserPlatformWallet)
    )
    if wallet is None:
        raise WalletError("NOT_FOUND", "Wallet not found.", 404)
    gateway = get_gateway(wallet.chain)
    usdc = gateway.config.usdc
    try:
        destination = gateway.addresses.validate(to_address)
    except AddressFormatError as exc:
        raise WalletError("INVALID_ADDRESS", str(exc), 422) from exc
    if destination == wallet.custody_wallet.address:
        raise WalletError("INVALID_ADDRESS", "That's this wallet's own address.", 422)
    try:
        money = parse_amount(amount, usdc)
    except MoneyError as exc:
        raise WalletError("INVALID_AMOUNT", str(exc), 422) from exc
    if money.amount_base <= 0:
        raise WalletError("INVALID_AMOUNT", "Withdraw a positive amount.", 422)
    memo = withdrawal_memo(wallet.chain, to_ref)
    readiness = await gateway.addresses.check_can_receive(db, destination, usdc)
    if readiness.status != ReadinessStatus.READY:
        raise WalletError("ADDRESS_NOT_READY", readiness.detail, 422)

    limit, today = await daily_withdrawal(db, user, wallet.chain)
    if limit is not None:
        if today + money.amount_base > limit:
            raise WalletError(
                "DAILY_LIMIT",
                f"That's over the daily withdrawal limit of "
                f"{format_amount(Money(int(limit), usdc))} USDC.",
            )
    await ensure_can_spend(db, wallet, money.amount_base)

    source = wallet.custody_wallet
    from_account = await account(
        db,
        chain=wallet.chain,
        token=usdc.symbol.value,
        address=source.address,
        kind=LedgerAccountKind.CUSTODIAL,
        custody_wallet_id=source.id,
        user_id=user.id,
    )
    to_account = await account(
        db,
        chain=wallet.chain,
        token=usdc.symbol.value,
        address=destination,
        kind=LedgerAccountKind.EXTERNAL,
        user_id=user.id,
    )
    transfer = await create_transfer(
        db,
        kind=TransferKind.WITHDRAWAL,
        source=source,
        token=usdc.symbol.value,
        to_address=destination,
        to_ref=memo,
        amount_base=money.amount_base,
        idempotency_key=f"withdrawal:{uuid.uuid4()}",
        ledger_type=LedgerTxType.WITHDRAWAL,
        from_account=from_account,
        to_account=to_account,
        user_id=user.id,
    )
    NotificationSender(db).withdrawal_event(
        "withdrawal_requested",
        user.id,
        transfer_id=transfer.id,
        chain=wallet.chain.value,
        token=usdc.symbol.value,
        amount=format_amount(money),
        to_address=destination,
        explorer_url="",
    )
    return transfer


async def serialize_wallet(db: AsyncSession, wallet: UserPlatformWallet) -> dict[str, Any]:
    """A platform wallet with balances, spendable USDC and gas guidance."""
    config = get_gateway(wallet.chain).config
    usdc = config.usdc
    balances = {}
    for symbol, token in config.tokens_by_symbol.items():
        unit = usdc if _native_shares_token(wallet.chain) and symbol == usdc.symbol.value else token
        balances[symbol] = format_amount(
            Money(max(await polled(db, wallet.custody_wallet_id, symbol), 0), unit)
        )
    available = await spendable(db, wallet.custody_wallet_id, usdc.symbol.value)
    return {
        "id": str(wallet.id),
        "chain": wallet.chain.value,
        "address": wallet.custody_wallet.address,
        "activationStatus": wallet.activation_status.value,
        "activatedAt": wallet.activated_at,
        "balances": balances,
        "spendable": format_amount(Money(max(available, 0), usdc)),
        "gas": await gas_status(db, wallet),
        "createdAt": wallet.created_at,
    }


__all__ = [
    "WalletError",
    "create",
    "daily_withdrawal",
    "ensure_can_spend",
    "gas_status",
    "min_native",
    "platform_wallet",
    "refresh_activation",
    "serialize_wallet",
    "warn_low_gas",
    "withdraw",
    "withdraw_check",
    "withdrawal_memo",
]
