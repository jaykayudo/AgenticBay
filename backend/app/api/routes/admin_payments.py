"""Admin views and actions for invoices, deposits, network fees and indexers (Phase 7).

- Invoices: every role reads (search by exact id or by transaction hash; detail
  with items, deposit target, deposits and ledger).
- Deposits queue (orphan and late deposits): FINANCE and SUPERADMIN, with
  "attach to invoice" (orphans) and "mark resolved", both audited.
- Network fees: FINANCE and SUPERADMIN, audited, with the 30-day average actual gas.
- Indexer status: every role reads.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import audit
from app.admin.deps import AdminContext, require_admin
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.dashboard.invoices import invoice_detail, serialize_deposit
from app.indexers import cursors, heartbeat
from app.indexers.registry import build_indexers
from app.market_data import ATTRIBUTION
from app.market_data.suggestions import suggested_network_fees
from app.models.admin import AdminRole
from app.models.deposits import ChainDeposit, DepositMatchStatus, SimulatedDepositDetail
from app.models.invoices import Invoice, InvoiceDepositTarget, InvoiceStatus
from app.models.ledger import LedgerTransaction
from app.models.network_fees import NetworkFee
from app.payments.core.enums import Chain
from app.payments.invoices import serialize_invoice
from app.payments.matcher import AttachError, attach_orphan
from app.payments.network_fees import (
    NetworkFeeError,
    average_gas_30d,
    invalidate,
    serialize_fee,
    set_network_fee,
)
from app.sessions.outbound import Outbound

router = APIRouter(route_class=CommittingRoute, prefix="/admin", tags=["admin"])

any_admin = require_admin()
money_admin = require_admin(AdminRole.FINANCE, AdminRole.SUPERADMIN)


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class AttachRequest(APIModel):
    invoice_id: uuid.UUID = Field(alias="invoiceId")
    note: str = Field(min_length=1, max_length=2000)


class ResolveRequest(APIModel):
    note: str = Field(min_length=1, max_length=2000)


class NetworkFeeRequest(APIModel):
    amount_base: str = Field(alias="amountBase", pattern=r"^\d+$")
    is_active: bool = Field(default=True, alias="isActive")
    reason: str = Field(min_length=1, max_length=1000)


def serialize_ledger_tx(tx: LedgerTransaction) -> dict[str, Any]:
    """A ledger transaction with its entries (base-unit strings)."""
    return {
        "id": str(tx.id),
        "type": tx.type.value,
        "status": tx.status.value,
        "chain": tx.chain.value,
        "token": tx.token,
        "direction": tx.direction_hint.value,
        "txHash": tx.tx_hash,
        "explorerUrl": tx.explorer_url,
        "createdAt": tx.created_at,
        "confirmedAt": tx.confirmed_at,
        "metadata": tx.tx_metadata,
        "entries": [
            {
                "accountId": str(e.account_id),
                "address": e.account.address,
                "subRef": e.account.sub_ref,
                "kind": e.account.kind.value,
                "amountBase": str(int(e.amount_base)),
            }
            for e in tx.entries
        ],
    }


# ── Invoices ──────────────────────────────────────────────────────────────────


@router.get("/invoices")
async def list_invoices(
    status: InvoiceStatus | None = None,
    chain: Chain | None = None,
    q: str | None = Query(default=None, description="An exact invoice id or a transaction hash"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Invoices, newest first."""
    del admin
    stmt = select(Invoice).order_by(Invoice.created_at.desc())
    if status is not None:
        stmt = stmt.where(Invoice.status == status)
    if chain is not None:
        stmt = stmt.where(Invoice.chain == chain)
    if q:
        term = q.strip()
        try:
            stmt = stmt.where(Invoice.id == uuid.UUID(term))
        except ValueError:
            by_deposit = select(ChainDeposit.invoice_id).where(ChainDeposit.tx_hash == term)
            by_ledger = select(LedgerTransaction.invoice_id).where(
                LedgerTransaction.tx_hash == term
            )
            stmt = stmt.where(or_(Invoice.id.in_(by_deposit), Invoice.id.in_(by_ledger)))
    rows = await db.scalars(stmt.offset(offset).limit(limit))
    return [serialize_invoice(i) for i in rows]


