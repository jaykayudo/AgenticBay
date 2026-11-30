"""Sessions and their jobs for the session's user (D-25).

A session row exists before any socket connects. `POST /sessions` returns the
socket to open: the web chat (`/ws/user-agent/…`, the platform's user agent) for
callers with a user token, or the protocol socket (`/ws/user/…`) for external user
agents calling with an API key.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator.agent import orchestrator
from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.auth.session_token import create_chat_session_token
from app.auth.ws_tokens import create_user_ws_token
from app.core.config import settings
from app.dashboard.common import Page
from app.dashboard.jobs import JobFilters, job_detail, list_jobs
from app.models.agents import Agent
from app.models.disputes import DisputeReason
from app.models.invoices import Invoice
from app.models.jobs import Job
from app.models.sessions import (
    CloseReason,
    MessageDirection,
    Session,
    SessionMessage,
    SessionOrigin,
    SessionPhase,
)
from app.models.users import User
from app.payments.invoices import money
from app.schemas.dashboard import JobDetailRead, JobList
from app.schemas.sessions import (
    DisputeRead,
    InputAnswerRead,
    JobRead,
    ListMeta,
    PaidTotal,
    ReviewDraftRead,
    SessionAgent,
    SessionList,
    SessionListItem,
    SessionRead,
)
from app.sessions import messages
from app.sessions.disputes import DisputeService, serialize_dispute
from app.sessions.errors import InvalidInputError, SessionError
from app.sessions.feed import session_feed
from app.sessions.feed_models import FeedPage
from app.sessions.inputs import InputService
from app.sessions.jobs import JobService, serialize_job
from app.sessions.outbound import Outbound
from app.sessions.payment_chain import choose_payment_chain, payment_options
from app.sessions.review_draft import draft_review
from app.sessions.routing import check_prompt_fit
from app.sessions.service import SessionService

router = APIRouter(tags=["sessions"])


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class StartSessionRequest(APIModel):
    initial_prompt: str | None = Field(default=None, alias="initialPrompt", max_length=8000)
    # Start already connected to this agent (FE-28, D-93)
    agent_id: uuid.UUID | None = Field(default=None, alias="agentId")


class CancelJobRequest(APIModel):
    # The user's own words; sent to the agent with CANCEL (FE-09)
    reason: str | None = Field(default=None, min_length=1, max_length=500)


class InputAnswerRequest(APIModel):
    values: dict[str, Any] = Field(default_factory=dict)


class StartSessionResponse(APIModel):
    session_id: str
    phase: str
    created_via: str
    token: str
    ws_url: str


class SessionTokenResponse(APIModel):
    token: str
    ws_url: str


class RouteRequest(APIModel):
    prompt: str = Field(min_length=1, max_length=8000)


class OpenDisputeRequest(APIModel):
    reason: DisputeReason
    description: str = Field(min_length=1, max_length=4000)
    evidence: dict[str, Any] = Field(default_factory=dict)


def raise_http(exc: SessionError) -> None:
    """Turn a session error into an HTTP error with its code."""
    raise HTTPException(
        status_code=exc.http_status, detail={"code": exc.code, "message": exc.message}
    )


def _origin(request: Request) -> SessionOrigin:
    """API-key callers are external user agents; bearer callers use the web app."""
    if request.headers.get("x-api-key") and not request.headers.get("authorization"):
        return SessionOrigin.EXTERNAL_API
    return SessionOrigin.WEB


def _ws_base(request: Request) -> str:
    base = str(request.base_url).rstrip("/")
    return (
        "wss://" + base[len("https://") :]
        if base.startswith("https://")
        else ("ws://" + base[len("http://") :])
    )


def socket_for(request: Request, session: Session) -> SessionTokenResponse:
    """The socket the session's user side opens, with a fresh token."""
    if session.created_via == SessionOrigin.EXTERNAL_API:
        token = create_user_ws_token(user_id=session.user_id, session_id=session.id)
        base = settings.ORCHESTRATOR_WS_URL.rstrip("/")
        return SessionTokenResponse(
            token=token, ws_url=f"{base}/ws/user/{session.id}?token={token}"
        )
    token = create_chat_session_token(user_id=str(session.user_id), session_id=str(session.id))
    return SessionTokenResponse(
        token=token, ws_url=f"{_ws_base(request)}/ws/user-agent/{session.id}?token={token}"
    )


