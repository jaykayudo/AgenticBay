"""Admin views and actions for the transfer engine and user wallets (Phase 8).

FINANCE and SUPERADMIN: the transfer queue (retry or cancel failed transfers,
audited), user platform wallets with balances, withdrawals, and reconciliation
drift. Every role reads one user's wallets and connected addresses (OPS supports
users).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import audit
from app.admin.deps import AdminContext, require_admin
from app.api.deps import get_session
from app.api.routes.wallet import serialize_connected
from app.api.routing import CommittingRoute
from app.models.admin import AdminRole
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.models.user_wallets import UserConnectedAddress, UserPlatformWallet
from app.models.users import User
from app.payments.approvals import on_transfer_cancelled
from app.payments.balances import find_drift
from app.payments.core.enums import Chain
from app.payments.platform_wallets import serialize_wallet
from app.payments.transfer_engine import cancel, retry, serialize_transfer

router = APIRouter(route_class=CommittingRoute, prefix="/admin", tags=["admin"])

any_admin = require_admin()
money_admin = require_admin(AdminRole.FINANCE, AdminRole.SUPERADMIN)


class ReasonRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


@router.get("/transfers")
async def list_transfers(
    status: TransferStatus | None = None,
    kind: TransferKind | None = None,
    chain: Chain | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Transfers, newest first (filter FAILED for the ones that need you)."""
    del admin
    stmt = select(Transfer).order_by(Transfer.created_at.desc())
    if status is not None:
        stmt = stmt.where(Transfer.status == status)
    if kind is not None:
        stmt = stmt.where(Transfer.kind == kind)
    if chain is not None:
        stmt = stmt.where(Transfer.chain == chain)
    return [serialize_transfer(t) for t in await db.scalars(stmt.offset(offset).limit(limit))]


async def _act(
    db: AsyncSession, admin: AdminContext, transfer_id: uuid.UUID, action: str, reason: str
) -> dict[str, Any]:
    transfer = await db.get(Transfer, transfer_id)
    if transfer is None:
        raise HTTPException(status_code=404, detail="Transfer not found.")
    before = transfer.status.value
    if action == "retry":
        done = await retry(db, transfer_id, admin_id=admin.admin.id)
    else:
        done = await cancel(db, transfer_id, admin_id=admin.admin.id)
        if done:
            await on_transfer_cancelled(db, transfer_id)
    if not done:
        raise HTTPException(status_code=409, detail=f"A {before} transfer can't be {action}ed.")
    audit.record(
        db,
        actor_id=admin.admin.id,
        action=f"transfer.{action}",
        target_type="transfer",
        target_id=transfer_id,
        before={"status": before},
        after={"reason": reason},
        ip=admin.ip,
    )
    await db.commit()
    refreshed = await db.get(Transfer, transfer_id, populate_existing=True)
    assert refreshed is not None
    return serialize_transfer(refreshed)


@router.post("/transfers/{transfer_id}/retry")
async def retry_transfer(
    transfer_id: uuid.UUID,
    payload: ReasonRequest,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Put a FAILED transfer back in the queue (the provider dedupes a resent one)."""
    return await _act(db, admin, transfer_id, "retry", payload.reason)


@router.post("/transfers/{transfer_id}/cancel")
async def cancel_transfer(
    transfer_id: uuid.UUID,
    payload: ReasonRequest,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Cancel a FAILED, HELD or PENDING transfer; its ledger hold is voided."""
    return await _act(db, admin, transfer_id, "cancel", payload.reason)


@router.get("/withdrawals")
async def list_withdrawals(
    status: TransferStatus | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Withdrawals from user platform wallets, newest first."""
    del admin
    stmt = select(Transfer).where(Transfer.kind == TransferKind.WITHDRAWAL)
    if status is not None:
        stmt = stmt.where(Transfer.status == status)
    rows = await db.scalars(stmt.order_by(Transfer.created_at.desc()).limit(limit))
    return [serialize_transfer(t) for t in rows]


@router.get("/platform-wallets")
async def list_platform_wallets(
    chain: Chain | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """User platform wallets with their polled balances, newest first."""
    del admin
    stmt = select(UserPlatformWallet).order_by(UserPlatformWallet.created_at.desc())
    if chain is not None:
        stmt = stmt.where(UserPlatformWallet.chain == chain)
    out = []
    for wallet in await db.scalars(stmt.offset(offset).limit(limit)):
        out.append({**await serialize_wallet(db, wallet), "userId": str(wallet.user_id)})
    return out


@router.get("/reconciliation")
async def reconciliation(
    admin: AdminContext = Depends(money_admin), db: AsyncSession = Depends(get_session)
) -> list[dict[str, Any]]:
    """Custodial addresses whose ledger balance differs from the chain's, right now."""
    del admin
    return [
        {
            "custodyWalletId": str(d.custody_wallet_id),
            "chain": d.chain,
            "token": d.token,
            "address": d.address,
            "ledgerBase": str(d.ledger),
            "polledBase": str(d.polled),
            "differenceBase": str(d.difference),
        }
        for d in await find_drift(db)
    ]


@router.get("/users/{user_id}/wallets")
async def user_wallets(
    user_id: uuid.UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """One user's platform wallets and connected addresses."""
    del admin
    if await db.get(User, user_id) is None:
        raise HTTPException(status_code=404, detail="User not found.")
    wallets = await db.scalars(
        select(UserPlatformWallet).where(UserPlatformWallet.user_id == user_id)
    )
    connected = await db.scalars(
        select(UserConnectedAddress).where(UserConnectedAddress.user_id == user_id)
    )
    return {
        "platform": [await serialize_wallet(db, w) for w in wallets],
        "connected": [serialize_connected(c) for c in connected],
    }