@router.get("/invoices/{invoice_id}")
async def get_invoice(
    invoice_id: uuid.UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """An invoice with its items, deposit target, deposits and ledger transactions."""
    del admin
    invoice = await db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    data = await invoice_detail(db, invoice)
    ledger = await db.scalars(
        select(LedgerTransaction)
        .where(LedgerTransaction.invoice_id == invoice_id)
        .order_by(LedgerTransaction.created_at)
    )
    data["ledger"] = [serialize_ledger_tx(tx) for tx in ledger]
    return data


# ── Deposits queue ────────────────────────────────────────────────────────────


@router.get("/deposits")
async def list_deposits(
    status: DepositMatchStatus | None = None,
    resolved: bool = False,
    chain: Chain | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Orphan and late deposits (or any one status), oldest first."""
    del admin
    stmt = select(ChainDeposit).order_by(ChainDeposit.block_time)
    if status is not None:
        stmt = stmt.where(ChainDeposit.match_status == status)
    else:
        stmt = stmt.where(
            ChainDeposit.match_status.in_((DepositMatchStatus.ORPHAN, DepositMatchStatus.LATE))
        )
    stmt = stmt.where(
        ChainDeposit.resolved_at.is_not(None) if resolved else ChainDeposit.resolved_at.is_(None)
    )
    if chain is not None:
        stmt = stmt.where(ChainDeposit.chain == chain)
    rows = list(await db.scalars(stmt.offset(offset).limit(limit)))
    details = {
        d.deposit_id: d
        for d in await db.scalars(
            select(SimulatedDepositDetail).where(
                SimulatedDepositDetail.deposit_id.in_([r.id for r in rows])
            )
        )
    }
    out = []
    for row in rows:
        item = serialize_deposit(row)
        item["resolvedAt"] = row.resolved_at
        item["resolutionNote"] = row.resolution_note
        detail = details.get(row.id)
        item["simulated"] = (
            {
                "createdBy": str(detail.created_by) if detail.created_by else None,
                "scenario": detail.scenario,
            }
            if detail
            else None
        )
        out.append(item)
    return out


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


@router.get("/deposits/{deposit_id}/candidates")
async def deposit_candidates(
    deposit_id: uuid.UUID,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Invoices this deposit could be attached to: paid to its address on its chain and token,
    closest in amount and then in time first (at most 20)."""
    del admin
    deposit = await db.get(ChainDeposit, deposit_id)
    if deposit is None:
        raise HTTPException(status_code=404, detail="Deposit not found.")
    rows = list(
        await db.scalars(
            select(Invoice)
            .join(InvoiceDepositTarget, InvoiceDepositTarget.invoice_id == Invoice.id)
            .where(
                Invoice.chain == deposit.chain,
                Invoice.token == deposit.token,
                InvoiceDepositTarget.address == deposit.to_address,
            )
            .limit(200)
        )
    )
    amount = int(deposit.amount_base)
    when = _aware(deposit.block_time)

    def distance(invoice: Invoice) -> tuple[int, float]:
        owed = int(invoice.total_base) - int(invoice.received_base)
        created = _aware(invoice.created_at) if invoice.created_at else when
        return abs(owed - amount), abs((created - when).total_seconds())

    rows.sort(key=distance)
    return [
        {
            **serialize_invoice(i),
            "outstandingBase": str(int(i.total_base) - int(i.received_base)),
            "exactAmount": int(i.total_base) - int(i.received_base) == amount,
        }
        for i in rows[:20]
    ]


@router.post("/deposits/{deposit_id}/attach")
async def attach_deposit(
    deposit_id: uuid.UUID,
    payload: AttachRequest,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Attach an orphan deposit to an invoice paid at the same address (audited)."""
    out = Outbound(db)
    try:
        outcome = await attach_orphan(
            db, out, deposit_id, payload.invoice_id, admin_id=admin.admin.id, note=payload.note
        )
    except AttachError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="deposit.attach",
        target_type="deposit",
        target_id=deposit_id,
        before={"matchStatus": DepositMatchStatus.ORPHAN.value},
        after={
            "invoiceId": str(payload.invoice_id),
            "matchStatus": outcome.match_status.value if outcome.match_status else None,
            "note": payload.note,
        },
        ip=admin.ip,
    )
    await db.commit()
    await out.flush()
    deposit = await db.get(ChainDeposit, deposit_id, populate_existing=True)
    assert deposit is not None
    return serialize_deposit(deposit)


@router.post("/deposits/{deposit_id}/resolve")
async def resolve_deposit(
    deposit_id: uuid.UUID,
    payload: ResolveRequest,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Take a deposit off the queue with a note (for example refunded by hand; audited)."""
    deposit = await db.get(ChainDeposit, deposit_id, with_for_update=True)
    if deposit is None:
        raise HTTPException(status_code=404, detail="Deposit not found.")
    if deposit.match_status not in (DepositMatchStatus.ORPHAN, DepositMatchStatus.LATE):
        raise HTTPException(status_code=409, detail="Only orphan and late deposits are queued.")
    if deposit.resolved_at is not None:
        raise HTTPException(status_code=409, detail="The deposit is already resolved.")
    deposit.resolved_at = datetime.now(UTC)
    deposit.resolved_by = admin.admin.id
    deposit.resolution_note = payload.note
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="deposit.resolve",
        target_type="deposit",
        target_id=deposit_id,
        before={"matchStatus": deposit.match_status.value, "resolved": False},
        after={"resolved": True, "note": payload.note},
        ip=admin.ip,
    )
    await db.commit()
    return {**serialize_deposit(deposit), "resolvedAt": deposit.resolved_at}


# ── Network fees ──────────────────────────────────────────────────────────────


@router.get("/network-fees")
async def list_network_fees(
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Every network fee, the 30-day average gas actually paid per chain, and a suggested
    fee from that gas and current prices (Phase 20: a suggestion only, never applied)."""
    del admin
    rows = await db.scalars(select(NetworkFee).order_by(NetworkFee.chain, NetworkFee.token))
    suggested = await suggested_network_fees(db)
    priced = any(s.get("priceAsOf") for s in suggested.values())
    return {
        "fees": [serialize_fee(r) for r in rows],
        "averageGas30d": await average_gas_30d(db),
        "suggested": suggested,
        "attribution": ATTRIBUTION if priced else None,
    }


@router.put("/network-fees/{chain}/{token}")
async def put_network_fee(
    chain: Chain,
    token: str,
    payload: NetworkFeeRequest,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Create or change a fee (kept in history and audited; new invoices use it)."""
    token = token.upper()
    before = await db.scalar(
        select(NetworkFee).where(NetworkFee.chain == chain, NetworkFee.token == token)
    )
    before_view = serialize_fee(before) if before is not None else None
    try:
        row = await set_network_fee(
            db,
            chain=chain,
            token=token,
            amount_base=int(payload.amount_base),
            is_active=payload.is_active,
            by=admin.admin.id,
            reason=payload.reason,
        )
    except NetworkFeeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    after_view = serialize_fee(row)
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="network_fee.update",
        target_type="network_fee",
        target_id=f"{chain.value}/{token}",
        before=before_view,
        after={**after_view, "reason": payload.reason},
        ip=admin.ip,
    )
    await db.commit()
    await invalidate(chain, token)
    return after_view


# ── Indexers ──────────────────────────────────────────────────────────────────


@router.get("/indexers")
async def indexer_status(
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Each indexer's last heartbeat (and whether it's stale) and stream cursor."""
    del admin
    stored = {(c.indexer, c.stream_key): c for c in await cursors.all_cursors(db)}
    out = []
    for indexer in build_indexers():
        state = await heartbeat.health(indexer)
        cursor = stored.get((indexer.name, indexer.chain.value))
        out.append(
            {
                "name": indexer.name,
                "chain": indexer.chain.value,
                "lastHeartbeat": state.last_beat,
                "stale": state.stale,
                "thresholdSeconds": state.threshold_seconds,
                "cursor": cursor.cursor if cursor else None,
                "cursorUpdatedAt": cursor.updated_at if cursor else None,
            }
        )
    return out
