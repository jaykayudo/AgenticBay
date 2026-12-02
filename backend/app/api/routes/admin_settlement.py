"""Admin money screens (Phase 9, D-53, D-60).

- Dispute resolution: FINANCE or SUPERADMIN (the service checks the role again).
- Approvals: FINANCE or SUPERADMIN request; a different SUPERADMIN approves with a
  fresh TOTP step-up (`X-Admin-Step-Up`); a SUPERADMIN rejects, or the requester
  withdraws their own.
- Treasury addresses: SUPERADMIN adds and removes.
- Gas funding (FEES → GAS): FINANCE or SUPERADMIN, no approval.
- Held and unclaimed refunds, approvals, treasury addresses and the fee and gas
  report: every role reads (OPS read-only).

Every write is audited.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import audit
from app.admin.deps import AdminContext, AdminForbiddenError, require_admin, require_step_up
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.models.admin import AdminRole
from app.models.approvals import ApprovalKind, ApprovalRequest, ApprovalStatus, TreasuryAddress
from app.models.disputes import Dispute, DisputeOutcome
from app.models.invoices import Invoice
from app.models.ledger import LedgerAccount, LedgerAccountKind
from app.models.payments import PlatformWallet, PlatformWalletPurpose
from app.models.transfers import HOLD_REFUND_ADDRESS, Transfer, TransferStatus
from app.payments import approvals
from app.payments.accounts import UNCLAIMED_PREFIX
from app.payments.alerts import fee_report
from app.payments.approvals import ApprovalError
from app.payments.core.enums import Chain
from app.payments.invoices import money
from app.payments.ledger import available
from app.payments.release import plan_resolution, resolve_dispute
from app.payments.transfer_engine import serialize_transfer
from app.sessions.disputes import serialize_dispute
from app.sessions.errors import SessionError
from app.sessions.outbound import Outbound

router = APIRouter(route_class=CommittingRoute, prefix="/admin", tags=["admin"])

any_admin = require_admin()
money_admin = require_admin(AdminRole.FINANCE, AdminRole.SUPERADMIN)
superadmin = require_admin(AdminRole.SUPERADMIN)


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class ResolveRequest(APIModel):
    outcome: DisputeOutcome
    agent_amount: str = Field(alias="agentAmount", pattern=r"^(0|[1-9]\d*)(\.\d+)?$")
    user_amount: str = Field(alias="userAmount", pattern=r"^(0|[1-9]\d*)(\.\d+)?$")
    note: str = Field(min_length=1, max_length=4000)


class ApprovalCreate(APIModel):
    kind: ApprovalKind
    payload: dict[str, Any]
    reason: str = Field(min_length=1, max_length=2000)


class RejectRequest(APIModel):
    note: str = Field(min_length=1, max_length=2000)


class TreasuryCreate(APIModel):
    chain: Chain
    token: str = Field(default="USDC", min_length=1, max_length=16)
    address: str = Field(min_length=1, max_length=128)
    label: str = Field(default="", max_length=120)


class GasFundingRequest(APIModel):
    chain: Chain
    amount: str = Field(pattern=r"^(0|[1-9]\d*)(\.\d+)?$")
    reason: str = Field(min_length=1, max_length=1000)


def _approval_error(exc: ApprovalError) -> NoReturn:
    raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


def _forbidden(exc: AdminForbiddenError) -> NoReturn:
    raise HTTPException(status_code=403, detail=str(exc))


# ── Disputes ──────────────────────────────────────────────────────────────────


class PreviewRequest(APIModel):
    outcome: DisputeOutcome
    agent_amount: str = Field(alias="agentAmount", pattern=r"^(0|[1-9]\d*)(\.\d+)?$")
    user_amount: str = Field(alias="userAmount", pattern=r"^(0|[1-9]\d*)(\.\d+)?$")


@router.post("/disputes/{dispute_id}/resolve/preview")
async def preview_resolution(
    dispute_id: uuid.UUID,
    payload: PreviewRequest,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """What resolving with these amounts would pay each side after the platform and network
    fees. Moves nothing; 422 with the reason when the amounts don't work."""
    del admin
    dispute = await db.get(Dispute, dispute_id)
    if dispute is None:
        raise HTTPException(status_code=404, detail="Dispute not found.")
    try:
        plan = await plan_resolution(
            db,
            Outbound(db),
            dispute,
            outcome=payload.outcome,
            agent_amount=payload.agent_amount,
            user_amount=payload.user_amount,
        )
        return plan.serialize()
    except SessionError as exc:
        raise HTTPException(
            status_code=exc.http_status, detail={"code": exc.code, "message": exc.message}
        ) from exc
    finally:
        await db.rollback()  # nothing was written; this releases any row locks


