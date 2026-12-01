"""Admin views of the chain layer (Phase 6): payout addresses, platform and escrow wallets.

Every role reads payout addresses and their readiness history (OPS supports owners);
FINANCE and SUPERADMIN see the platform and escrow wallets. Balances come in Phase 8.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.deps import AdminContext, require_admin
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.models.admin import AdminRole
from app.models.agents import Agent
from app.models.payments import CustodyWallet, PlatformWallet
from app.models.wallets import EscrowWallet
from app.payments.payout import address_history, readiness_history, serialize_payout_address

router = APIRouter(route_class=CommittingRoute, prefix="/admin", tags=["admin"])

any_admin = require_admin()
money_admin = require_admin(AdminRole.FINANCE, AdminRole.SUPERADMIN)


@router.get("/agents/{agent_id}/payout-addresses")
async def agent_payout_addresses(
    agent_id: uuid.UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Every payout address the agent had, each with its readiness checks."""
    del admin
    if await db.get(Agent, agent_id) is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    out = []
    for payout in await address_history(db, agent_id):
        checks = await readiness_history(db, payout.id)
        out.append(
            {
                **serialize_payout_address(payout),
                "createdByUserId": str(payout.created_by_user_id)
                if payout.created_by_user_id
                else None,
                "checks": [
                    {"status": c.status.value, "detail": c.detail, "checkedAt": c.checked_at}
                    for c in checks
                ],
            }
        )
    return out


def _custody(wallet: CustodyWallet) -> dict[str, Any]:
    return {
        "custodyWalletId": str(wallet.id),
        "chain": wallet.chain.value,
        "provider": wallet.provider.value,
        "address": wallet.address,
        "custodyStatus": wallet.status.value,
    }


@router.get("/wallets")
async def platform_and_escrow_wallets(
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Platform (FEES, GAS) and escrow wallets with their addresses and status."""
    del admin
    platform = await db.scalars(select(PlatformWallet).order_by(PlatformWallet.chain))
    escrow = await db.scalars(select(EscrowWallet).order_by(EscrowWallet.created_at))
    return {
        "platform": [
            {"id": str(p.id), "purpose": p.purpose.value, **_custody(p.custody_wallet)}
            for p in platform
        ],
        "escrow": [
            {
                "id": str(e.id),
                "kind": e.escrow_kind.value,
                "status": e.status.value,
                "lockedInvoiceId": str(e.locked_invoice_id) if e.locked_invoice_id else None,
                "lockedAt": e.locked_at,
                "cooldownUntil": e.cooldown_until,
                "timesUsed": e.times_used,
                "nextMuxedId": e.next_muxed_id,
                **_custody(e.custody_wallet),
            }
            for e in escrow
        ],
    }
