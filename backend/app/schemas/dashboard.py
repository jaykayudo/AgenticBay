"""Typed responses for the user dashboard (FE-30, Phase 15): jobs, invoices,
analytics and wallets."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from app.schemas.sessions import (
    CamelModel,
    DisputeRead,
    InvoiceDetailRead,
    InvoiceJobRef,
    InvoiceRead,
    JobRead,
    ListMeta,
    SessionAgent,
)

# ── Jobs (FE-07, FE-08) ──────────────────────────────────────────────────────


class JobAmount(CamelModel):
    total: str
    token: str
    chain: str


class JobListItem(CamelModel):
    id: str
    seq: int
    session_id: str
    action: str | None = None
    action_label: str | None = None
    agent: SessionAgent | None = None
    status: str
    status_group: str
    amount: JobAmount | None = None
    created_at: str | None = None
    paid_at: str | None = None
    delivered_at: str | None = None
    deliver_deadline: str | None = None
    completed_at: str | None = None
    duration_sec: int | None = None


class AgentFacet(CamelModel):
    id: str
    name: str


class JobFacets(CamelModel):
    agents: list[AgentFacet]


class JobListMeta(ListMeta):
    facets: JobFacets


class JobList(CamelModel):
    items: list[JobListItem]
    meta: JobListMeta


class TimelineStep(CamelModel):
    step: str
    at: str | None = None
    state: str


class JobAgent(SessionAgent):
    avg_rating: str | None = None


class ReviewRead(CamelModel):
    id: str
    job_id: str
    agent_id: str
    rating: int
    comment: str | None = None
    author_kind: str
    editable_until: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class JobDetailRead(JobRead):
    id: str
    action_label: str | None = None
    amount: JobAmount | None = None
    duration_sec: int | None = None
    status_group: str
    agent: JobAgent | None = None
    invoices: list[InvoiceDetailRead]
    timeline: list[TimelineStep]
    dispute: DisputeRead | None = None
    review: ReviewRead | None = None
    can_cancel: bool
    can_accept: bool
    can_dispute: bool
    can_review: bool


# ── Invoices (FE-14) ─────────────────────────────────────────────────────────


class InvoiceListItem(InvoiceRead):
    agent: SessionAgent | None = None
    job: InvoiceJobRef | None = None


class InvoiceList(CamelModel):
    items: list[InvoiceListItem]
    meta: ListMeta


# ── Analytics (FE-11) ────────────────────────────────────────────────────────


class KpiValues(CamelModel):
    jobs: int
    agents_used: int
    spent: str
    refunded: str
    principal_funded: str
    acceptance_rate: float | None = None
    avg_deliver_sec: int | None = None


class Kpis(KpiValues):
    previous: KpiValues


class SpendPoint(CamelModel):
    period: str
    by_chain: dict[str, str]


class JobsPoint(CamelModel):
    period: str
    active: int
    completed: int
    cancelled: int
    disputed: int


class AnalyticsSeries(CamelModel):
    spend: list[SpendPoint]
    jobs_by_status: list[JobsPoint]


class TopAgent(CamelModel):
    agent: SessionAgent
    spent: str
    jobs: int


class CategorySpend(CamelModel):
    category: str
    spent: str


class AnalyticsRange(CamelModel):
    from_: str = Field(alias="from")
    to: str
    granularity: str
    chain: str | None = None


class AnalyticsRead(CamelModel):
    range: AnalyticsRange
    kpis: Kpis
    series: AnalyticsSeries
    top_agents: list[TopAgent]
    by_category: list[CategorySpend]
    recent: list[JobListItem]


# ── Wallets (FE-13, FE-31) ───────────────────────────────────────────────────


class GasRead(CamelModel):
    token: str
    balance: str
    minimum: str
    low: bool


class PlatformWalletRead(CamelModel):
    id: str
    chain: str
    address: str
    activation_status: str
    activated_at: datetime | None = None
    balances: dict[str, str]
    spendable: str
    gas: GasRead
    created_at: datetime | None = None
    # USD next to native balances (Phase 20): display only, from fresh quotes
    usd_hints: dict[str, str] = Field(default_factory=dict)
    price_as_of: datetime | None = None
    attribution: str | None = None


class ConnectedAddressRead(CamelModel):
    id: str
    chain: str
    address: str
    verified_at: datetime | None = None
    last_used_at: datetime | None = None


class WalletsRead(CamelModel):
    platform: list[PlatformWalletRead]
    connected: list[ConnectedAddressRead]


class TransferRead(CamelModel):
    id: str
    kind: str
    status: str
    chain: str
    token: str
    amount: str
    amount_base: str
    to_address: str
    to_ref: str | None = None
    tx_hash: str | None = None
    explorer_url: str | None = None
    gas_base: str | None = None
    attempts: int = 0
    hold_reason: str | None = None
    network_fee_base: str | None = None
    last_error: str | None = None
    invoice_id: str | None = None
    job_id: str | None = None
    user_id: str | None = None
    created_at: datetime | None = None
    submitted_at: datetime | None = None
    confirmed_at: datetime | None = None


class WalletTransaction(CamelModel):
    id: str
    type: str
    direction: str
    amount: str
    token: str
    status: str
    counterparty: str | None = None
    to_ref: str | None = None
    tx_hash: str | None = None
    explorer_url: str | None = None
    invoice_id: str | None = None
    job_id: str | None = None
    at: str | None = None


class WalletTransactions(CamelModel):
    items: list[WalletTransaction]
    meta: ListMeta


class AddressCheck(CamelModel):
    valid: bool
    ready: bool
    detail: str | None = None


class WithdrawCheckRead(CamelModel):
    token: str
    spendable: str
    daily_limit: str | None = None
    daily_left: str | None = None
    gas: GasRead
    active: bool
    memo: bool
    address: AddressCheck | None = None


class ChallengeRead(CamelModel):
    chain: str
    message: str
    address: str
