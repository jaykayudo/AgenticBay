"""User wallets (Phase 8): platform wallets per chain, withdrawals, and wallet connect.

- `GET /wallets`: platform wallets with balances, spendable USDC and gas guidance
  (R-10), plus the external addresses the user connected.
- `POST /wallets/platform {chain}`: a new custodial wallet to fund (none at sign-up).
- `POST /wallets/platform/{id}/refresh`: poll its balances now (rate-limited).
- `POST /wallets/platform/{id}/withdraw {toAddress, amount, toRef?}`: a WITHDRAWAL
  transfer; `toRef` is a Stellar memo (FE-31).
- `POST /wallets/platform/{id}/withdraw/check {toAddress?}`: the withdraw form's live
  checks (spendable, the daily limit left, gas, the destination's readiness).
- `GET /wallets/platform/{id}/transactions`: everything in and out (FE-13).
- `GET /wallets/platform/{id}/transfers`: what left the wallet.
- `POST /wallets/connect/challenge` and `/verify`: prove an external address is yours.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.core.redis import get_redis
from app.dashboard.common import Page
from app.dashboard.wallet_history import EntryType, wallet_history
from app.indexers.base import DepositWriter
from app.indexers.registry import indexer_for
from app.market_data.hints import wallet_usd_hints
from app.models.transfers import Transfer
from app.models.user_wallets import UserConnectedAddress, UserPlatformWallet
from app.models.users import User
from app.payments import connect
from app.payments.balances import refresh_wallet
from app.payments.core.enums import Chain
from app.payments.matcher import match_for_address
from app.payments.platform_wallets import (
    WalletError,
    create,
    refresh_activation,
    serialize_wallet,
    withdraw,
    withdraw_check,
)
from app.payments.transfer_engine import serialize_transfer
from app.schemas.dashboard import (
    ChallengeRead,
    ConnectedAddressRead,
    PlatformWalletRead,
    TransferRead,
    WalletsRead,
    WalletTransactions,
    WithdrawCheckRead,
)

logger = logging.getLogger(__name__)
router = APIRouter(route_class=CommittingRoute, prefix="/wallets", tags=["wallets"])

REFRESH_COOLDOWN_SECONDS = 10


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class CreateWalletRequest(APIModel):
    chain: Chain


class WithdrawRequest(APIModel):
    to_address: str = Field(alias="toAddress", min_length=1, max_length=128)
    amount: str = Field(pattern=r"^(0|[1-9]\d*)(\.\d+)?$")
    # A Stellar memo: a memo id (digits) or text up to 28 bytes (FE-31)
    to_ref: str | None = Field(default=None, alias="toRef", max_length=64)


class WithdrawCheckRequest(APIModel):
    to_address: str | None = Field(default=None, alias="toAddress", max_length=128)


class ChallengeRequest(APIModel):
    chain: Chain
    address: str = Field(min_length=1, max_length=128)


class VerifyRequest(ChallengeRequest):
    signature: str = Field(min_length=1, max_length=1000)


def raise_wallet_error(exc: WalletError) -> NoReturn:
    """A wallet error as an HTTP error with its code."""
    raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


def serialize_connected(row: UserConnectedAddress) -> dict[str, Any]:
    """A connected external address."""
    return {
        "id": str(row.id),
        "chain": row.chain.value,
        "address": row.address,
        "verifiedAt": row.verified_at,
        "lastUsedAt": row.last_used_at,
    }


async def _with_hints(db: AsyncSession, wallet: UserPlatformWallet) -> dict[str, Any]:
    """The wallet with USD hints next to its native balances (Phase 20; display only)."""
    data = await serialize_wallet(db, wallet)
    data.update(await wallet_usd_hints(data["chain"], data["balances"]))
    return data


async def _own_wallet(db: AsyncSession, wallet_id: uuid.UUID, user: User) -> UserPlatformWallet:
    wallet = await db.get(UserPlatformWallet, wallet_id)
    if wallet is None or wallet.user_id != user.id:
        raise HTTPException(status_code=404, detail="Wallet not found.")
    return wallet


@router.get("", response_model=WalletsRead)
async def list_wallets(
    user: User = Depends(get_caller_user), db: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    """The caller's platform wallets and connected addresses."""
    wallets = await db.scalars(
        select(UserPlatformWallet)
        .where(UserPlatformWallet.user_id == user.id)
        .order_by(UserPlatformWallet.created_at)
    )
    connected = await db.scalars(
        select(UserConnectedAddress)
        .where(UserConnectedAddress.user_id == user.id)
        .order_by(UserConnectedAddress.verified_at)
    )
    return {
        "platform": [await _with_hints(db, w) for w in wallets],
        "connected": [serialize_connected(c) for c in connected],
    }


