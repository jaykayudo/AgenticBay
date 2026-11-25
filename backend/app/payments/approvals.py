"""Approvals and treasury addresses (D-60): money leaving the platform's wallets.

- FINANCE or SUPERADMIN requests; a **different** SUPERADMIN approves (the route
  asks for a fresh TOTP step-up). The database refuses `approved_by = requested_by`.
- FEE_WITHDRAWAL: FEES `platform_fee` or `network_fee` → an active treasury
  address, at most what that sub-account holds and what FEES holds on the chain
  once every `unclaimed_refund:*` sub-account is set aside.
- REFUND_RESOLVED: FEES `unclaimed_refund:<invoice>` → the address the user gave
  support; the invoice becomes REFUNDED when it confirms.
- LEDGER_ADJUSTMENT: balanced book-only entries, posted on approval.
- GAS_FUNDING (FEES → GAS) needs no approval: the money stays in platform wallets.

A request is checked when it's made and again when it's approved (balances move
in between). Approving executes it in the same transaction: a transfer
(EXECUTING, then EXECUTED when it confirms) or the ledger posting (EXECUTED).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.deps import ensure_role
from app.admin.notifier import AdminNotifier
from app.core.config import settings
from app.models.admin import AdminRole, AdminUser
from app.models.approvals import ApprovalKind, ApprovalRequest, ApprovalStatus, TreasuryAddress
from app.models.invoices import Invoice
from app.models.ledger import LedgerAccount, LedgerTxType
from app.models.payments import PlatformWalletPurpose
from app.models.transfers import Transfer, TransferKind
from app.payments.accounts import (
    NETWORK_FEE_SUB_REF,
    PLATFORM_FEE_SUB_REF,
    REVENUE_SUB_REFS,
    UNCLAIMED_PREFIX,
    external_account,
    platform_account,
    platform_custody,
    unclaimed_sub_ref,
)
from app.payments.balances import refresh_wallet, spendable
from app.payments.core.addresses import AddressFormatError
from app.payments.core.enums import Chain, ReadinessStatus
from app.payments.core.money import Money, MoneyError, format_amount, parse_amount
from app.payments.core.tokens import TokenRef
from app.payments.ledger import LedgerService, Posting, available
from app.payments.registry import enabled_chains, get_gateway
from app.payments.transfer_engine import create_transfer

MONEY_REQUESTERS = (AdminRole.FINANCE, AdminRole.SUPERADMIN)


class ApprovalError(ValueError):
    """The request is refused; `code` says why."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def admin_approval_url(approval_id: uuid.UUID) -> str:
    """The admin console page of an approval request."""
    return f"{settings.FRONTEND_URL.rstrip('/')}/admin/approvals/{approval_id}"


def _unit(chain: Chain, symbol: str) -> TokenRef:
    """The token whose decimals amounts of `symbol` use (Arc's gas USDC counts in 6)."""
    config = get_gateway(chain).config
    if symbol == config.usdc.symbol.value:
        return config.usdc
    return config.token(symbol)


def _amount(chain: Chain, symbol: str, value: str) -> int:
    try:
        base = parse_amount(str(value), _unit(chain, symbol)).amount_base
    except MoneyError as exc:
        raise ApprovalError("INVALID_AMOUNT", f"Invalid amount {value!r}: {exc}", 422) from exc
    if base <= 0:
        raise ApprovalError("INVALID_AMOUNT", "The amount must be positive.", 422)
    return base


def _show(chain: Chain, symbol: str, amount_base: int) -> str:
    return format_amount(Money(amount_base, _unit(chain, symbol)))


async def _receivable(db: AsyncSession, chain: Chain, token: str, address: str) -> str:
    gateway = get_gateway(chain)
    try:
        normalized = gateway.addresses.validate(address)
    except AddressFormatError as exc:
        raise ApprovalError("INVALID_ADDRESS", str(exc), 422) from exc
    readiness = await gateway.addresses.check_can_receive(
        db, normalized, gateway.config.token(token)
    )
    if readiness.status != ReadinessStatus.READY:
        raise ApprovalError("ADDRESS_NOT_READY", readiness.detail, 422)
    return normalized


