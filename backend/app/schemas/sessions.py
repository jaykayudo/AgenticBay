"""Typed responses for sessions, jobs, invoices and disputes (FE-30, Phase 14).

The serializers in `app/sessions` and `app/payments` build camelCase dicts; these
models validate them (by alias) so the OpenAPI schema and the web app's generated
types describe them."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class JobRead(CamelModel):
    job_id: str
    session_id: str
    seq: int
    status: str
    action: str | None = None
    arguments: dict[str, Any] | None = None
    deliverable: dict[str, Any] | None = None
    spend_report: dict[str, Any] | None = None
    paid_at: str | None = None
    deliver_deadline: str | None = None
    delivered_at: str | None = None
    accept_deadline: str | None = None
    accepted_at: str | None = None
    accepted_automatically: bool = False
    cancel_requested_at: str | None = None
    cancelled_at: str | None = None
    cancel_reason: str | None = None
    cancel_outcome: str | None = None
    cancel_note: str | None = None
    failed_at: str | None = None
    failure_reason: str | None = None
    created_at: str | None = None


class SessionRead(CamelModel):
    id: str
    user_id: str
    agent_id: str | None = None
    phase: str
    created_via: str
    initial_prompt: str | None = None
    last_user_activity_at: datetime | None = None
    created_at: datetime | None = None
    closed_at: datetime | None = None
    close_reason: str | None = None
    payment_chain: str | None = None
    jobs: list[JobRead] | None = None


class SessionAgent(CamelModel):
    id: str
    name: str
    avatar_url: str | None = None
    tier: str | None = None


class PaidTotal(CamelModel):
    token: str
    chain: str
    amount: str


class SessionListItem(CamelModel):
    id: str
    phase: str
    title: str
    agent: SessionAgent | None = None
    job_count: int
    total_paid: list[PaidTotal] = Field(default_factory=list)
    created_at: datetime
    last_activity_at: datetime | None = None
    closed_at: datetime | None = None


class ListMeta(CamelModel):
    total: int
    page: int
    page_size: int
    has_next: bool


class SessionList(CamelModel):
    items: list[SessionListItem]
    meta: ListMeta


class DisputeRead(CamelModel):
    id: str
    job_id: str
    opened_by_user_id: str
    reason: str
    description: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    agent_response: str | None = None
    agent_responded_at: datetime | None = None
    status: str
    outcome: str | None = None
    resolution_note: str | None = None
    opened_at: datetime | None = None
    review_started_at: datetime | None = None
    resolved_at: datetime | None = None


class InvoiceItemRead(CamelModel):
    kind: str
    amount: str
    fee_rate_bps: int | None = None
    platform_fee: str | None = None
    network_fee: str | None = None
    release_policy: str | None = None


class DepositTargetRead(CamelModel):
    address: str
    to_ref: str | None = None


class InvoiceRead(CamelModel):
    invoice_id: str
    job_id: str
    session_id: str
    agent_id: str
    chain: str
    token: str
    status: str
    action: str | None = None
    description: str | None = None
    breakdown: dict[str, Any] | None = None
    total: str
    total_base: str
    received: str
    received_base: str
    network_fee: str
    platform_fee: str
    principal: str
    items: list[InvoiceItemRead]
    deposit_target: DepositTargetRead | None = None
    expires_at: str | None = None
    detected_at: str | None = None
    paid_at: str | None = None
    expired_at: str | None = None
    cancelled_at: str | None = None
    refund_address: str | None = None
    refund_hold_until: str | None = None
    created_at: str | None = None


class DepositRead(CamelModel):
    id: str
    chain: str
    token: str
    tx_hash: str
    event_index: int = 0
    explorer_url: str | None = None
    from_address: str
    to_address: str
    to_ref: str | None = None
    amount: str | None = None
    amount_base: str
    confirmation: str
    match_status: str
    block_time: datetime | None = None
    observed_at: datetime | None = None
    invoice_id: str | None = None
    at: str | None = None


class RefundRead(CamelModel):
    id: str
    kind: str
    amount: str
    status: str
    to_address: str
    tx_hash: str | None = None
    explorer_url: str | None = None
    at: str | None = None


class InvoiceJobRef(CamelModel):
    id: str
    seq: int
    action: str | None = None
    status: str


class InvoiceDetailRead(InvoiceRead):
    refund_address_source: str | None = None
    payer_kind: str | None = None
    refund_address_suggestion: str | None = None
    deposits: list[DepositRead] = Field(default_factory=list)
    refunds: list[RefundRead] = Field(default_factory=list)
    agent: SessionAgent | None = None
    job: InvoiceJobRef | None = None


class PaymentRequestRead(CamelModel):
    invoice_id: str
    chain: str
    token: str
    amount: str
    address: str
    to_ref: str | None = None
    uri: str
    qr: str
    extra: dict[str, Any] = Field(default_factory=dict)
    payer: str | None = None
    payer_connected: bool = False
    expires_at: datetime | None = None


class PayInvoiceRead(CamelModel):
    status: str
    amount: str | None = None
    token: str | None = None
    transfer_id: str | None = None
    reason: str | None = None


class InputAnswerRead(CamelModel):
    request_id: str
    status: str
    answered_by: str | None = None


class ReviewDraftRead(CamelModel):
    rating: int
    comment: str
