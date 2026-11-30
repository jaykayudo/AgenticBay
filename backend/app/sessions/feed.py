"""The session feed (FE-05, D-66, D-86, D-118): the transcript as display events.

`FeedBuilder.events()` projects `session_messages` in `seq` order:

- the user's messages, the user agent's replies and modals, and its steps (what it
  sent the orchestrator, with the filled arguments);
- the orchestrator's results to the user agent (search results, the connected
  agent, invoices, progress, deliveries, errors);
- never the traffic between the orchestrator and the service agent
  (`ORC_TO_SA`, `SA_TO_ORC`): those return None. The user agent's own LLM messages
  aren't in `session_messages` at all.

Invoices and agent forms are shown with their **current** state. On read
(`collapse_invoices`) each appears once, at the seq of its first message; live
pushes send a new event per message and the client updates the card by invoice
id or request id.
Answers that come later (a prompt's answer, an approval, a posted review) are
filled in on read, so a reload rebuilds the same cards in the same state.
"""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agents import Agent
from app.models.invoices import Invoice, InvoiceItemKind
from app.models.jobs import Job, JobStatus
from app.models.reviews import Review
from app.models.sessions import (
    MessageDirection,
    Session,
    SessionInputRequest,
    SessionMessage,
)
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.payments.core.enums import Chain
from app.payments.invoices import money
from app.payments.registry import chain_config
from app.sessions import feed_models as fm

HIDDEN = frozenset({MessageDirection.ORC_TO_SA, MessageDirection.SA_TO_ORC})
INVOICE_TYPES = frozenset(
    {
        "PAYMENT_REQUIRED",
        "INVOICE_UPDATE",
        "INVOICE_PARTIALLY_PAID",
        "PAYMENT_CONFIRMED",
        "INVOICE_EXPIRED",
    }
)
# Messages that (re)show an agent's form; on read each form appears once
INPUT_TYPES = frozenset({"INPUT_REQUIRED", "INPUT_PREFILLED", "INPUT_CANCELLED"})
SECRET_FORMATS = frozenset({"password", "secret"})
REDACTED = "••••"

_JOB_TEXT: dict[str, tuple[str, fm.Tone]] = {
    "CREATED": ("{label} started", "info"),
    "AWAITING_PAYMENT": ("{label} is waiting for payment", "warning"),
    "IN_PROGRESS": ("{label}: the agent is working", "info"),
    "DELIVERED": ("{label} was delivered", "warning"),
    "ACCEPTED": ("{label} accepted · the agent is paid", "success"),
    "SETTLED": ("{label} completed", "success"),
    "EXPIRED": ("{label} ended: the invoice expired unpaid", "muted"),
    "CANCELLED": ("{label} cancelled", "muted"),
    "FAILED": ("{label} failed · the service fee is refunded", "danger"),
    "DISPUTED": ("{label} is disputed · under review", "danger"),
    "RESOLVED": ("{label}: the dispute was resolved", "success"),
}


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def _str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str)
    return str(value)


def is_secret(schema: dict[str, Any], field: str) -> bool:
    """A field the user agent never fills and the feed never shows."""
    prop = (schema.get("properties") or {}).get(field) or {}
    return str(prop.get("format") or "").lower() in SECRET_FORMATS