async def unclaimed_total(db: AsyncSession, chain: Chain, token: str) -> int:
    """What FEES holds for users on `chain` (every `unclaimed_refund:*`), not revenue."""
    fees = await platform_custody(db, chain, PlatformWalletPurpose.FEES)
    ids = list(
        await db.scalars(
            select(LedgerAccount.id).where(
                LedgerAccount.chain == chain,
                LedgerAccount.token == token,
                LedgerAccount.address == fees.address,
                LedgerAccount.sub_ref.startswith(UNCLAIMED_PREFIX),
            )
        )
    )
    return sum([await available(db, account_id) for account_id in ids])


# ── Checking requests ─────────────────────────────────────────────────────────


async def _check_fee_withdrawal(db: AsyncSession, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        treasury_id = uuid.UUID(str(payload.get("treasury_address_id")))
    except ValueError as exc:
        raise ApprovalError("TREASURY_NOT_ALLOWED", "Pick an allowlisted address.", 422) from exc
    treasury = await db.get(TreasuryAddress, treasury_id)
    if treasury is None or not treasury.is_active:
        raise ApprovalError(
            "TREASURY_NOT_ALLOWED", "Fees can only go to an active treasury address.", 422
        )
    chain, token = treasury.chain, treasury.token
    sub_account = str(payload.get("sub_account") or PLATFORM_FEE_SUB_REF)
    if sub_account not in REVENUE_SUB_REFS:
        raise ApprovalError(
            "NOT_REVENUE",
            f"Withdrawals come from {' or '.join(REVENUE_SUB_REFS)} only; unclaimed refunds "
            "belong to users.",
            422,
        )
    amount = _amount(chain, token, str(payload.get("amount", "")))
    source = await platform_account(db, chain, token, PlatformWalletPurpose.FEES, sub_account)
    if await available(db, source.id) < amount:
        raise ApprovalError(
            "INSUFFICIENT_FUNDS",
            f"FEES {sub_account} holds {_show(chain, token, max(await available(db, source.id), 0))} "
            f"{token}.",
        )
    fees = await platform_custody(db, chain, PlatformWalletPurpose.FEES)
    await refresh_wallet(db, fees.id)
    free = await spendable(db, fees.id, token) - await unclaimed_total(db, chain, token)
    if free < amount:
        raise ApprovalError(
            "INSUFFICIENT_FUNDS",
            f"FEES on {chain.value} has {_show(chain, token, max(free, 0))} {token} beyond "
            "the unclaimed refunds it holds.",
        )
    return {
        "chain": chain.value,
        "token": token,
        "treasury_address_id": str(treasury.id),
        "address": treasury.address,
        "label": treasury.label,
        "sub_account": sub_account,
        "amount": _show(chain, token, amount),
        "amount_base": str(amount),
    }


async def _check_refund_resolved(db: AsyncSession, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        invoice_id = uuid.UUID(str(payload.get("invoice_id")))
    except ValueError as exc:
        raise ApprovalError("NOT_FOUND", "Invoice not found.", 404) from exc
    invoice = await db.get(Invoice, invoice_id)
    if invoice is None:
        raise ApprovalError("NOT_FOUND", "Invoice not found.", 404)
    owed = await platform_account(
        db,
        invoice.chain,
        invoice.token,
        PlatformWalletPurpose.FEES,
        unclaimed_sub_ref(invoice.id),
    )
    amount = await available(db, owed.id)
    if amount <= 0:
        raise ApprovalError("NOTHING_UNCLAIMED", "No unclaimed refund is held for this invoice.")
    address = await _receivable(db, invoice.chain, invoice.token, str(payload.get("address", "")))
    return {
        "invoice_id": str(invoice.id),
        "user_id": str(invoice.user_id),
        "chain": invoice.chain.value,
        "token": invoice.token,
        "address": address,
        "amount": _show(invoice.chain, invoice.token, amount),
        "amount_base": str(amount),
    }


async def _check_adjustment(db: AsyncSession, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        chain = Chain(str(payload.get("chain", "")).upper())
    except ValueError as exc:
        raise ApprovalError("INVALID_CHAIN", "Unknown chain.", 422) from exc
    token = str(payload.get("token", "")).upper()
    rows = payload.get("postings") or []
    if len(rows) < 2:
        raise ApprovalError("UNBALANCED", "An adjustment needs at least two entries.", 422)
    postings = []
    for row in rows:
        try:
            account_id = uuid.UUID(str(row["account_id"]))
            amount = int(str(row["amount_base"]))
        except (KeyError, ValueError, TypeError) as exc:
            raise ApprovalError(
                "INVALID_ENTRY", "Each entry needs account_id and amount_base.", 422
            ) from exc
        found = await db.get(LedgerAccount, account_id)
        if found is None or found.chain != chain or found.token != token:
            raise ApprovalError(
                "INVALID_ENTRY", f"Account {account_id} isn't a {chain.value} {token} account.", 422
            )
        if amount == 0:
            raise ApprovalError("INVALID_ENTRY", "An entry can't be zero.", 422)
        postings.append({"account_id": str(account_id), "amount_base": str(amount)})
    if sum(int(p["amount_base"]) for p in postings) != 0:
        raise ApprovalError("UNBALANCED", "The entries must add up to zero.", 422)
    return {
        "chain": chain.value,
        "token": token,
        "postings": postings,
        "memo": str(payload.get("memo") or ""),
    }


_CHECKS = {
    ApprovalKind.FEE_WITHDRAWAL: _check_fee_withdrawal,
    ApprovalKind.REFUND_RESOLVED: _check_refund_resolved,
    ApprovalKind.LEDGER_ADJUSTMENT: _check_adjustment,
}


def summary(row: ApprovalRequest) -> str:
    """One line describing the request (emails and lists)."""
    p = row.payload
    if row.kind == ApprovalKind.FEE_WITHDRAWAL:
        return (
            f"{p['amount']} {p['token']} on {p['chain']} from FEES {p['sub_account']} to "
            f"{p['address']}" + (f" ({p['label']})" if p.get("label") else "")
        )
    if row.kind == ApprovalKind.REFUND_RESOLVED:
        return (
            f"pay the unclaimed refund of {p['amount']} {p['token']} on {p['chain']} "
            f"(invoice {p['invoice_id']}) to {p['address']}"
        )
    return f"{len(p['postings'])} {p['chain']} {p['token']} ledger entries: {p.get('memo', '')}"


# ── The flow ──────────────────────────────────────────────────────────────────


async def request_approval(
    db: AsyncSession,
    admin: AdminUser,
    kind: ApprovalKind,
    payload: dict[str, Any],
    *,
    reason: str,
) -> ApprovalRequest:
    """FINANCE or SUPERADMIN asks; the other superadmins are emailed."""
    ensure_role(admin, *MONEY_REQUESTERS)
    normalized = await _CHECKS[kind](db, payload)
    row = ApprovalRequest(
        id=uuid.uuid4(),
        kind=kind,
        payload=normalized,
        status=ApprovalStatus.PENDING_APPROVAL,
        requested_by=admin.id,
        requested_at=datetime.now(UTC),
        reason=reason,
    )
    db.add(row)
    await db.flush()
    approvers = list(
        await db.scalars(
            select(AdminUser.id).where(
                AdminUser.role == AdminRole.SUPERADMIN,
                AdminUser.is_active.is_(True),
                AdminUser.deleted_at.is_(None),
                AdminUser.id != admin.id,
            )
        )
    )
    if approvers:
        AdminNotifier.notify_admins(
            db,
            "admin_approval_requested",
            approvers,
            {
                "kind": kind.value,
                "summary": summary(row),
                "reason": reason,
                "requested_by": admin.email,
                "admin_url": admin_approval_url(row.id),
            },
            about=row.id,
        )
    return row


async def _pending(db: AsyncSession, approval_id: uuid.UUID) -> ApprovalRequest:
    row = await db.get(ApprovalRequest, approval_id, with_for_update=True, populate_existing=True)
    if row is None:
        raise ApprovalError("NOT_FOUND", "Approval request not found.", 404)
    if row.status != ApprovalStatus.PENDING_APPROVAL:
        raise ApprovalError("NOT_PENDING", f"The request is {row.status.value}.")
    return row


async def approve(db: AsyncSession, admin: AdminUser, approval_id: uuid.UUID) -> ApprovalRequest:
    """A different SUPERADMIN approves; the request executes at once."""
    ensure_role(admin, AdminRole.SUPERADMIN)
    row = await _pending(db, approval_id)
    if row.requested_by == admin.id:
        raise ApprovalError("SAME_ADMIN", "Another superadmin must approve your own request.", 403)
    row.payload = await _CHECKS[row.kind](db, row.payload)  # balances may have moved
    row.status = ApprovalStatus.APPROVED
    row.approved_by = admin.id
    row.approved_at = datetime.now(UTC)
    await db.flush()
    await _execute(db, row)
    _decided(db, row, admin, "approved")
    return row


async def reject(
    db: AsyncSession, admin: AdminUser, approval_id: uuid.UUID, note: str
) -> ApprovalRequest:
    """A SUPERADMIN rejects (the requester may withdraw their own)."""
    row = await _pending(db, approval_id)
    if row.requested_by != admin.id:
        ensure_role(admin, AdminRole.SUPERADMIN)
    row.status = ApprovalStatus.REJECTED
    row.rejected_by = admin.id
    row.rejected_at = datetime.now(UTC)
    row.rejection_note = note
    await db.flush()
    if row.requested_by != admin.id:
        _decided(db, row, admin, "rejected")
    return row


def _decided(db: AsyncSession, row: ApprovalRequest, admin: AdminUser, decision: str) -> None:
    AdminNotifier.notify_admins(
        db,
        "admin_approval_decided",
        [row.requested_by],
        {
            "kind": row.kind.value,
            "decision": decision,
            "summary": summary(row),
            "decided_by": admin.email,
            "note": row.rejection_note or "",
            "admin_url": admin_approval_url(row.id),
        },
        about=row.id,
    )


async def _execute(db: AsyncSession, row: ApprovalRequest) -> None:
    p = row.payload
    chain = Chain(p["chain"])
    token = p["token"]
    if row.kind == ApprovalKind.LEDGER_ADJUSTMENT:
        postings = []
        for entry in p["postings"]:
            found = await db.get(LedgerAccount, uuid.UUID(entry["account_id"]))
            assert found is not None
            postings.append(Posting(found, int(entry["amount_base"])))
        tx = await LedgerService(db).post(
            LedgerTxType.ADJUSTMENT,
            chain=chain,
            token=token,
            postings=postings,
            idempotency_key=f"approval:{row.id}",
            metadata={
                "approval_id": str(row.id),
                "memo": p.get("memo", ""),
                "requested_by": str(row.requested_by),
                "approved_by": str(row.approved_by),
            },
        )
        row.ledger_transaction_id = tx.id
        row.status = ApprovalStatus.EXECUTED
        row.executed_at = datetime.now(UTC)
        await db.flush()
        return
    fees = await platform_custody(db, chain, PlatformWalletPurpose.FEES)
    if row.kind == ApprovalKind.FEE_WITHDRAWAL:
        kind, ledger_type = TransferKind.FEE_WITHDRAWAL, LedgerTxType.FEE_WITHDRAWAL
        sub_ref, invoice, user_id = p["sub_account"], None, None
    else:
        kind, ledger_type = TransferKind.REFUND_RESOLVED, LedgerTxType.REFUND_RESOLVED
        invoice = await db.get(Invoice, uuid.UUID(p["invoice_id"]))
        assert invoice is not None
        sub_ref, user_id = unclaimed_sub_ref(invoice.id), invoice.user_id
    source = await platform_account(db, chain, token, PlatformWalletPurpose.FEES, sub_ref)
    destination = await external_account(db, chain, token, p["address"], user_id=user_id)
    transfer = await create_transfer(
        db,
        kind=kind,
        source=fees,
        token=token,
        to_address=p["address"],
        to_ref=None,
        amount_base=int(p["amount_base"]),
        idempotency_key=f"approval:{row.id}",
        ledger_type=ledger_type,
        from_account=source,
        to_account=destination,
        invoice_id=invoice.id if invoice else None,
        job_id=invoice.job_id if invoice else None,
        user_id=user_id,
        from_sub_ref=sub_ref,
        requested_by_admin_id=row.requested_by,
        metadata={"approval_id": str(row.id)},
    )
    transfer.approved_by_admin_id = row.approved_by
    row.transfer_id = transfer.id
    row.status = ApprovalStatus.EXECUTING
    await db.flush()


async def on_transfer_confirmed(db: AsyncSession, transfer: Transfer) -> None:
    """The approved transfer landed: EXECUTING → EXECUTED."""
    row = await db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.transfer_id == transfer.id,
            ApprovalRequest.status == ApprovalStatus.EXECUTING,
        )
    )
    if row is not None:
        row.status = ApprovalStatus.EXECUTED
        row.executed_at = datetime.now(UTC)
        await db.flush()


async def on_transfer_cancelled(db: AsyncSession, transfer_id: uuid.UUID) -> None:
    """An admin cancelled the approved transfer: EXECUTING → FAILED."""
    row = await db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.transfer_id == transfer_id,
            ApprovalRequest.status == ApprovalStatus.EXECUTING,
        )
    )
    if row is not None:
        row.status = ApprovalStatus.FAILED
        row.failure_reason = "Its transfer was cancelled."
        await db.flush()