@router.post("/platform", status_code=201, response_model=PlatformWalletRead)
async def create_platform_wallet(
    payload: CreateWalletRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """A new platform wallet on the chain; fund its address to activate it."""
    try:
        wallet = await create(db, user, payload.chain)
    except WalletError as exc:
        raise_wallet_error(exc)
    await db.commit()
    return await _with_hints(db, wallet)


@router.post("/platform/{wallet_id}/refresh", response_model=PlatformWalletRead)
async def refresh_platform_wallet(
    wallet_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Look for deposits to the wallet, poll its balances and advance its activation
    (once per 10 s). Deposits are swept and matched here so a top-up shows at once,
    as the invoice payment hint does."""
    wallet = await _own_wallet(db, wallet_id, user)
    try:
        fresh = await (await get_redis()).set(
            f"wallets:refresh:{wallet.id}", "1", nx=True, ex=REFRESH_COOLDOWN_SECONDS
        )
    except RedisError:
        fresh = True
    if not fresh:
        raise HTTPException(
            status_code=429,
            detail={"code": "TOO_SOON", "message": "This wallet was refreshed moments ago."},
        )
    chain, address = wallet.chain, wallet.custody_wallet.address
    await db.rollback()  # no transaction held open while the sweep runs
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    indexer = indexer_for(chain, factory)
    if indexer is not None:
        try:
            await indexer.sweep(DepositWriter(factory))
        except Exception:
            logger.exception("Wallet refresh sweep failed for wallet %s", wallet_id)
    await match_for_address(chain, address, factory=factory)
    # The rollback expired the row: load it again (no lazy loads under asyncio)
    fresh = await db.get(UserPlatformWallet, wallet_id, populate_existing=True)
    assert fresh is not None
    wallet = fresh
    await refresh_wallet(db, wallet.custody_wallet_id)
    await refresh_activation(db, wallet)
    await db.commit()
    return await _with_hints(db, wallet)


@router.post("/platform/{wallet_id}/withdraw", status_code=202, response_model=TransferRead)
async def withdraw_from_wallet(
    wallet_id: uuid.UUID,
    payload: WithdrawRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Send USDC from the wallet to an address (daily limit; checked under a lock)."""
    try:
        transfer = await withdraw(
            db,
            user,
            wallet_id,
            to_address=payload.to_address,
            amount=payload.amount,
            to_ref=payload.to_ref,
        )
    except WalletError as exc:
        raise_wallet_error(exc)
    await db.commit()
    return serialize_transfer(transfer)


@router.post("/platform/{wallet_id}/withdraw/check", response_model=WithdrawCheckRead)
async def check_withdrawal(
    wallet_id: uuid.UUID,
    payload: WithdrawCheckRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """What a withdrawal would be checked against, before sending it: spendable, the
    daily limit left, gas, and whether `toAddress` can receive USDC. Reserves nothing."""
    wallet = await _own_wallet(db, wallet_id, user)
    return await withdraw_check(db, user, wallet, payload.to_address)


@router.get("/platform/{wallet_id}/transactions", response_model=WalletTransactions)
async def list_wallet_transactions(
    wallet_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
    entry_type: EntryType | None = Query(default=None, alias="type"),
    token: str | None = Query(default=None, max_length=16),
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The wallet's history, newest first: top-ups, withdrawals, invoice payments,
    refunds into the wallet and its activation (FE-13)."""
    wallet = await _own_wallet(db, wallet_id, user)
    return await wallet_history(db, wallet, Page(page, page_size), kind=entry_type, token=token)


@router.get("/platform/{wallet_id}/transfers", response_model=list[TransferRead])
async def list_wallet_transfers(
    wallet_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Payments, withdrawals and trustline operations from the wallet, newest first."""
    wallet = await _own_wallet(db, wallet_id, user)
    rows = await db.scalars(
        select(Transfer)
        .where(Transfer.from_custody_wallet_id == wallet.custody_wallet_id)
        .order_by(Transfer.created_at.desc())
        .limit(100)
    )
    return [serialize_transfer(t) for t in rows]


@router.post("/connect/challenge", response_model=ChallengeRead)
async def connect_challenge(
    payload: ChallengeRequest, user: User = Depends(get_caller_user)
) -> dict[str, str]:
    """A one-time message to sign with the wallet (valid five minutes)."""
    try:
        return await connect.challenge(user.id, payload.chain, payload.address)
    except WalletError as exc:
        raise_wallet_error(exc)


@router.post("/connect/verify", status_code=201, response_model=ConnectedAddressRead)
async def connect_verify(
    payload: VerifyRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Check the signed challenge and remember the address as the user's."""
    try:
        row = await connect.verify(db, user.id, payload.chain, payload.address, payload.signature)
    except WalletError as exc:
        raise_wallet_error(exc)
    await db.commit()
    return serialize_connected(row)


@router.delete("/connect/{connected_id}", status_code=204)
async def disconnect(
    connected_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    """Forget a connected address."""
    row = await db.get(UserConnectedAddress, connected_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="Address not found.")
    await db.delete(row)
    await db.commit()
