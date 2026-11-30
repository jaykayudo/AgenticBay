"""The user's analytics (FE-11): KPIs against the previous period, series, top
agents, spend by category and recent jobs.

Definitions (Phase 15):

- A job counts in the period it was **created**; an invoice in the period it was
  **paid**; a refund in the period it **confirmed**.
- `spent`: what paid invoices cost beyond the principal (service fees and network
  fees), minus what was refunded of them. `principalFunded` (money handed to an
  agent to spend for you) is separate.
- `refunded`: confirmed refunds of the user's invoices.
- `acceptanceRate`: accepted ÷ delivered, of the period's jobs (None without any).
- `avgDeliverSec`: delivered − paid, over the period's delivered jobs.
- Amounts are decimal USDC with each chain's decimals normalised.

Computed directly over a bounded range (at most 400 days); Phase 17 puts this
behind the aggregate cache.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dashboard.common import aware, day_start, fmt_decimal, to_units
from app.dashboard.invoices import INVOICE_REFUND_KINDS
from app.dashboard.jobs import group_of, job_items
from app.models.agents import Agent
from app.models.invoices import Invoice
from app.models.jobs import Job
from app.models.transfers import Transfer, TransferStatus
from app.payments.invoices import principal_base

Granularity = Literal["day", "week", "month"]
MAX_DAYS = 400
GROUPS = ("active", "completed", "cancelled", "disputed")


class AnalyticsRangeError(ValueError):
    """The range is empty, reversed or too long."""


@dataclass(frozen=True)
class Window:
    """[start, end) in UTC, from inclusive dates."""

    start: datetime
    end: datetime

    @classmethod
    def of(cls, first: date, last: date) -> Window:
        """The window covering `first` to `last`, both days included."""
        if last < first:
            raise AnalyticsRangeError("The range ends before it starts.")
        if (last - first).days + 1 > MAX_DAYS:
            raise AnalyticsRangeError(f"Pick a range of at most {MAX_DAYS} days.")
        return cls(day_start(first), day_start(last) + timedelta(days=1))

    def previous(self) -> Window:
        """The window of the same length just before this one."""
        length = self.end - self.start
        return Window(self.start - length, self.start)

    def has(self, value: datetime | None) -> bool:
        """Whether `value` falls inside."""
        value = aware(value)
        return value is not None and self.start <= value < self.end


def period_of(value: datetime, granularity: Granularity) -> date:
    """The day, the week's Monday or the month's first day."""
    day = (aware(value) or value).astimezone(UTC).date()
    if granularity == "week":
        return day - timedelta(days=day.weekday())
    if granularity == "month":
        return day.replace(day=1)
    return day


def periods(window: Window, granularity: Granularity) -> list[date]:
    """Every period from the window's start to its end, in order."""
    out: list[date] = []
    current = period_of(window.start, granularity)
    last = period_of(window.end - timedelta(microseconds=1), granularity)
    while current <= last:
        out.append(current)
        if granularity == "month":
            current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
        else:
            current += timedelta(days=7 if granularity == "week" else 1)
    return out


@dataclass
class _Data:
    jobs: list[Job]
    invoices: list[Invoice]  # paid
    refunds: list[Transfer]  # confirmed, of the user's invoices


async def _load(db: AsyncSession, user_id: uuid.UUID, window: Window, chain: str | None) -> _Data:
    invoice_where = [
        Invoice.user_id == user_id,
        Invoice.paid_at.is_not(None),
        Invoice.paid_at >= window.start,
        Invoice.paid_at < window.end,
    ]
    if chain:
        invoice_where.append(Invoice.chain == chain)
    invoices = list(await db.scalars(select(Invoice).where(*invoice_where)))

    job_where = [
        Job.buyer_id == user_id,
        Job.created_at >= window.start,
        Job.created_at < window.end,
    ]
    if chain:
        job_where.append(
            Job.id.in_(
                select(Invoice.job_id).where(Invoice.user_id == user_id, Invoice.chain == chain)
            )
        )
    jobs = list(await db.scalars(select(Job).where(*job_where)))

    refund_where = [
        Transfer.kind.in_(INVOICE_REFUND_KINDS),
        Transfer.status == TransferStatus.CONFIRMED,
        Transfer.invoice_id.in_(select(Invoice.id).where(Invoice.user_id == user_id)),
        Transfer.confirmed_at >= window.start,
        Transfer.confirmed_at < window.end,
    ]
    if chain:
        refund_where.append(Transfer.chain == chain)
    refunds = list(await db.scalars(select(Transfer).where(*refund_where)))
    return _Data(jobs, invoices, refunds)


def _units(invoice: Invoice, base: int | Decimal) -> Decimal:
    return to_units(invoice.chain, invoice.token, base)