# ── Treasury addresses (SUPERADMIN) ───────────────────────────────────────────


async def add_treasury(
    db: AsyncSession, admin: AdminUser, *, chain: Chain, token: str, address: str, label: str
) -> TreasuryAddress:
    """Allowlist an address fee withdrawals may go to."""
    ensure_role(admin, AdminRole.SUPERADMIN)
    if chain not in enabled_chains():
        raise ApprovalError("CHAIN_NOT_ENABLED", f"{chain.value} isn't enabled here.", 422)
    gateway = get_gateway(chain)
    symbol = token.upper()
    if symbol not in {t.symbol.value for t in gateway.config.payment_tokens}:
        raise ApprovalError("INVALID_TOKEN", f"{symbol} isn't a payment token on {chain}.", 422)
    try:
        normalized = gateway.addresses.validate(address)
    except AddressFormatError as exc:
        raise ApprovalError("INVALID_ADDRESS", str(exc), 422) from exc
    existing = await db.scalar(
        select(TreasuryAddress).where(
            TreasuryAddress.chain == chain,
            TreasuryAddress.token == symbol,
            TreasuryAddress.address == normalized,
            TreasuryAddress.is_active.is_(True),
        )
    )
    if existing is not None:
        raise ApprovalError("EXISTS", "That address is already on the list.")
    row = TreasuryAddress(
        id=uuid.uuid4(),
        chain=chain,
        token=symbol,
        address=normalized,
        label=label,
        added_by=admin.id,
        added_at=datetime.now(UTC),
        is_active=True,
    )
    db.add(row)
    await db.flush()
    return row