def serialize_session(session: Session, jobs: list[Job] | None = None) -> dict[str, Any]:
    """A session for API responses."""
    data: dict[str, Any] = {
        "id": str(session.id),
        "userId": str(session.user_id),
        "agentId": str(session.agent_id) if session.agent_id else None,
        "phase": session.phase.value,
        "createdVia": session.created_via.value,
        "initialPrompt": session.initial_prompt,
        "lastUserActivityAt": session.last_user_activity_at,
        "createdAt": session.created_at,
        "closedAt": session.closed_at,
        "closeReason": session.close_reason,
        "paymentChain": session.payment_chain,
    }
    if jobs is not None:
        data["jobs"] = [serialize_job(job) for job in jobs]
    return data


async def _jobs(db: AsyncSession, session_id: uuid.UUID) -> list[Job]:
    return list(await db.scalars(select(Job).where(Job.session_id == session_id).order_by(Job.seq)))


async def _commit(db: AsyncSession, out: Outbound) -> None:
    await db.commit()
    await out.flush()


# ── Sessions ──────────────────────────────────────────────────────────────────


@router.post("/sessions", response_model=StartSessionResponse, status_code=201)
async def start_session(
    request: Request,
    payload: StartSessionRequest | None = None,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> StartSessionResponse:
    """Create a session row, then open the returned socket (its token is valid 5 minutes).

    Auth: Bearer <access_token> (web chat) or x-api-key (external user agent).
    """
    session = await SessionService(db).create(
        user,
        created_via=_origin(request),
        initial_prompt=payload.initial_prompt if payload else None,
    )
    await db.commit()
    if payload is not None and payload.agent_id is not None:
        # CONNECT first (or an ERROR saying why); the user agent reads it when the chat opens
        await orchestrator.connect_for_user(session.id, payload.agent_id)
        session = await SessionService(db).load(session.id)
    socket = socket_for(request, session)
    return StartSessionResponse(
        session_id=str(session.id),
        phase=session.phase.value,
        created_via=session.created_via.value,
        token=socket.token,
        ws_url=socket.ws_url,
    )


@router.get("/sessions", response_model=SessionList)
async def list_sessions(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
    phase: SessionPhase | None = Query(default=None),
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> SessionList:
    """The caller's sessions, newest first, with a title, the agent and what was paid (FE-04)."""
    where = [Session.user_id == user.id]
    if phase is not None:
        where.append(Session.phase == phase)
    total = int(await db.scalar(select(func.count(Session.id)).where(*where)) or 0)
    rows = list(
        await db.scalars(
            select(Session)
            .where(*where)
            .order_by(Session.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    ids = [r.id for r in rows]
    titles: dict[uuid.UUID, str] = {}
    if ids:
        first = (
            select(SessionMessage.session_id, func.min(SessionMessage.seq).label("seq"))
            .where(
                SessionMessage.session_id.in_(ids),
                SessionMessage.direction == MessageDirection.USER_TO_UA,
                SessionMessage.type == "USER_MESSAGE",
            )
            .group_by(SessionMessage.session_id)
            .subquery()
        )
        for message in await db.scalars(
            select(SessionMessage).join(
                first,
                (SessionMessage.session_id == first.c.session_id)
                & (SessionMessage.seq == first.c.seq),
            )
        ):
            text = str(((message.payload or {}).get("data") or {}).get("message") or "").strip()
            if text:
                titles[message.session_id] = text
    agents = {
        a.id: a
        for a in (
            await db.scalars(
                select(Agent).where(Agent.id.in_([r.agent_id for r in rows if r.agent_id]))
            )
            if any(r.agent_id for r in rows)
            else []
        )
    }
    paid: dict[uuid.UUID, dict[tuple[str, str], Decimal]] = {}
    if ids:
        for invoice in await db.scalars(
            select(Invoice).where(Invoice.session_id.in_(ids), Invoice.paid_at.is_not(None))
        ):
            key = (invoice.token, invoice.chain.value)
            bucket = paid.setdefault(invoice.session_id, {})
            bucket[key] = bucket.get(key, Decimal(0)) + Decimal(money(invoice, invoice.total_base))

    def title(session: Session) -> str:
        text = titles.get(session.id) or (session.initial_prompt or "").strip() or "New session"
        return text if len(text) <= 80 else text[:79].rstrip() + "…"

    items = []
    for row in rows:
        agent = agents.get(row.agent_id) if row.agent_id else None
        items.append(
            SessionListItem(
                id=str(row.id),
                phase=row.phase.value,
                title=title(row),
                agent=SessionAgent(
                    id=str(agent.id),
                    name=agent.name,
                    avatar_url=agent.profile_image_url,
                    tier=agent.tier.value,
                )
                if agent
                else None,
                job_count=row.job_count,
                total_paid=[
                    PaidTotal(token=token, chain=chain, amount=format(amount.normalize(), "f"))
                    for (token, chain), amount in sorted(paid.get(row.id, {}).items())
                ],
                created_at=row.created_at,
                last_activity_at=row.last_user_activity_at,
                closed_at=row.closed_at,
            )
        )
    return SessionList(
        items=items,
        meta=ListMeta(
            total=total, page=page, page_size=page_size, has_next=page * page_size < total
        ),
    )


@router.get("/sessions/{session_id}", response_model=SessionRead)
async def get_session_detail(
    session_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> SessionRead:
    """The caller's session with its jobs."""
    try:
        session = await SessionService(db).load_for_user(session_id, user.id)
    except SessionError as exc:
        raise_http(exc)
    return SessionRead.model_validate(serialize_session(session, await _jobs(db, session_id)))


@router.get("/sessions/{session_id}/feed", response_model=FeedPage)
async def get_session_feed(
    session_id: uuid.UUID,
    after_seq: int = Query(default=0, ge=0, alias="afterSeq"),
    job_id: uuid.UUID | None = Query(default=None, alias="jobId"),
    limit: int = Query(default=200, ge=1, le=500),
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> FeedPage:
    """The session as display events (FE-05): the chat's cards, in order.

    Each invoice and each agent form appears once with its current state. With
    `jobId`, only that job's events (the job page).
    """
    try:
        session = await SessionService(db).load_for_user(session_id, user.id)
    except SessionError as exc:
        raise_http(exc)
    items, last = await session_feed(db, session, after_seq=after_seq, job_id=job_id, limit=limit)
    return FeedPage(items=items, last_seq=last)


@router.post("/sessions/{session_id}/inputs/{request_id}", response_model=InputAnswerRead)
async def answer_input(
    session_id: uuid.UUID,
    request_id: str,
    payload: InputAnswerRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> InputAnswerRead:
    """Answer an agent's form (FE-06). The values go to the agent; only a redacted copy is
    kept. 409 unless the request is open; 422 with `fields` when an answer doesn't fit."""
    out = Outbound(db)
    try:
        await SessionService(db, out).load_for_user(session_id, user.id)
        request = await InputService(db, out).answer_from_user(
            session_id, request_id, payload.values
        )
    except InvalidInputError as exc:
        raise HTTPException(
            status_code=422, detail={"code": exc.code, "message": exc.message, "fields": exc.fields}
        ) from exc
    except SessionError as exc:
        raise_http(exc)
    await _commit(db, out)
    return InputAnswerRead(
        request_id=request.request_id,
        status=request.status.value,
        answered_by=request.answered_by.value if request.answered_by else None,
    )


@router.get("/sessions/{session_id}/messages")
async def get_session_messages(
    session_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """The session's transcript, in order."""
    try:
        await SessionService(db).load_for_user(session_id, user.id)
    except SessionError as exc:
        raise_http(exc)
    return [messages.serialize(m) for m in await messages.transcript(db, session_id)]


class PaymentChainRequest(APIModel):
    chain: str = Field(min_length=1, max_length=32)


@router.get("/sessions/{session_id}/payment-options")
async def get_payment_options(
    session_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Chains this session can pay on (the agent's payable chains its actions accept)."""
    try:
        session = await SessionService(db).load_for_user(session_id, user.id)
    except SessionError as exc:
        raise_http(exc)
    return await payment_options(db, session)


@router.put("/sessions/{session_id}/payment-chain")
async def put_payment_chain(
    session_id: uuid.UUID,
    payload: PaymentChainRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Choose the chain to pay on (C-1); only while no invoice of the session is open."""
    out = Outbound(db)
    try:
        session = await SessionService(db, out).load_for_user(session_id, user.id)
        await choose_payment_chain(db, out, session, payload.chain)
    except SessionError as exc:
        raise_http(exc)
    await _commit(db, out)
    return await payment_options(db, await SessionService(db).load(session_id))


@router.post("/sessions/{session_id}/token", response_model=SessionTokenResponse)
async def session_token(
    session_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> SessionTokenResponse:
    """A fresh socket token, to reconnect (missed messages are replayed)."""
    try:
        session = await SessionService(db).load_for_user(session_id, user.id)
    except SessionError as exc:
        raise_http(exc)
    return socket_for(request, session)


@router.post("/sessions/{session_id}/route")
async def route_prompt(
    session_id: uuid.UUID,
    payload: RouteRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """New-session routing: does the prompt fit this session's agent?

    `redirectSessionId` is set when a new session was created for the prompt;
    `askUser` when the model isn't sure and the user should decide.
    """
    try:
        session = await SessionService(db).load_for_user(session_id, user.id)
        result = await check_prompt_fit(db, session, user, payload.prompt)
    except SessionError as exc:
        raise_http(exc)
    await db.commit()
    return {
        "fits": result.fits,
        "action": result.action,
        "confidence": result.confidence,
        "reason": result.reason,
        "redirectSessionId": str(result.redirect_session_id)
        if result.redirect_session_id
        else None,
        "askUser": result.ask_user,
    }


@router.post("/sessions/{session_id}/close")
async def close_session(
    session_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Close the session (never moves money). 409 while a job is open."""
    out = Outbound(db)
    try:
        await SessionService(db, out).load_for_user(session_id, user.id)
        await SessionService(db, out).close(session_id, CloseReason.USER)
    except SessionError as exc:
        raise_http(exc)
    await _commit(db, out)
    session = await SessionService(db).load(session_id)
    return serialize_session(session)


# ── Jobs ──────────────────────────────────────────────────────────────────────


@router.get("/jobs", response_model=JobList)
async def get_jobs(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
    agent_id: uuid.UUID | None = Query(default=None, alias="agentId"),
    min_amount: Decimal | None = Query(default=None, alias="minAmount", ge=0),
    max_amount: Decimal | None = Query(default=None, alias="maxAmount", ge=0),
    status_group: Literal["all", "active", "completed", "cancelled", "disputed"] = Query(
        default="all", alias="status"
    ),
    sort: Literal["created_desc"] = Query(default="created_desc"),
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The caller's jobs, newest first, with the agents they used as filter facets
    (FE-07). `status` is a group: active, completed, cancelled, disputed or all;
    amounts are in USDC on the job's paid total; dates are inclusive (UTC)."""
    del sort  # one order for now
    filters = JobFilters(
        start=start,
        end=end,
        agent_id=agent_id,
        min_amount=min_amount,
        max_amount=max_amount,
        status=None if status_group == "all" else status_group,
    )
    return await list_jobs(db, user.id, filters, Page(page, page_size))


@router.get("/jobs/{job_id}", response_model=JobDetailRead)
async def get_job(
    job_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """One of the caller's jobs with its agent, invoices, timeline, dispute, review and
    what the user may do next (FE-08)."""
    try:
        job = await JobService(db).load_for_user(job_id, user.id)
    except SessionError as exc:
        raise_http(exc)
    return await job_detail(db, job)


@router.post("/jobs/{job_id}/accept", response_model=JobRead)
async def accept_job(
    job_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> JobRead:
    """Accept a delivered job now (D-23); the agent is paid."""
    out = Outbound(db)
    jobs = JobService(db, out)
    try:
        await jobs.load_for_user(job_id, user.id)
        job = await jobs.accept(job_id)
    except SessionError as exc:
        raise_http(exc)
    await _commit(db, out)
    return JobRead.model_validate(serialize_job(job))


@router.post("/jobs/{job_id}/cancel", response_model=JobRead)
async def cancel_job(
    job_id: uuid.UUID,
    payload: CancelJobRequest | None = None,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> JobRead:
    """Cancel a job not yet delivered (D-52). In progress, the agent is asked first; the
    `reason` goes with the CANCEL and shows on the job (FE-09)."""
    out = Outbound(db)
    jobs = JobService(db, out)
    try:
        await jobs.load_for_user(job_id, user.id)
        job = await jobs.request_cancel(job_id, payload.reason if payload else None)
    except SessionError as exc:
        raise_http(exc)
    await _commit(db, out)
    return JobRead.model_validate(serialize_job(job))


@router.post("/jobs/{job_id}/review/draft", response_model=ReviewDraftRead)
async def review_draft(
    job_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> ReviewDraftRead:
    """A suggested rating and comment for your accepted job (FE-10). Never posts it;
    at most once a minute per job."""
    try:
        draft = await draft_review(db, job_id, user.id)
    except SessionError as exc:
        raise_http(exc)
    return ReviewDraftRead(rating=draft.rating, comment=draft.comment)


@router.post(
    "/jobs/{job_id}/disputes", status_code=status.HTTP_201_CREATED, response_model=DisputeRead
)
async def open_dispute(
    job_id: uuid.UUID,
    payload: OpenDisputeRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> DisputeRead:
    """Dispute a delivered job inside its acceptance window (D-53)."""
    out = Outbound(db)
    try:
        dispute = await DisputeService(db, out).open(
            job_id,
            user.id,
            reason=payload.reason,
            description=payload.description,
            evidence=payload.evidence,
        )
    except SessionError as exc:
        raise_http(exc)
    await _commit(db, out)
    return DisputeRead.model_validate(serialize_dispute(dispute))


@router.get("/disputes/{dispute_id}", response_model=DisputeRead)
async def get_dispute(
    dispute_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> DisputeRead:
    """A dispute, for the user who opened it or the owner of the agent."""
    disputes = DisputeService(db)
    try:
        dispute = await disputes.load(dispute_id)
        job = await JobService(db).load(dispute.job_id)
    except SessionError as exc:
        raise_http(exc)
    agent = await db.get(Agent, job.agent_id)
    if user.id not in {dispute.opened_by_user_id, agent.owner_id if agent else None}:
        raise HTTPException(status_code=404, detail="Dispute not found.")
    return DisputeRead.model_validate(serialize_dispute(dispute))


@router.post("/disputes/{dispute_id}/withdraw", response_model=DisputeRead)
async def withdraw_dispute(
    dispute_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> DisputeRead:
    """Withdraw your dispute: the job counts as accepted and the agent is paid."""
    out = Outbound(db)
    try:
        dispute = await DisputeService(db, out).withdraw(dispute_id, user.id)
    except SessionError as exc:
        raise_http(exc)
    await _commit(db, out)
    return DisputeRead.model_validate(serialize_dispute(dispute))
