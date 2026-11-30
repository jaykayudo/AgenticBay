"""A platform wallet's history (FE-13): everything in and out, one list.

Sources, each read with one query into a common shape, then merged newest first
by `(at, id)` and paginated:

- **deposit**: top-ups (TOPUP deposits to the wallet's address), except those that
  are one of our own transfers landing (a refund to the wallet is listed once, as
  a refund)
- **withdrawal**: WITHDRAWAL transfers from the wallet
- **payment**: PAY_INVOICE transfers from the wallet, with their invoice and job
- **refund**: refunds whose destination is the wallet's address
- **activation**: the Stellar TRUSTLINE operation

Each source reads at most `page × pageSize` rows, so a page costs a few small
queries whatever the wallet's age.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from app.dashboard.common import Page, aware, fmt_units, iso
from app.dashboard.invoices import INVOICE_REFUND_KINDS
from app.models.deposits import ChainDeposit, DepositConfirmation, DepositMatchStatus
from app.models.invoices import Invoice
from app.models.transfers import Transfer, TransferKind
from app.models.user_wallets import UserPlatformWallet
from app.payments.registry import chain_config

EntryType = Literal["deposit", "withdrawal", "payment", "refund", "activation"]
TYPES: tuple[EntryType, ...] = ("deposit", "withdrawal", "payment", "refund", "activation")

_EPOCH = datetime.min.replace(tzinfo=UTC)

_OUT_KINDS: dict[EntryType, TransferKind] = {
    "withdrawal": TransferKind.WITHDRAWAL,
    "payment": TransferKind.PAY_INVOICE,
    "activation": TransferKind.TRUSTLINE,
}


def _transfer_entry(transfer: Transfer, kind: EntryType, job_ids: dict[Any, Any]) -> dict[str, Any]:
    incoming = kind == "refund"
    return {
        "id": str(transfer.id),
        "type": kind,
        "direction": "in" if incoming else "out",
        "amount": fmt_units(transfer.chain, transfer.token, transfer.amount_base),
        "token": transfer.token,
        "status": transfer.status.value,
        "counterparty": None if incoming or kind == "activation" else transfer.to_address,
        "toRef": transfer.to_ref,
        "txHash": transfer.tx_hash,
        "explorerUrl": chain_config(transfer.chain).explorer_url(transfer.tx_hash or "") or None,
        "invoiceId": str(transfer.invoice_id) if transfer.invoice_id else None,
        "jobId": str(transfer.job_id or job_ids.get(transfer.invoice_id) or "") or None,
        "at": iso(transfer.confirmed_at or transfer.created_at),
        "_sort": aware(transfer.created_at),
    }


def _deposit_entry(deposit: ChainDeposit) -> dict[str, Any]:
    return {
        "id": str(deposit.id),
        "type": "deposit",
        "direction": "in",
        "amount": fmt_units(deposit.chain, deposit.token, deposit.amount_base),
        "token": deposit.token,
        "status": "CONFIRMED" if deposit.confirmation == DepositConfirmation.FINAL else "PENDING",
        "counterparty": deposit.from_address,
        "toRef": deposit.to_ref,
        "txHash": deposit.tx_hash,
        "explorerUrl": chain_config(deposit.chain).explorer_url(deposit.tx_hash) or None,
        "invoiceId": None,
        "jobId": None,
        "at": iso(deposit.block_time),
        "_sort": aware(deposit.block_time),
    }


def _queries(
    wallet: UserPlatformWallet, kinds: tuple[EntryType, ...], token: str | None
) -> dict[EntryType, Select[Any]]:
    address = wallet.custody_wallet.address
    out: dict[EntryType, Select[Any]] = {}
    if "deposit" in kinds:
        ours = select(Transfer.tx_hash).where(
            Transfer.chain == wallet.chain,
            Transfer.to_address == address,
            Transfer.tx_hash.is_not(None),
        )
        deposits: Select[Any] = select(ChainDeposit).where(
            ChainDeposit.chain == wallet.chain,
            ChainDeposit.to_address == address,
            ChainDeposit.match_status == DepositMatchStatus.TOPUP,
            ChainDeposit.tx_hash.not_in(ours),
        )
        if token:
            deposits = deposits.where(ChainDeposit.token == token)
        out["deposit"] = deposits
    for kind, transfer_kind in _OUT_KINDS.items():
        if kind in kinds:
            query: Select[Any] = select(Transfer).where(
                Transfer.from_custody_wallet_id == wallet.custody_wallet_id,
                Transfer.kind == transfer_kind,
            )
            if token and kind != "activation":
                query = query.where(Transfer.token == token)
            out[kind] = query
    if "refund" in kinds:
        refunds: Select[Any] = select(Transfer).where(
            Transfer.chain == wallet.chain,
            Transfer.to_address == address,
            Transfer.kind.in_(INVOICE_REFUND_KINDS),
        )
        if token:
            refunds = refunds.where(Transfer.token == token)
        out["refund"] = refunds
    return out


def _order(kind: EntryType, query: Select[Any]) -> Select[Any]:
    if kind == "deposit":
        return query.order_by(ChainDeposit.block_time.desc(), ChainDeposit.id.desc())
    return query.order_by(Transfer.created_at.desc(), Transfer.id.desc())


async def wallet_history(
    db: AsyncSession,
    wallet: UserPlatformWallet,
    page: Page,
    *,
    kind: EntryType | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    """`{items, meta}`: the wallet's history, newest first."""
    kinds = (kind,) if kind else TYPES
    queries = _queries(wallet, kinds, token)
    total = 0
    entries: list[dict[str, Any]] = []
    needed = page.offset + page.page_size
    for entry_kind, query in queries.items():
        total += int(await db.scalar(select(func.count()).select_from(query.subquery())) or 0)
        rows = list(await db.scalars(_order(entry_kind, query).limit(needed)))
        if entry_kind == "deposit":
            entries += [_deposit_entry(r) for r in rows]
            continue
        invoice_ids = {r.invoice_id for r in rows if r.invoice_id}
        job_ids: dict[Any, Any] = {}
        if invoice_ids:
            result = await db.execute(
                select(Invoice.id, Invoice.job_id).where(Invoice.id.in_(invoice_ids))
            )
            job_ids = {invoice_id: job_id for invoice_id, job_id in result.all()}
        entries += [_transfer_entry(r, entry_kind, job_ids) for r in rows]
    entries.sort(key=lambda e: (e["_sort"] or _EPOCH, e["id"]), reverse=True)
    items = entries[page.offset : needed]
    for item in items:
        item.pop("_sort", None)
    return {"items": items, "meta": page.meta(total)}


__all__ = ["TYPES", "EntryType", "wallet_history"]