async def deactivate_treasury(
    db: AsyncSession, admin: AdminUser, treasury_id: uuid.UUID
) -> TreasuryAddress:
    """Take an address off the list (kept for history)."""
    ensure_role(admin, AdminRole.SUPERADMIN)
    row = await db.get(TreasuryAddress, treasury_id, with_for_update=True)
    if row is None or not row.is_active:
        raise ApprovalError("NOT_FOUND", "Treasury address not found.", 404)
    row.is_active = False
    row.deactivated_by = admin.id
    row.deactivated_at = datetime.now(UTC)
    await db.flush()
    return row


# ── Gas funding (no approval) ─────────────────────────────────────────────────


async def fund_gas(db: AsyncSession, admin: AdminUser, *, chain: Chain, amount: str) -> Transfer:
    """FEES → GAS in the chain's gas token. On Arc that's USDC, taken from the
    network fees collected; elsewhere it's the native token FEES holds."""
    ensure_role(admin, *MONEY_REQUESTERS)
    config = get_gateway(chain).config
    token = config.native_token.symbol.value
    amount_base = _amount(chain, token, amount)
    sub_ref = NETWORK_FEE_SUB_REF if token == config.usdc.symbol.value else ""
    source = await platform_account(db, chain, token, PlatformWalletPurpose.FEES, sub_ref)
    held = await available(db, source.id)
    if held < amount_base:
        raise ApprovalError(
            "INSUFFICIENT_FUNDS",
            f"FEES {sub_ref or token} holds {_show(chain, token, max(held, 0))} {token}.",
        )
    fees = await platform_custody(db, chain, PlatformWalletPurpose.FEES)
    gas = await platform_custody(db, chain, PlatformWalletPurpose.GAS)
    destination = await platform_account(db, chain, token, PlatformWalletPurpose.GAS)
    return await create_transfer(
        db,
        kind=TransferKind.GAS_FUNDING,
        source=fees,
        token=token,
        to_address=gas.address,
        to_ref=None,
        amount_base=amount_base,
        idempotency_key=f"gas-funding:{uuid.uuid4()}",
        ledger_type=LedgerTxType.GAS_FUNDING,
        from_account=source,
        to_account=destination,
        from_sub_ref=sub_ref,
        requested_by_admin_id=admin.id,
    )


