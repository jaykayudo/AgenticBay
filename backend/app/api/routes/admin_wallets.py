"""Admin views of the chain layer (Phase 6): payout addresses, platform and escrow wallets.

Every role reads payout addresses and their readiness history (OPS supports owners) and
the per-chain setup status (the console's banner); FINANCE and SUPERADMIN see the
platform and escrow wallets; SUPERADMIN creates them (fresh TOTP step-up, audited).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import audit
from app.admin.deps import AdminContext, require_admin, require_step_up
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.models.admin import AdminRole
from app.models.agents import Agent
from app.models.payments import CustodyWallet, PlatformWallet
from app.models.wallets import EscrowWallet
from app.payments.core.enums import Chain
from app.payments.custody.service import bootstrap_escrow, bootstrap_platform, fund_simulated_gas
from app.payments.payout import address_history, readiness_history, serialize_payout_address
from app.payments.platform_setup import setup_status
from app.payments.registry import ChainConfigError, ChainUnavailableError, enabled_chains

router = APIRouter(route_class=CommittingRoute, prefix="/admin", tags=["admin"])

any_admin = require_admin()
money_admin = require_admin(AdminRole.FINANCE, AdminRole.SUPERADMIN)
superadmin = require_admin(AdminRole.SUPERADMIN)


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


@router.get("/setup-status")
async def platform_setup_status(
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Each enabled chain's network fee, platform wallets and escrow, with what's missing:
    the console shows a danger banner until every chain is ready."""
    del admin
    return await setup_status(db)


async def _custody_of(db: AsyncSession, custody_wallet_id: uuid.UUID) -> dict[str, Any]:
    # Fetched, not `wallet.custody_wallet`: a just-created row would lazy-load (async).
    wallet = await db.get(CustodyWallet, custody_wallet_id)
    assert wallet is not None
    return _custody(wallet)


def _enabled(chain: Chain) -> None:
    if chain not in enabled_chains():
        raise HTTPException(status.HTTP_409_CONFLICT, f"{chain.value} isn't enabled here.")


@router.post("/wallets/platform/{chain}", status_code=status.HTTP_201_CREATED)
async def create_platform_wallets(
    chain: Chain,
    role: AdminContext = Depends(superadmin),
    admin: AdminContext = Depends(require_step_up),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Create the chain's FEES and GAS wallets, whichever is missing (idempotent). On a
    simulated chain the GAS wallet is topped up from the faucet; real ones are funded by hand."""
    del role
    _enabled(chain)
    try:
        wallets = await bootstrap_platform(db, chain)
        funded = await fund_simulated_gas(db, chain, wallets)
    except (ChainConfigError, ChainUnavailableError) as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    rows = [
        {"id": str(w.id), "purpose": w.purpose.value, **await _custody_of(db, w.custody_wallet_id)}
        for w in wallets
    ]
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="wallets.bootstrap_platform",
        target_type="chain",
        target_id=None,
        before=None,
        after={"chain": chain.value, "wallets": rows, "simulatedGasFunded": funded},
        ip=admin.ip,
    )
    return {"chain": chain.value, "platform": rows, "simulatedGasFunded": funded}


class EscrowCreateRequest(BaseModel):
    count: int = Field(default=1, ge=1, le=20)


@router.post("/wallets/escrow/{chain}", status_code=status.HTTP_201_CREATED)
async def create_escrow_wallets(
    chain: Chain,
    payload: EscrowCreateRequest,
    role: AdminContext = Depends(superadmin),
    admin: AdminContext = Depends(require_step_up),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Add `count` pooled escrow addresses (Arc, Solana), or create the chain's shared
    escrow account (Stellar; `count` is ignored)."""
    del role
    _enabled(chain)
    try:
        escrow = await bootstrap_escrow(db, chain, payload.count)
    except (ChainConfigError, ChainUnavailableError) as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    rows = [
        {"id": str(e.id), "kind": e.escrow_kind.value, **await _custody_of(db, e.custody_wallet_id)}
        for e in escrow
    ]
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="wallets.bootstrap_escrow",
        target_type="chain",
        target_id=None,
        before=None,
        after={"chain": chain.value, "count": payload.count, "escrow": rows},
        ip=admin.ip,
    )
    return {"chain": chain.value, "escrow": rows}
