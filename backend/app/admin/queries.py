"""Read-side queries for the admin area (Phase 17, entry 13 §3).

Admin queries live here, not in the user-facing repositories: they read across
users. Lists return `{items, meta: {total, limit, offset}}`.

- `dashboard(db)`: the operations view. Money totals (volume, fees, gas) go through
  the aggregate cache (20 minutes, D-56); the counts an operator acts on (stuck
  invoices, held refunds, failed transfers and tasks, indexer lag) are always live.
- user, agent and job sub-resources, task runs and the audit log search.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.aggregate_cache import cached_aggregate
from app.core.config import settings
from app.dashboard.common import fmt_decimal, to_units
from app.indexers import heartbeat
from app.indexers.registry import build_indexers
from app.models.admin import AdminAuditLog
from app.models.agents import Agent, AgentStatus, AgentTierReview, TierReviewStatus
from app.models.approvals import ApprovalRequest, ApprovalStatus
from app.models.deposits import ChainDeposit, DepositMatchStatus
from app.models.disputes import ACTIVE_DISPUTE_STATUSES, Dispute
from app.models.invoices import Invoice, InvoiceStatus
from app.models.jobs import Job
from app.models.ledger import LedgerAccount, LedgerEntry, LedgerTransaction
from app.models.outbox import OutboxEvent
from app.models.sessions import Session
from app.models.task_runs import TaskRun
from app.models.transfers import (
    HOLD_PAYOUT_ADDRESS,
    HOLD_REFUND_ADDRESS,
    Transfer,
    TransferStatus,
)
from app.models.users import User
from app.payments.alerts import fee_report
from app.payments.balances import find_drift
from app.payments.invoices import money
from app.sessions.disputes import count_active

# An invoice RELEASING for longer than this is stuck (its payout legs should be quick)
STUCK_RELEASING = timedelta(minutes=30)
VOLUME_WINDOWS = {"24h": timedelta(days=1), "7d": timedelta(days=7), "30d": timedelta(days=30)}
_IN_ESCROW = (
    InvoiceStatus.PARTIALLY_PAID,
    InvoiceStatus.PAID,
    InvoiceStatus.RELEASING,
    InvoiceStatus.REFUNDING,
)
_VOLUME_STATUSES = (
    InvoiceStatus.PAID,
    InvoiceStatus.RELEASING,
    InvoiceStatus.DISBURSED,
    InvoiceStatus.REFUNDING,
    InvoiceStatus.REFUNDED,
    InvoiceStatus.REFUND_HELD,
    InvoiceStatus.REFUND_UNCLAIMED,
)


async def paged(
    db: AsyncSession, stmt: Select[Any], *, limit: int, offset: int
) -> tuple[list[Any], dict[str, Any]]:
    """The page of `stmt`'s rows and its `meta`."""
    total = int(
        await db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    )
    rows = list(await db.scalars(stmt.offset(offset).limit(limit)))
    return rows, {"total": total, "limit": limit, "offset": offset}


# ── Dashboard ─────────────────────────────────────────────────────────────────