# ── Serializers ───────────────────────────────────────────────────────────────


def serialize_approval(row: ApprovalRequest) -> dict[str, Any]:
    """An approval request for the admin API."""
    return {
        "id": str(row.id),
        "kind": row.kind.value,
        "status": row.status.value,
        "payload": row.payload,
        "summary": summary(row),
        "reason": row.reason,
        "requestedBy": str(row.requested_by),
        "requestedAt": row.requested_at,
        "approvedBy": str(row.approved_by) if row.approved_by else None,
        "approvedAt": row.approved_at,
        "rejectedBy": str(row.rejected_by) if row.rejected_by else None,
        "rejectedAt": row.rejected_at,
        "rejectionNote": row.rejection_note,
        "transferId": str(row.transfer_id) if row.transfer_id else None,
        "ledgerTransactionId": str(row.ledger_transaction_id)
        if row.ledger_transaction_id
        else None,
        "executedAt": row.executed_at,
        "failureReason": row.failure_reason,
    }


def serialize_treasury(row: TreasuryAddress) -> dict[str, Any]:
    """A treasury address for the admin API."""
    return {
        "id": str(row.id),
        "chain": row.chain.value,
        "token": row.token,
        "address": row.address,
        "label": row.label,
        "isActive": row.is_active,
        "addedBy": str(row.added_by),
        "addedAt": row.added_at,
        "deactivatedAt": row.deactivated_at,
    }


__all__ = [
    "ApprovalError",
    "add_treasury",
    "approve",
    "deactivate_treasury",
    "fund_gas",
    "on_transfer_cancelled",
    "on_transfer_confirmed",
    "reject",
    "request_approval",
    "serialize_approval",
    "serialize_treasury",
    "summary",
    "unclaimed_total",
]