@router.post("/disputes/{dispute_id}/resolve")
async def resolve(
    dispute_id: uuid.UUID,
    payload: ResolveRequest,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Split the escrowed service fee between the agent and the user (D-53)."""
    out = Outbound(db)
    try:
        dispute = await resolve_dispute(
            db,
            out,
            dispute_id,
            admin.admin,
            outcome=payload.outcome,
            agent_amount=payload.agent_amount,
            user_amount=payload.user_amount,
            note=payload.note,
        )
    except AdminForbiddenError as exc:
        _forbidden(exc)
    except SessionError as exc:
        raise HTTPException(
            status_code=exc.http_status, detail={"code": exc.code, "message": exc.message}
        ) from exc
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="dispute.resolve",
        target_type="dispute",
        target_id=dispute_id,
        before={"status": "UNDER_REVIEW"},
        after={
            "outcome": payload.outcome.value,
            "agentAmountBase": str(dispute.agent_amount_base),
            "userAmountBase": str(dispute.user_amount_base),
            "platformFeeBase": str(dispute.platform_fee_base),
            "note": payload.note,
        },
        ip=admin.ip,
    )
    await db.commit()
    await out.flush()
    return {
        **serialize_dispute(dispute),
        "agentAmountBase": str(dispute.agent_amount_base),
        "userAmountBase": str(dispute.user_amount_base),
        "platformFeeBase": str(dispute.platform_fee_base),
    }


# ── Approvals ─────────────────────────────────────────────────────────────────


@router.get("/approvals")
async def list_approvals(
    status: ApprovalStatus | None = None,
    kind: ApprovalKind | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Approval requests, newest first."""
    del admin
    stmt = select(ApprovalRequest).order_by(ApprovalRequest.requested_at.desc())
    if status is not None:
        stmt = stmt.where(ApprovalRequest.status == status)
    if kind is not None:
        stmt = stmt.where(ApprovalRequest.kind == kind)
    return [approvals.serialize_approval(r) for r in await db.scalars(stmt.limit(limit))]


@router.get("/approvals/{approval_id}")
async def get_approval(
    approval_id: uuid.UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """One approval request, with its transfer if it has one."""
    del admin
    row = await db.get(ApprovalRequest, approval_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Approval request not found.")
    transfer = await db.get(Transfer, row.transfer_id) if row.transfer_id else None
    return {
        **approvals.serialize_approval(row),
        "transfer": serialize_transfer(transfer) if transfer else None,
    }


@router.post("/approvals", status_code=201)
async def create_approval(
    payload: ApprovalCreate,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Ask for a fee withdrawal, an unclaimed refund payout or a ledger adjustment."""
    try:
        row = await approvals.request_approval(
            db, admin.admin, payload.kind, payload.payload, reason=payload.reason
        )
    except ApprovalError as exc:
        _approval_error(exc)
    except AdminForbiddenError as exc:
        _forbidden(exc)
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="approval.request",
        target_type="approval",
        target_id=row.id,
        after={"kind": row.kind.value, "payload": row.payload, "reason": row.reason},
        ip=admin.ip,
    )
    await db.commit()
    return approvals.serialize_approval(row)


@router.post("/approvals/{approval_id}/approve")
async def approve_request(
    approval_id: uuid.UUID,
    admin: AdminContext = Depends(require_step_up),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """A different SUPERADMIN approves (fresh TOTP step-up); it executes at once."""
    try:
        row = await approvals.approve(db, admin.admin, approval_id)
    except ApprovalError as exc:
        _approval_error(exc)
    except AdminForbiddenError as exc:
        _forbidden(exc)
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="approval.approve",
        target_type="approval",
        target_id=approval_id,
        before={"status": ApprovalStatus.PENDING_APPROVAL.value},
        after={
            "status": row.status.value,
            "transferId": str(row.transfer_id) if row.transfer_id else None,
            "ledgerTransactionId": str(row.ledger_transaction_id)
            if row.ledger_transaction_id
            else None,
        },
        ip=admin.ip,
    )
    await db.commit()
    return approvals.serialize_approval(row)


@router.post("/approvals/{approval_id}/reject")
async def reject_request(
    approval_id: uuid.UUID,
    payload: RejectRequest,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """A SUPERADMIN rejects, or the requester withdraws their own."""
    try:
        row = await approvals.reject(db, admin.admin, approval_id, payload.note)
    except ApprovalError as exc:
        _approval_error(exc)
    except AdminForbiddenError as exc:
        _forbidden(exc)
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="approval.reject",
        target_type="approval",
        target_id=approval_id,
        before={"status": ApprovalStatus.PENDING_APPROVAL.value},
        after={"status": row.status.value, "note": payload.note},
        ip=admin.ip,
    )
    await db.commit()
    return approvals.serialize_approval(row)


# ── Treasury addresses ────────────────────────────────────────────────────────


@router.get("/treasury-addresses")
async def list_treasury(
    include_inactive: bool = Query(default=False, alias="includeInactive"),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Where fee withdrawals may go."""
    del admin
    stmt = select(TreasuryAddress).order_by(TreasuryAddress.added_at)
    if not include_inactive:
        stmt = stmt.where(TreasuryAddress.is_active.is_(True))
    return [approvals.serialize_treasury(r) for r in await db.scalars(stmt)]


@router.post("/treasury-addresses", status_code=201)
async def add_treasury(
    payload: TreasuryCreate,
    admin: AdminContext = Depends(superadmin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Allowlist a treasury address (SUPERADMIN)."""
    try:
        row = await approvals.add_treasury(
            db,
            admin.admin,
            chain=payload.chain,
            token=payload.token,
            address=payload.address,
            label=payload.label,
        )
    except ApprovalError as exc:
        _approval_error(exc)
    except AdminForbiddenError as exc:
        _forbidden(exc)
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="treasury.add",
        target_type="treasury_address",
        target_id=row.id,
        after=approvals.serialize_treasury(row),
        ip=admin.ip,
    )
    await db.commit()
    return approvals.serialize_treasury(row)


@router.delete("/treasury-addresses/{treasury_id}")
async def remove_treasury(
    treasury_id: uuid.UUID,
    admin: AdminContext = Depends(superadmin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Take an address off the list (SUPERADMIN; kept as history)."""
    try:
        row = await approvals.deactivate_treasury(db, admin.admin, treasury_id)
    except ApprovalError as exc:
        _approval_error(exc)
    except AdminForbiddenError as exc:
        _forbidden(exc)
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="treasury.remove",
        target_type="treasury_address",
        target_id=treasury_id,
        before={"isActive": True},
        after={"isActive": False},
        ip=admin.ip,
    )
    await db.commit()
    return approvals.serialize_treasury(row)


# ── Gas funding and reports ───────────────────────────────────────────────────


@router.post("/gas-funding", status_code=202)
async def fund_gas(
    payload: GasFundingRequest,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Move gas money from FEES to the chain's GAS wallet (no approval; audited)."""
    try:
        transfer = await approvals.fund_gas(
            db, admin.admin, chain=payload.chain, amount=payload.amount
        )
    except ApprovalError as exc:
        _approval_error(exc)
    except AdminForbiddenError as exc:
        _forbidden(exc)
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="gas.fund",
        target_type="transfer",
        target_id=transfer.id,
        after={"chain": payload.chain.value, "amount": payload.amount, "reason": payload.reason},
        ip=admin.ip,
    )
    await db.commit()
    return serialize_transfer(transfer)


@router.get("/fees/report")
async def fees_report(
    admin: AdminContext = Depends(any_admin), db: AsyncSession = Depends(get_session)
) -> list[dict[str, Any]]:
    """Per chain: FEES revenue and unclaimed refunds, the GAS wallet, 30-day fees and gas."""
    del admin
    return await fee_report(db)


@router.get("/refunds")
async def list_refunds(
    state: Literal["HELD", "UNCLAIMED"] = "HELD",
    limit: int = Query(default=100, ge=1, le=500),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Refunds waiting for an address (HELD), or kept for users by support (UNCLAIMED)."""
    del admin
    if state == "HELD":
        rows = (
            await db.execute(
                select(Transfer, Invoice)
                .join(Invoice, Invoice.id == Transfer.invoice_id)
                .where(
                    Transfer.status == TransferStatus.HELD,
                    Transfer.hold_reason == HOLD_REFUND_ADDRESS,
                )
                .order_by(Invoice.refund_hold_until)
                .limit(limit)
            )
        ).all()
        return [
            {
                **serialize_transfer(transfer),
                "invoiceStatus": invoice.status.value,
                "refundHoldUntil": invoice.refund_hold_until,
            }
            for transfer, invoice in rows
        ]
    owed = (
        await db.execute(
            select(LedgerAccount)
            .join(
                PlatformWallet, PlatformWallet.custody_wallet_id == LedgerAccount.custody_wallet_id
            )
            .where(
                PlatformWallet.purpose == PlatformWalletPurpose.FEES,
                LedgerAccount.kind == LedgerAccountKind.CUSTODIAL,
                LedgerAccount.sub_ref.startswith(UNCLAIMED_PREFIX),
                LedgerAccount.balance_base > 0,
            )
            .limit(limit)
        )
    ).scalars()
    out = []
    for row in list(owed):
        invoice_id = uuid.UUID(row.sub_ref.removeprefix(UNCLAIMED_PREFIX))
        invoice = await db.get(Invoice, invoice_id)
        amount = await available(db, row.id)
        out.append(
            {
                "invoiceId": str(invoice_id),
                "userId": str(invoice.user_id) if invoice else None,
                "chain": row.chain.value,
                "token": row.token,
                "amount": money(invoice, amount) if invoice else str(amount),
                "amountBase": str(amount),
                "invoiceStatus": invoice.status.value if invoice else None,
            }
        )
    return out