async def dashboard(
    db: AsyncSession, *, admin_id: uuid.UUID | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """Money (cached 20 minutes) and operations (live). `admin_id` leaves the admin's own
    approval requests out of "awaiting another admin"."""
    money = await cached_aggregate(
        "admin_dashboard", {"mode": settings.NETWORK_MODE.value}, lambda: _money(db)
    )
    return {
        "money": money,
        "escrow": await escrow_held(db),
        "operations": await operations(db, admin_id=admin_id, now=now),
    }


async def escrow_held(db: AsyncSession) -> list[dict[str, Any]]:
    """Money in escrow now, per chain: received on invoices not yet released or refunded."""
    rows = (
        await db.execute(
            select(
                Invoice.chain,
                Invoice.token,
                func.sum(Invoice.received_base),
                func.count(Invoice.id),
            )
            .where(Invoice.status.in_(_IN_ESCROW), Invoice.received_base > 0)
            .group_by(Invoice.chain, Invoice.token)
        )
    ).all()
    return [
        {
            "chain": chain.value,
            "token": token,
            "amount": fmt_decimal(to_units(chain, token, int(total or 0))),
            "invoices": int(n),
        }
        for chain, token, total, n in sorted(rows, key=lambda r: r[0].value)
    ]


async def _money(db: AsyncSession) -> dict[str, Any]:
    now = datetime.now(UTC)
    volume: dict[str, dict[str, str]] = {}
    for window, span in VOLUME_WINDOWS.items():
        rows = (
            await db.execute(
                select(Invoice.chain, Invoice.token, func.sum(Invoice.received_base))
                .where(Invoice.paid_at >= now - span, Invoice.status.in_(_VOLUME_STATUSES))
                .group_by(Invoice.chain, Invoice.token)
            )
        ).all()
        for chain, token, total in rows:
            volume.setdefault(chain.value, {})[window] = fmt_decimal(
                to_units(chain, token, int(total or 0))
            )
    return {
        "computedAt": now.isoformat(),
        "volume": [
            {"chain": chain, **{w: windows.get(w, "0") for w in VOLUME_WINDOWS}}
            for chain, windows in sorted(volume.items())
        ],
        "fees": await fee_report(db),
    }


async def operations(
    db: AsyncSession, *, admin_id: uuid.UUID | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """What needs an operator now (never cached)."""
    now = now or datetime.now(UTC)
    awaiting = select(func.count(ApprovalRequest.id)).where(
        ApprovalRequest.status == ApprovalStatus.PENDING_APPROVAL
    )
    if admin_id is not None:
        awaiting = awaiting.where(ApprovalRequest.requested_by != admin_id)
    oldest_dispute = await db.scalar(
        select(func.min(Dispute.opened_at)).where(Dispute.status.in_(ACTIVE_DISPUTE_STATUSES))
    )

    async def count(stmt: Select[Any]) -> int:
        return int(await db.scalar(stmt) or 0)

    indexers = []
    for indexer in build_indexers():
        state = await heartbeat.health(indexer)
        indexers.append(
            {
                "name": indexer.name,
                "chain": indexer.chain.value,
                "lastHeartbeat": state.last_beat,
                "stale": state.stale,
            }
        )
    failures = (
        await db.execute(
            select(TaskRun.task_name, func.count(TaskRun.id), func.max(TaskRun.started_at))
            .where(TaskRun.status == "FAILED", TaskRun.started_at >= now - timedelta(days=1))
            .group_by(TaskRun.task_name)
            .order_by(func.count(TaskRun.id).desc())
        )
    ).all()
    return {
        "activeJobs": await count(select(func.count(Job.id)).where(Job.completed_at.is_(None))),
        "openDisputes": await count_active(db),
        "stuckInvoices": await count(
            select(func.count(Invoice.id)).where(
                Invoice.status == InvoiceStatus.RELEASING,
                Invoice.updated_at < now - STUCK_RELEASING,
            )
        ),
        "oldestDisputeOpenedAt": oldest_dispute,
        "orphanDeposits": await count(
            select(func.count(ChainDeposit.id)).where(
                ChainDeposit.match_status.in_((DepositMatchStatus.ORPHAN, DepositMatchStatus.LATE)),
                ChainDeposit.resolved_at.is_(None),
            )
        ),
        "approvalsAwaiting": await count(awaiting),
        "heldPayouts": await count(
            select(func.count(Transfer.id)).where(
                Transfer.status == TransferStatus.HELD,
                Transfer.hold_reason == HOLD_PAYOUT_ADDRESS,
            )
        ),
        "refundsDueSoon": await count(
            select(func.count(Invoice.id)).where(
                Invoice.status == InvoiceStatus.REFUND_HELD,
                Invoice.refund_hold_until < now + timedelta(days=1),
            )
        ),
        "outboxFailures": await count(
            select(func.count(OutboxEvent.id)).where(OutboxEvent.failed_at.is_not(None))
        ),
        "unhealthyAgents": await count(
            select(func.count(Agent.id)).where(
                Agent.status == AgentStatus.ACTIVE, Agent.consecutive_health_failures > 0
            )
        ),
        "drift": len(await find_drift(db)),
        "heldRefunds": await count(
            select(func.count(Transfer.id)).where(
                Transfer.status == TransferStatus.HELD,
                Transfer.hold_reason == HOLD_REFUND_ADDRESS,
            )
        ),
        "failedTransfers": await count(
            select(func.count(Transfer.id)).where(Transfer.status == TransferStatus.FAILED)
        ),
        "pendingAgents": await count(
            select(func.count(Agent.id)).where(Agent.status == AgentStatus.PENDING)
        ),
        "pendingTierReviews": await count(
            select(func.count(AgentTierReview.id)).where(
                AgentTierReview.status == TierReviewStatus.PENDING
            )
        ),
        "pendingApprovals": await count(
            select(func.count(ApprovalRequest.id)).where(
                ApprovalRequest.status == ApprovalStatus.PENDING_APPROVAL
            )
        ),
        "indexers": indexers,
        "staleIndexers": sum(1 for i in indexers if i["stale"]),
        "taskFailures24h": [
            {"task": name, "count": int(n), "lastAt": last} for name, n, last in failures
        ],
    }


# ── Ledger and tasks ──────────────────────────────────────────────────────────


def serialize_entry(entry: LedgerEntry, tx: LedgerTransaction) -> dict[str, Any]:
    """One ledger entry with its transaction (base units, signed)."""
    return {
        "id": str(entry.id),
        "transactionId": str(tx.id),
        "type": tx.type.value,
        "status": tx.status.value,
        "chain": tx.chain.value,
        "token": tx.token,
        "address": entry.account.address,
        "subRef": entry.account.sub_ref,
        "amountBase": str(int(entry.amount_base)),
        "amount": fmt_decimal(to_units(tx.chain, tx.token, int(entry.amount_base))),
        "invoiceId": str(tx.invoice_id) if tx.invoice_id else None,
        "jobId": str(tx.job_id) if tx.job_id else None,
        "txHash": tx.tx_hash,
        "explorerUrl": tx.explorer_url,
        "createdAt": tx.created_at,
    }


def user_ledger(user_id: uuid.UUID) -> Select[Any]:
    """Ledger entries on the user's accounts (platform wallets), newest first."""
    return (
        select(LedgerEntry)
        .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
        .join(LedgerTransaction, LedgerTransaction.id == LedgerEntry.transaction_id)
        .where(LedgerAccount.user_id == user_id)
        .order_by(LedgerTransaction.created_at.desc(), LedgerEntry.id)
    )


def serialize_task_run(run: TaskRun) -> dict[str, Any]:
    """One task run."""
    return {
        "id": str(run.id),
        "task": run.task_name,
        "celeryTaskId": run.celery_task_id,
        "trigger": run.trigger,
        "status": run.status,
        "startedAt": run.started_at,
        "finishedAt": run.finished_at,
        "durationMs": run.duration_ms,
        "attempt": run.attempt,
        "error": run.error,
        "result": run.result,
    }


def task_runs_query(
    *,
    task: str | None = None,
    name: str | None = None,
    status: str | None = None,
    trigger: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> Select[Any]:
    """Task runs, newest first, filtered (`task`: part of the name; `name`: exactly)."""
    stmt = select(TaskRun).order_by(TaskRun.started_at.desc())
    if task:
        stmt = stmt.where(TaskRun.task_name.ilike(f"%{task}%"))
    if name:
        stmt = stmt.where(TaskRun.task_name == name)
    if status:
        stmt = stmt.where(TaskRun.status == status.upper())
    if trigger:
        stmt = stmt.where(TaskRun.trigger == trigger.upper())
    if start is not None:
        stmt = stmt.where(TaskRun.started_at >= start)
    if end is not None:
        stmt = stmt.where(TaskRun.started_at < end)
    return stmt


def audit_query(
    *,
    admin_id: uuid.UUID | None = None,
    action: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    via: str | None = None,
    q: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> Select[Any]:
    """Audit entries, newest first, filtered (`action` matches a prefix, e.g. `agent.`)."""
    stmt = select(AdminAuditLog).order_by(AdminAuditLog.created_at.desc())
    if admin_id is not None:
        stmt = stmt.where(AdminAuditLog.admin_id == admin_id)
    if action:
        stmt = stmt.where(AdminAuditLog.action.startswith(action))
    if target_type:
        stmt = stmt.where(AdminAuditLog.target_type == target_type)
    if target_id:
        stmt = stmt.where(AdminAuditLog.target_id == target_id)
    if via:
        stmt = stmt.where(AdminAuditLog.via == via)
    if q:
        term = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                AdminAuditLog.action.ilike(term),
                AdminAuditLog.target_id.ilike(term),
                AdminAuditLog.ip.ilike(term),
            )
        )
    if start is not None:
        stmt = stmt.where(AdminAuditLog.created_at >= start)
    if end is not None:
        stmt = stmt.where(AdminAuditLog.created_at < end)
    return stmt


# ── Global search ─────────────────────────────────────────────────────────────


def _hit(kind: str, row_id: Any, label: str, sublabel: str | None = None) -> dict[str, Any]:
    return {"kind": kind, "id": str(row_id), "label": label, "sublabel": sublabel}


async def search(db: AsyncSession, q: str, *, limit: int = 20) -> list[dict[str, Any]]:
    """Records matching `q`: an exact id of any kind, a tx hash, or a user's email or
    name, or an agent's name or slug."""
    term = q.strip()
    if not term:
        return []
    hits: list[dict[str, Any]] = []
    try:
        row_id = uuid.UUID(term)
    except ValueError:
        row_id = None
    if row_id is not None:
        if user := await db.get(User, row_id):
            hits.append(_hit("user", user.id, user.email, user.display_name))
        if agent := await db.get(Agent, row_id):
            hits.append(_hit("agent", agent.id, agent.name, agent.status.value))
        if session := await db.get(Session, row_id):
            hits.append(_hit("session", session.id, "Session", session.phase.value))
        if job := await db.get(Job, row_id):
            hits.append(_hit("job", job.id, f"Job #{job.seq} · {job.action}", job.status.value))
        if invoice := await db.get(Invoice, row_id):
            hits.append(
                _hit(
                    "invoice",
                    invoice.id,
                    f"Invoice {money(invoice, invoice.total_base)} {invoice.token}",
                    f"{invoice.chain.value} · {invoice.status.value}",
                )
            )
        if transfer := await db.get(Transfer, row_id):
            hits.append(
                _hit(
                    "transfer",
                    transfer.id,
                    f"Transfer {transfer.kind.value}",
                    transfer.status.value,
                )
            )
        if deposit := await db.get(ChainDeposit, row_id):
            hits.append(
                _hit(
                    "deposit",
                    deposit.id,
                    f"Deposit on {deposit.chain.value}",
                    deposit.match_status.value,
                )
            )
        if dispute := await db.get(Dispute, row_id):
            hits.append(_hit("dispute", dispute.id, "Dispute", dispute.status.value))
        if approval := await db.get(ApprovalRequest, row_id):
            hits.append(
                _hit(
                    "approval",
                    approval.id,
                    f"Approval {approval.kind.value}",
                    approval.status.value,
                )
            )
        return hits
    for deposit in await db.scalars(
        select(ChainDeposit).where(ChainDeposit.tx_hash == term).limit(5)
    ):
        hits.append(
            _hit(
                "deposit",
                deposit.id,
                f"Deposit on {deposit.chain.value}",
                deposit.match_status.value,
            )
        )
    for transfer in await db.scalars(select(Transfer).where(Transfer.tx_hash == term).limit(5)):
        hits.append(
            _hit("transfer", transfer.id, f"Transfer {transfer.kind.value}", transfer.status.value)
        )
    if hits or len(term) < 2:
        return hits
    like = f"%{term}%"
    for user in await db.scalars(
        select(User)
        .where(
            or_(
                User.email.ilike(like),
                User.display_name.ilike(like),
                User.first_name.ilike(like),
                User.last_name.ilike(like),
            )
        )
        .order_by(User.email)
        .limit(limit // 2)
    ):
        hits.append(_hit("user", user.id, user.email, user.display_name))
    for agent in await db.scalars(
        select(Agent)
        .where(or_(Agent.name.ilike(like), Agent.slug.ilike(like)))
        .order_by(Agent.name)
        .limit(limit // 2)
    ):
        hits.append(_hit("agent", agent.id, agent.name, agent.status.value))
    return hits[:limit]


__all__ = [
    "STUCK_RELEASING",
    "audit_query",
    "dashboard",
    "operations",
    "escrow_held",
    "paged",
    "search",
    "serialize_entry",
    "serialize_task_run",
    "task_runs_query",
    "user_ledger",
]