def redact(schema: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """The values with secret fields replaced."""
    return {k: (REDACTED if is_secret(schema, k) else v) for k, v in values.items()}


def form_values(
    schema: dict[str, Any], values: dict[str, Any], by_agent: set[str]
) -> list[fm.FormValue]:
    """Labelled values for display (titles from the schema)."""
    props = schema.get("properties") or {}
    return [
        fm.FormValue(
            label=str((props.get(k) or {}).get("title") or k),
            value=REDACTED if is_secret(schema, k) else _str(v),
            secret=is_secret(schema, k),
            by_agent=k in by_agent,
        )
        for k, v in values.items()
    ]


class FeedBuilder:
    """Projects one session's messages; load once, then `events()`."""

    def __init__(self, db: AsyncSession, session: Session) -> None:
        self.db = db
        self.session = session
        self.jobs: dict[uuid.UUID, Job] = {}
        self.invoices: dict[uuid.UUID, Invoice] = {}
        self.agents: dict[str, Agent] = {}
        self.inputs: dict[str, SessionInputRequest] = {}
        self.agent_payments: dict[uuid.UUID, list[Transfer]] = {}
        self.refunds: dict[uuid.UUID, Transfer] = {}
        self.reviews: dict[uuid.UUID, Review] = {}

    async def load(self, messages: list[SessionMessage]) -> FeedBuilder:
        """Everything the projection looks up, in a few queries."""
        sid = self.session.id
        self.jobs = {
            j.id: j for j in await self.db.scalars(select(Job).where(Job.session_id == sid))
        }
        self.invoices = {
            i.id: i for i in await self.db.scalars(select(Invoice).where(Invoice.session_id == sid))
        }
        agent_ids = {str(self.session.agent_id)} if self.session.agent_id else set()
        for m in messages:
            data = (m.payload or {}).get("data") or {}
            if m.type == "SEARCH_AGENT" and m.direction == MessageDirection.ORC_TO_UA:
                agent_ids |= {str(a.get("id")) for a in data.get("agents") or []}
            elif m.type in ("CONNECT", "CONNECT_AGENT"):
                agent_ids.add(str(data.get("agent_id")))
        parsed = [u for u in (_uuid(a) for a in agent_ids) if u]
        if parsed:
            self.agents = {
                str(a.id): a
                for a in await self.db.scalars(select(Agent).where(Agent.id.in_(parsed)))
            }
        self.inputs = {
            r.request_id: r
            for r in await self.db.scalars(
                select(SessionInputRequest).where(SessionInputRequest.session_id == sid)
            )
        }
        if self.invoices:
            for t in await self.db.scalars(
                select(Transfer).where(Transfer.invoice_id.in_(list(self.invoices)))
            ):
                if t.invoice_id is None:
                    continue
                if t.kind == TransferKind.PAY_INVOICE:
                    self.agent_payments.setdefault(t.invoice_id, []).append(t)
                elif t.kind == TransferKind.REFUND and t.tx_hash:
                    self.refunds[t.invoice_id] = t
        if self.jobs:
            self.reviews = {
                r.job_id: r
                for r in await self.db.scalars(
                    select(Review).where(Review.job_id.in_(list(self.jobs)))
                )
            }
        return self

    # ── Helpers ────────────────────────────────────────────────────────────────

    def job_label(self, job_id: uuid.UUID | None) -> str | None:
        """ "Job #2 · summarize", or None."""
        job = self.jobs.get(job_id) if job_id else None
        if job is None:
            return None
        return f"Job #{job.seq} · {job.action}" if job.action else f"Job #{job.seq}"

    def agent_summary(self, raw: dict[str, Any]) -> fm.AgentSummary:
        """An agent row for search results and the connected card."""
        agent = self.agents.get(str(raw.get("id") or raw.get("agent_id")))
        rng = raw.get("price_range")
        rating = raw.get("rating", agent.avg_rating if agent else None)
        return fm.AgentSummary(
            id=str(raw.get("id") or raw.get("agent_id") or ""),
            name=str(raw.get("name") or (agent.name if agent else "Agent")),
            avatar_url=agent.profile_image_url if agent else None,
            tier=agent.tier.value if agent else None,
            rating=f"{Decimal(str(rating)):.1f}" if rating not in (None, "") else None,
            price_range=fm.FeedPriceRange.model_validate(rng) if isinstance(rng, dict) else None,
            chains=list(raw.get("payable_chains") or []),
            reason=raw.get("reason") or raw.get("match_reason"),
        )

    def invoice_data(self, invoice: Invoice) -> fm.InvoiceData:
        """The invoice card's data from the current invoice row."""
        service = sum(
            (i.amount_base for i in invoice.items if i.kind == InvoiceItemKind.SERVICE_FEE),
            Decimal(0),
        )
        principal = sum(
            (i.amount_base for i in invoice.items if i.kind == InvoiceItemKind.PRINCIPAL),
            Decimal(0),
        )
        target = invoice.deposit_target
        payments = self.agent_payments.get(invoice.id, [])
        in_flight = any(
            t.status
            not in (TransferStatus.CONFIRMED, TransferStatus.FAILED, TransferStatus.CANCELLED)
            for t in payments
        )
        open_ = invoice.status.value in ("PENDING", "PARTIALLY_PAID")
        refund = self.refunds.get(invoice.id)
        try:
            explorer = chain_config(Chain(invoice.chain)).explorer_tx_url or None
        except Exception:  # noqa: BLE001 - a missing config only hides the link
            explorer = None
        return fm.InvoiceData(
            id=str(invoice.id),
            job_id=str(invoice.job_id),
            status=invoice.status.value,
            chain=invoice.chain.value,
            token=invoice.token,
            service_fee=money(invoice, service),
            principal=money(invoice, principal) if principal else None,
            network_fee=money(invoice, invoice.network_fee_base),
            total=money(invoice, invoice.total_base),
            received=money(invoice, invoice.received_base) if invoice.received_base else None,
            pay_to=target.address if target else None,
            memo=target.to_ref if target and target.to_ref else None,
            expires_at=invoice.expires_at.isoformat() if invoice.expires_at else None,
            refund_address=invoice.refund_address,
            refund_tx_hash=refund.tx_hash if refund else None,
            explorer_tx=explorer,
            payer="agent" if payments else "user",
            phase="paying_with_agent"
            if open_ and in_flight
            else ("seen" if open_ and invoice.detected_at else "idle"),
            replaced_by=str(invoice.replaced_by_id) if invoice.replaced_by_id else None,
        )

    def job_done_state(self, job: Job | None) -> str:
        """Delivered, accepted or disputed, from the job's current status."""
        if job is None:
            return "delivered"
        if job.status in (JobStatus.ACCEPTED, JobStatus.SETTLED):
            return "accepted"
        if job.status in (JobStatus.DISPUTED, JobStatus.RESOLVED):
            return "disputed"
        return "delivered"

    # ── Projection ─────────────────────────────────────────────────────────────

    def project(self, m: SessionMessage, context: dict[str, Any]) -> fm.FeedEvent | None:
        """One message as an event, or None (hidden or not shown)."""
        if m.direction in HIDDEN:
            return None
        payload = m.payload or {}
        data: dict[str, Any] = payload.get("data") or {}
        job_id = m.job_id or _uuid(data.get("job_id") or data.get("jobId"))
        base: dict[str, Any] = {
            "seq": m.seq,
            "at": m.created_at.isoformat() if m.created_at else "",
            "job_id": str(job_id) if job_id else None,
            "job_label": self.job_label(job_id),
        }
        d, t = m.direction, m.type

        if d == MessageDirection.USER_TO_UA:
            if t == "USER_MESSAGE" and str(data.get("message") or "").strip():
                return fm.UserMessageEvent(
                    side="user", data=fm.UserMessageData(text=str(data["message"])), **base
                )
            return None

        if d == MessageDirection.UA_TO_USER:
            if t == "AGENT_MESSAGE":
                kind = str(data.get("message_type") or "info")
                level: Literal["info", "warning", "error"] = (
                    "error" if kind == "error" else ("warning" if kind == "warning" else "info")
                )
                return fm.AgentMessageEvent(
                    side="agent",
                    data=fm.AgentMessageData(text=_str(data.get("message")), level=level),
                    **base,
                )
            if t == "USER_PROMPT_MODAL":
                return fm.UserPromptEvent(
                    side="agent",
                    data=fm.UserPromptData(
                        question=_str(data.get("question")),
                        choices=[str(c) for c in data.get("options") or []],
                        input_type=str(data.get("input_type") or "text"),
                    ),
                    **base,
                )
            if t == "PAYMENT_CONFIRMATION_REQUIRED":
                return fm.PaymentConfirmationEvent(
                    side="agent",
                    data=fm.PaymentConfirmationData(
                        invoice_id=str(data.get("invoice_id")),
                        amount=_str(data.get("amount")),
                        token=str(data.get("token") or "USDC"),
                        reason=data.get("reason"),
                    ),
                    **base,
                )
            if t == "REVIEW_PROMPT_MODAL":
                jid = _uuid(data.get("job_id"))
                review = self.reviews.get(jid) if jid else None
                base.update(job_id=str(jid) if jid else None, job_label=self.job_label(jid))
                return fm.ReviewPromptEvent(
                    side="agent",
                    data=fm.ReviewPromptData(
                        rating=review.rating if review else data.get("suggested_rating"),
                        comment=(review.body if review else data.get("suggested_comment")),
                        drafted=review is None and bool(data.get("suggested_rating")),
                        posted=review is not None,
                    ),
                    **base,
                )
            if t == "SESSION_REDIRECT":
                return fm.SessionRedirectEvent(
                    side="system",
                    data=fm.SessionRedirectData(
                        href=f"/user-dashboard/sessions/{data.get('session_id')}",
                        reason=_str(data.get("reason")) or "This needs a different agent.",
                    ),
                    **base,
                )
            return None  # SESSION_COMPLETE: the orchestrator's SESSION_CLOSED is shown

        if d == MessageDirection.UA_TO_ORC:
            return self._step(t, data, base, context)

        # ORC_TO_UA
        if t == "SEARCH_AGENT":
            return fm.SearchResultsEvent(
                side="system",
                data=fm.SearchResultsData(
                    query=str(context.get("query") or ""),
                    results=[self.agent_summary(a) for a in data.get("agents") or []],
                ),
                **base,
            )
        if t == "CONNECT":
            agent = self.agents.get(str(data.get("agent_id")))
            actions = []
            for a in data.get("actions") or []:
                pricing = a.get("pricing") or {}
                funding = a.get("funding") or None
                actions.append(
                    fm.ActionSummary(
                        name=str(a.get("name")),
                        description=_str(a.get("description")),
                        price=str(pricing["amount"])
                        if pricing.get("model") == "FIXED" and pricing.get("amount")
                        else None,
                        token=str(pricing.get("token") or "USDC"),
                        funding=fm.Funding(
                            max_principal=str(funding.get("max_principal")),
                            purpose=_str(funding.get("purpose")),
                        )
                        if isinstance(funding, dict) and funding.get("max_principal")
                        else None,
                    )
                )
            return fm.AgentConnectedEvent(
                side="system",
                data=fm.AgentConnectedData(
                    agent=fm.ConnectedAgent(
                        **self.agent_summary(
                            {
                                "id": data.get("agent_id"),
                                "payable_chains": data.get("payable_chains"),
                            }
                        ).model_dump(),
                        description=agent.description
                        if agent
                        else _str(data.get("capabilities"))[:400],
                    ),
                    actions=actions,
                ),
                **base,
            )
        if t == "PAYMENT_CHAIN_REQUIRED":
            return fm.ChainChoiceEvent(
                side="system",
                data=fm.ChainChoiceData(
                    chains=[str(c) for c in data.get("chains") or []],
                    selected=self.session.payment_chain,
                ),
                **base,
            )
        if t == "SERVICE_AGENT":
            if "data" in data:
                text = _str(data.get("data"))
                return fm.AgentOutputEvent(
                    side="system", data=fm.AgentOutputData(message=text[:4000]), **base
                )
            progress = data.get("progress")
            return fm.AgentOutputEvent(
                side="system",
                data=fm.AgentOutputData(
                    message=_str(data.get("message")) or "Working…",
                    progress=(float(progress) / 100)
                    if isinstance(progress, (int, float))
                    else None,
                ),
                **base,
            )
        if t in INVOICE_TYPES:
            invoice_id = _uuid(
                data.get("invoice_id")
                or data.get("invoiceId")
                or (data.get("invoice") or {}).get("invoiceId")
            )
            invoice = self.invoices.get(invoice_id) if invoice_id else None
            if invoice is None:
                return None
            if invoice.job_id:
                base.update(job_id=str(invoice.job_id), job_label=self.job_label(invoice.job_id))
            return fm.InvoiceEvent(side="system", data=self.invoice_data(invoice), **base)
        if t == "PRINCIPAL_RELEASED":
            agent = self.agents.get(str(self.session.agent_id))
            return fm.PrincipalReleasedEvent(
                side="system",
                data=fm.PrincipalReleasedData(
                    amount=_str(data.get("principal") or data.get("amount")),
                    token=str(data.get("token") or "USDC"),
                    agent_name=agent.name if agent else "The agent",
                    network_fee=_str(data.get("network_fee") or "0"),
                    tx_hash=data.get("tx_hash"),
                    explorer_tx=(data.get("explorer_url") or "").replace(
                        str(data.get("tx_hash") or ""), "{tx_hash}"
                    )
                    or None,
                ),
                **base,
            )
        if t == "JOB_UPDATE":
            status = str(data.get("status") or "")
            label = self.job_label(job_id) or "The job"
            text, tone = _JOB_TEXT.get(status, ("{label}: " + status.lower(), "info"))
            if data.get("cancelPending"):
                text, tone = "{label}: cancel requested, waiting for the agent", "warning"
            elif status == "CANCELLED" and data.get("cancelOutcome"):
                text = "{label} cancelled · " + str(data["cancelOutcome"]).replace("_", " ").lower()
            return fm.JobUpdateEvent(
                side="system",
                data=fm.JobUpdateData(text=text.format(label=label), tone=tone, status=status),
                **base,
            )
        if t == "JOB_DONE":
            job = self.jobs.get(job_id) if job_id else None
            report = data.get("spend_report") or data.get("spendReport") or {}
            items = report.get("items") if isinstance(report, dict) else report
            return fm.JobDoneEvent(
                side="system",
                data=fm.JobDoneData(
                    message=_str(data.get("message")),
                    details=data.get("details") or None,
                    spend_report=[
                        fm.SpendLine(
                            description=_str(i.get("description")),
                            amount=_str(i.get("amount")),
                            link=i.get("receipt_url") or i.get("tx_hash"),
                        )
                        for i in (items or [])
                        if isinstance(i, dict)
                    ],
                    accept_by=job.accept_deadline.isoformat()
                    if job and job.accept_deadline
                    else None,
                    state=self.job_done_state(job),  # type: ignore[arg-type]
                ),
                **base,
            )
        if t in INPUT_TYPES:
            request = self.inputs.get(str(data.get("request_id")))
            if request is None:
                return None
            prefill = {
                k: v for k, v in (request.prefill or {}).items() if not is_secret(request.schema, k)
            }
            return fm.InputRequiredEvent(
                side="system",
                data=fm.InputRequiredData(
                    request_id=request.request_id,
                    message=request.message,
                    schema=request.schema,
                    prefilled=prefill,
                    filled_by_agent=sorted(prefill),
                    status=request.status.value,
                ),
                **base,
            )
        if t == "INPUT_ANSWERED":
            request = self.inputs.get(str(data.get("request_id")))
            if request is None or request.values_redacted is None:
                return None
            by_agent = set((request.prefill or {}).keys()) if request.answered_by else set()
            return fm.InputsProvidedEvent(
                side="user",
                data=fm.InputsProvidedData(
                    request_id=request.request_id,
                    values=form_values(request.schema, request.values_redacted, by_agent),
                    answered_by=(request.answered_by.value if request.answered_by else "USER"),
                ),
                **base,
            )
        if t == "ERROR":
            return fm.ErrorEvent(
                side="system",
                data=fm.ErrorData(message=_str(data.get("message")) or "Something went wrong."),
                **base,
            )
        if t == "SESSION_CLOSED":
            reason = str(data.get("reason") or "closed").replace("_", " ").lower()
            return fm.SessionClosedEvent(
                side="system", data=fm.SessionClosedData(reason=reason), **base
            )
        return None

    def _step(
        self, t: str, data: dict[str, Any], base: dict[str, Any], context: dict[str, Any]
    ) -> fm.FeedEvent | None:
        def step(
            kind: str, label: str, arguments: list[fm.FormValue] | None = None
        ) -> fm.StepSentEvent:
            return fm.StepSentEvent(
                side="user",
                data=fm.StepSentData(step=kind, label=label, arguments=arguments or []),  # type: ignore[arg-type]
                **base,
            )

        job_ref = _uuid(data.get("job_id"))
        job_name = self.job_label(job_ref) or "the job"
        if t == "SEARCH_AGENT":
            query = _str(data.get("message"))
            context["query"] = query
            return step("search", f"Searching for “{query}”")
        if t == "CONNECT_AGENT":
            agent = self.agents.get(str(data.get("agent_id")))
            return step("connect", f"Connecting to {agent.name if agent else 'the agent'}")
        if t == "SERVICE_AGENT":
            arguments = data.get("arguments") or {}
            values = (
                [fm.FormValue(label=str(k), value=_str(v)[:500]) for k, v in arguments.items()]
                if isinstance(arguments, dict)
                else []
            )
            return step("service", f"Running {data.get('command')}", values)
        if t == "ACCEPT":
            return step("accept", f"Accepting {job_name}")
        if t == "CANCEL":
            return step("cancel", f"Cancelling {job_name}")
        if t == "DISPUTE":
            return step("dispute", f"Disputing {job_name}")
        if t == "CLOSE":
            return step("close", "Closing the session")
        return None  # PROVIDE_INPUT: shown as inputs_provided

    async def events(
        self, messages: list[SessionMessage], *, collapse_invoices: bool = True
    ) -> list[fm.FeedEvent]:
        """The projected events, with later answers filled in."""
        context: dict[str, Any] = {}
        out: list[fm.FeedEvent] = []
        seen_invoices: set[str] = set()
        seen_forms: set[str] = set()
        for m in messages:
            event = self.project(m, context)
            if event is None:
                if m.direction == MessageDirection.USER_TO_UA and m.type == "MODAL_RESPONSE":
                    _apply_answer(out, (m.payload or {}).get("data") or {})
                continue
            if isinstance(event, fm.InvoiceEvent) and collapse_invoices:
                if event.data.id in seen_invoices:
                    continue
                seen_invoices.add(event.data.id)
            if isinstance(event, fm.InputRequiredEvent) and collapse_invoices:
                if event.data.request_id in seen_forms:
                    continue
                seen_forms.add(event.data.request_id)
            out.append(event)
        if collapse_invoices:
            _mark_chosen(out)
        return out


def _apply_answer(events: list[fm.FeedEvent], answer: dict[str, Any]) -> None:
    """A MODAL_RESPONSE answers the latest open prompt or approval."""
    kind = str(answer.get("type") or "").upper()
    for event in reversed(events):
        if (
            isinstance(event, fm.PaymentConfirmationEvent)
            and event.data.state == "open"
            and kind
            in (
                "PAYMENT_CONFIRMATION",
                "MODAL_RESPONSE",
            )
        ):
            if kind == "PAYMENT_CONFIRMATION" or "approved" in answer:
                event.data.state = "approved" if answer.get("approved") else "declined"
                return
        if (
            isinstance(event, fm.UserPromptEvent)
            and event.data.answer is None
            and kind in ("USER_PROMPT", "MODAL_RESPONSE", "")
        ):
            value = answer.get("value")
            event.data.answer = (
                ", ".join(map(str, value)) if isinstance(value, list) else _str(value)
            )
            return


def _mark_chosen(events: list[fm.FeedEvent]) -> None:
    """Highlight the agent the session connected to in its search results."""
    connected = next((e for e in events if isinstance(e, fm.AgentConnectedEvent)), None)
    if connected is None:
        return
    for event in events:
        if isinstance(event, fm.SearchResultsEvent):
            event.data.highlight_id = connected.data.agent.id


async def session_feed(
    db: AsyncSession,
    session: Session,
    *,
    after_seq: int = 0,
    job_id: uuid.UUID | None = None,
    limit: int = 200,
    collapse_invoices: bool = True,
) -> tuple[list[fm.FeedEvent], int]:
    """The feed after `after_seq` (or one job's events), and the session's last seq.

    The projection reads the whole transcript (prompt answers and invoice collapsing
    depend on what came before and after), then filters.
    """
    rows = list(
        await db.scalars(
            select(SessionMessage)
            .where(SessionMessage.session_id == session.id)
            .order_by(SessionMessage.seq)
        )
    )
    builder = await FeedBuilder(db, session).load(rows)
    events = await builder.events(rows, collapse_invoices=collapse_invoices)
    jid = str(job_id) if job_id else None
    picked = [e for e in events if e.seq > after_seq and (jid is None or e.job_id == jid)]
    last = rows[-1].seq if rows else 0
    return picked[:limit], last


__all__ = ["FeedBuilder", "REDACTED", "is_secret", "redact", "session_feed"]