async def _refunds_by_invoice(
    db: AsyncSession, invoice_ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """Confirmed refunds of these invoices (whenever they confirmed), in base units."""
    out: dict[uuid.UUID, int] = defaultdict(int)
    if not invoice_ids:
        return out
    for transfer in await db.scalars(
        select(Transfer).where(
            Transfer.invoice_id.in_(invoice_ids),
            Transfer.kind.in_(INVOICE_REFUND_KINDS),
            Transfer.status == TransferStatus.CONFIRMED,
        )
    ):
        assert transfer.invoice_id is not None
        out[transfer.invoice_id] += int(transfer.amount_base)
    return out


async def _spend(db: AsyncSession, invoices: list[Invoice]) -> dict[uuid.UUID, Decimal]:
    """What each paid invoice cost beyond its principal, less refunds of that part."""
    refunds = await _refunds_by_invoice(db, [i.id for i in invoices])
    out: dict[uuid.UUID, Decimal] = {}
    for invoice in invoices:
        service = int(invoice.total_base) - principal_base(invoice)
        refunded = min(refunds.get(invoice.id, 0), max(service, 0))
        out[invoice.id] = _units(invoice, max(service - refunded, 0))
    return out


async def _kpis(db: AsyncSession, data: _Data) -> dict[str, Any]:
    spend = await _spend(db, data.invoices)
    delivered = [j for j in data.jobs if j.delivered_at is not None]
    accepted = [j for j in delivered if j.accepted_at is not None]
    durations = [
        (aware(j.delivered_at) - aware(j.paid_at or j.created_at)).total_seconds()  # type: ignore[operator]
        for j in delivered
    ]
    refunded = sum(
        (to_units(t.chain, t.token, t.amount_base) for t in data.refunds), start=Decimal(0)
    )
    principal = sum((_units(i, principal_base(i)) for i in data.invoices), start=Decimal(0))
    return {
        "jobs": len(data.jobs),
        "agentsUsed": len({j.agent_id for j in data.jobs}),
        "spent": fmt_decimal(sum(spend.values(), start=Decimal(0))),
        "refunded": fmt_decimal(refunded),
        "principalFunded": fmt_decimal(principal),
        "acceptanceRate": round(len(accepted) / len(delivered), 4) if delivered else None,
        "avgDeliverSec": int(sum(durations) / len(durations)) if durations else None,
    }


async def user_analytics(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    first: date,
    last: date,
    granularity: Granularity = "day",
    chain: str | None = None,
) -> dict[str, Any]:
    """Everything the Analytics page shows for `first`–`last` (inclusive)."""
    window = Window.of(first, last)
    data = await _load(db, user_id, window, chain)
    previous = await _load(db, user_id, window.previous(), chain)
    kpis = await _kpis(db, data)
    kpis["previous"] = await _kpis(db, previous)

    spend = await _spend(db, data.invoices)
    keys = periods(window, granularity)
    by_period: dict[date, dict[str, Decimal]] = {k: defaultdict(Decimal) for k in keys}
    for invoice in data.invoices:
        assert invoice.paid_at is not None
        by_period[period_of(invoice.paid_at, granularity)][invoice.chain.value] += spend[invoice.id]
    jobs_by: dict[date, dict[str, int]] = {k: dict.fromkeys(GROUPS, 0) for k in keys}
    for job in data.jobs:
        jobs_by[period_of(job.created_at, granularity)][group_of(job.status)] += 1

    agent_ids = {j.agent_id for j in data.jobs} | {i.agent_id for i in data.invoices}
    agents = {
        a.id: a
        for a in (
            await db.scalars(select(Agent).where(Agent.id.in_(agent_ids))) if agent_ids else []
        )
    }
    agent_spent: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    for invoice in data.invoices:
        agent_spent[invoice.agent_id] += spend[invoice.id]
    agent_jobs: dict[uuid.UUID, int] = defaultdict(int)
    for job in data.jobs:
        agent_jobs[job.agent_id] += 1
    ranked = sorted(
        agent_ids,
        key=lambda a: (agent_spent.get(a, Decimal(0)), agent_jobs.get(a, 0)),
        reverse=True,
    )
    top_agents = [
        {
            "agent": {
                "id": str(a),
                "name": agents[a].name if a in agents else "Unknown agent",
                "avatarUrl": agents[a].profile_image_url if a in agents else None,
                "tier": agents[a].tier.value if a in agents and agents[a].tier else None,
            },
            "spent": fmt_decimal(agent_spent.get(a, Decimal(0))),
            "jobs": agent_jobs.get(a, 0),
        }
        for a in ranked[:5]
    ]

    category_spent: dict[str, Decimal] = defaultdict(Decimal)
    for agent_id, amount in agent_spent.items():
        agent = agents.get(agent_id)
        categories = [str(c) for c in (agent.categories if agent else []) if c]
        category_spent[categories[0] if categories else "Other"] += amount
    by_category = [
        {"category": name, "spent": fmt_decimal(amount)}
        for name, amount in sorted(category_spent.items(), key=lambda kv: kv[1], reverse=True)
        if amount > 0
    ]

    recent_jobs = sorted(data.jobs, key=lambda j: aware(j.created_at), reverse=True)[:5]  # type: ignore[arg-type,return-value]
    return {
        "range": {
            "from": first.isoformat(),
            "to": last.isoformat(),
            "granularity": granularity,
            "chain": chain,
        },
        "kpis": kpis,
        "series": {
            "spend": [
                {
                    "period": k.isoformat(),
                    "byChain": {c: fmt_decimal(v) for c, v in sorted(by_period[k].items())},
                }
                for k in keys
            ],
            "jobsByStatus": [{"period": k.isoformat(), **jobs_by[k]} for k in keys],
        },
        "topAgents": top_agents,
        "byCategory": by_category,
        "recent": await job_items(db, recent_jobs),
    }


__all__ = [
    "MAX_DAYS",
    "AnalyticsRangeError",
    "Granularity",
    "Window",
    "period_of",
    "periods",
    "user_analytics",
]
