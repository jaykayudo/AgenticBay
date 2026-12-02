"""Typed responses for the agent owner's routes (FE-30, Phase 16)."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from app.schemas.dashboard import AgentFacet, JobAmount, SpendPoint, TimelineStep
from app.schemas.sessions import CamelModel, ListMeta, SessionAgent

# ── Agents ───────────────────────────────────────────────────────────────────


class PayoutReadiness(CamelModel):
    chain: str
    token: str
    address: str
    ready: bool
    detail: str | None = None
    checked_at: str | None = None


class OwnerAgentCard(CamelModel):
    id: str
    name: str
    slug: str
    description: str
    profile_image_url: str | None = None
    status: str
    tier: str
    base_url: str
    last_health_check_at: str | None = None
    last_health_status: str | None = None
    consecutive_health_failures: int = 0
    payout: list[PayoutReadiness]
    total_jobs: int
    success_rate: str
    avg_rating: str
    total_earned: str
    pending_tier_review: str | None = None
    # The tier's principal cap for funded actions (None: this tier can't offer them)
    principal_cap: str | None = None
    created_at: str | None = None


class CapabilitiesChange(CamelModel):
    name: str
    fields: list[str]


class CapabilitiesRefreshRead(CamelModel):
    added: list[str]
    changed: list[CapabilitiesChange]
    removed: list[str]


class TierReviewAgent(CamelModel):
    id: str
    name: str
    tier: str
    status: str


class TierReviewRead(CamelModel):
    id: str
    agent_id: str
    requested_tier: str
    note: str
    links: list[str]
    status: str
    decision_note: str | None = None
    decided_at: str | None = None
    created_at: str | None = None
    agent: TierReviewAgent | None = None


class PayoutAddressRead(CamelModel):
    id: str
    chain: str
    token: str
    address: str
    readiness_status: str
    readiness_detail: str | None = None
    readiness_checked_at: Any = None
    generated_in_browser: bool = False
    replaced_at: Any = None
    created_at: Any = None


class PayoutAddressList(CamelModel):
    addresses: list[PayoutAddressRead]
    payable_chains: list[str]


# ── Analytics (FE-20, FE-21) ─────────────────────────────────────────────────


class OwnerKpiValues(CamelModel):
    net_earnings: str
    jobs: int
    jobs_completed: int
    success_rate: float | None = None
    dispute_rate: float | None = None
    avg_rating: str | None = None


class HeldPayouts(CamelModel):
    amount: str
    count: int


class OwnerKpis(OwnerKpiValues):
    pending_escrow: str
    held_payouts: HeldPayouts
    previous: OwnerKpiValues


class JobsByAgentPoint(CamelModel):
    period: str
    by_agent: dict[str, int]


class RatingPoint(CamelModel):
    period: str
    avg: str | None = None
    count: int


class OwnerSeries(CamelModel):
    earnings: list[SpendPoint]
    jobs_by_agent: list[JobsByAgentPoint]
    ratings: list[RatingPoint]


class ChainAmount(CamelModel):
    chain: str
    amount: str


class AttentionItem(CamelModel):
    kind: str
    agent_id: str
    agent_name: str
    message: str
    job_id: str | None = None
    dispute_id: str | None = None


class OwnerRange(CamelModel):
    from_: str = Field(alias="from")
    to: str
    granularity: str
    agent_id: str | None = None


class OwnerOverviewRead(CamelModel):
    range: OwnerRange
    agents: list[AgentFacet]
    kpis: OwnerKpis
    series: OwnerSeries
    payouts_by_chain: list[ChainAmount]
    attention: list[AttentionItem]


class AgentKpiValues(CamelModel):
    earned: str
    jobs: int
    completed: int
    failed: int
    cancelled: int
    disputed: int
    success_rate: float | None = None
    avg_rating: str | None = None
    avg_duration_sec: int | None = None


class AgentKpis(AgentKpiValues):
    previous: AgentKpiValues


class JobsGroupPoint(CamelModel):
    period: str
    active: int
    completed: int
    cancelled: int
    disputed: int


class AgentSeries(CamelModel):
    earnings: list[SpendPoint]
    jobs_by_status: list[JobsGroupPoint]


class ActionUsage(CamelModel):
    action: str
    jobs: int
    earned: str


class RatingBucket(CamelModel):
    rating: int
    count: int


class RecentReview(CamelModel):
    rating: int
    comment: str | None = None
    reviewer_name: str | None = None
    created_at: str | None = None


class AgentRange(CamelModel):
    from_: str = Field(alias="from")
    to: str
    granularity: str


class AgentAnalyticsRead(CamelModel):
    range: AgentRange
    kpis: AgentKpis
    series: AgentSeries
    by_action: list[ActionUsage]
    ratings: list[RatingBucket]
    recent_reviews: list[RecentReview]


# ── Jobs (FE-25, FE-26) ──────────────────────────────────────────────────────


class OwnerPayout(CamelModel):
    amount: str
    token: str
    chain: str
    status: str


class OwnerJobItem(CamelModel):
    id: str
    seq: int
    agent: SessionAgent | None = None
    action: str | None = None
    client: str
    status: str
    status_group: str
    amount: JobAmount | None = None
    payout: OwnerPayout | None = None
    created_at: str | None = None
    delivered_at: str | None = None
    completed_at: str | None = None


class OwnerJobMeta(ListMeta):
    facets: dict[str, list[AgentFacet]]


class OwnerJobList(CamelModel):
    items: list[OwnerJobItem]
    meta: OwnerJobMeta


class InputRequested(CamelModel):
    request_id: str
    message: str
    fields: list[str]
    status: str
    requested_at: str | None = None
    answered_at: str | None = None


class ProgressLine(CamelModel):
    message: str
    progress: float | None = None
    at: str | None = None


class PrincipalReleaseRead(CamelModel):
    amount: str
    token: str
    status: str
    tx_hash: str | None = None
    explorer_url: str | None = None
    at: str | None = None


class OwnerJobInvoice(CamelModel):
    id: str
    chain: str
    token: str
    status: str
    service_fee: str
    platform_fee: str
    network_fee: str
    principal: str
    total: str
    payout: str
    paid_at: str | None = None


class PayoutTransferRead(CamelModel):
    amount: str
    token: str
    status: str
    to_address: str
    tx_hash: str | None = None
    explorer_url: str | None = None
    hold_reason: str | None = None
    at: str | None = None


class OwnerDispute(CamelModel):
    id: str
    reason: str
    description: str
    status: str
    agent_response: str | None = None
    agent_responded_at: str | None = None
    outcome: str | None = None
    agent_amount: str | None = None
    user_amount: str | None = None
    resolution_note: str | None = None
    opened_at: str | None = None
    resolved_at: str | None = None
    can_respond: bool


class OwnerReview(CamelModel):
    rating: int
    comment: str | None = None
    created_at: str | None = None


class OwnerJobDetail(CamelModel):
    id: str
    seq: int
    agent: SessionAgent | None = None
    action: str | None = None
    client: str
    status: str
    status_group: str
    timeline: list[TimelineStep]
    created_at: str | None = None
    paid_at: str | None = None
    deliver_deadline: str | None = None
    delivered_at: str | None = None
    accept_deadline: str | None = None
    accepted_at: str | None = None
    completed_at: str | None = None
    cancel_reason: str | None = None
    cancel_outcome: str | None = None
    failure_reason: str | None = None
    inputs: list[InputRequested]
    progress: list[ProgressLine]
    deliverable: dict[str, Any] | None = None
    spend_report: dict[str, Any] | None = None
    principal_releases: list[PrincipalReleaseRead]
    invoice: OwnerJobInvoice | None = None
    payout_transfer: PayoutTransferRead | None = None
    dispute: OwnerDispute | None = None
    review: OwnerReview | None = None


# ── Invoices (FE-27) ─────────────────────────────────────────────────────────


class OwnerInvoiceJob(CamelModel):
    id: str
    seq: int
    action: str | None = None
    status: str


class OwnerInvoiceItem(CamelModel):
    id: str
    job: OwnerInvoiceJob | None = None
    agent: SessionAgent | None = None
    client: str
    chain: str
    token: str
    status: str
    total: str
    payout: OwnerPayout | None = None
    created_at: str | None = None
    paid_at: str | None = None


class OwnerInvoiceList(CamelModel):
    items: list[OwnerInvoiceItem]
    meta: ListMeta


class OwnerInvoiceLine(CamelModel):
    kind: str
    amount: str
    platform_fee: str
    network_fee: str
    release_policy: str


class OwnerLeg(CamelModel):
    kind: str
    amount: str
    status: str
    tx_hash: str | None = None
    explorer_url: str | None = None
    hold_reason: str | None = None
    at: str | None = None


class OwnerRefund(CamelModel):
    amount: str
    status: str
    at: str | None = None


class OwnerInvoiceDetail(OwnerInvoiceItem):
    items: list[OwnerInvoiceLine]
    service_fee: str
    platform_fee: str
    network_fee: str
    principal: str
    received: str
    escrow_address: str | None = None
    legs: list[OwnerLeg]
    refunds: list[OwnerRefund]
    expires_at: str | None = None


class AdminTierDecision(CamelModel):
    review: TierReviewRead
