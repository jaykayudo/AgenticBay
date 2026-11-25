"""Sessions and their jobs for the session's user (D-25).

A session row exists before any socket connects. `POST /sessions` returns the
socket to open: the web chat (`/ws/user-agent/…`, the platform's user agent) for
callers with a user token, or the protocol socket (`/ws/user/…`) for external user
agents calling with an API key.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.auth.session_token import create_chat_session_token
from app.auth.ws_tokens import create_user_ws_token
from app.core.config import settings
from app.models.agents import Agent
from app.models.disputes import DisputeReason
from app.models.jobs import Job
from app.models.sessions import CloseReason, Session, SessionOrigin
from app.models.users import User
from app.sessions import messages
from app.sessions.disputes import DisputeService, serialize_dispute
from app.sessions.errors import SessionError
from app.sessions.jobs import JobService, serialize_job
from app.sessions.outbound import Outbound
from app.sessions.payment_chain import choose_payment_chain, payment_options
from app.sessions.routing import check_prompt_fit
from app.sessions.service import SessionService

router = APIRouter(tags=["sessions"])


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class StartSessionRequest(APIModel):
    initial_prompt: str | None = Field(default=None, alias="initialPrompt", max_length=8000)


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
    socket = socket_for(request, session)
    return StartSessionResponse(
        session_id=str(session.id),
        phase=session.phase.value,
        created_via=session.created_via.value,
        token=socket.token,
        ws_url=socket.ws_url,
    )


@router.get("/sessions")
async def list_sessions(
    user: User = Depends(get_caller_user), db: AsyncSession = Depends(get_session)
) -> list[dict[str, Any]]:
    """The caller's sessions, newest first."""
    rows = await db.scalars(
        select(Session).where(Session.user_id == user.id).order_by(Session.created_at.desc())
    )
    return [serialize_session(s) for s in rows]


@router.get("/sessions/{session_id}")
async def get_session_detail(
    session_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The caller's session with its jobs."""
    try:
        session = await SessionService(db).load_for_user(session_id, user.id)
    except SessionError as exc:
        raise_http(exc)
    return serialize_session(session, await _jobs(db, session_id))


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


@router.get("/jobs/{job_id}")
async def get_job(
    job_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """One of the caller's jobs."""
    try:
        job = await JobService(db).load_for_user(job_id, user.id)
    except SessionError as exc:
        raise_http(exc)
    return serialize_job(job)


@router.post("/jobs/{job_id}/accept")
async def accept_job(
    job_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Accept a delivered job now (D-23); the agent is paid."""
    out = Outbound(db)
    jobs = JobService(db, out)
    try:
        await jobs.load_for_user(job_id, user.id)
        job = await jobs.accept(job_id)
    except SessionError as exc:
        raise_http(exc)
    await _commit(db, out)
    return serialize_job(job)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(
    job_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Cancel a job not yet delivered (D-52). In progress, the agent is asked first."""
    out = Outbound(db)
    jobs = JobService(db, out)
    try:
        await jobs.load_for_user(job_id, user.id)
        job = await jobs.request_cancel(job_id)
    except SessionError as exc:
        raise_http(exc)
    await _commit(db, out)
    return serialize_job(job)


@router.post("/jobs/{job_id}/disputes", status_code=status.HTTP_201_CREATED)
async def open_dispute(
    job_id: uuid.UUID,
    payload: OpenDisputeRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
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
    return serialize_dispute(dispute)


@router.get("/disputes/{dispute_id}")
async def get_dispute(
    dispute_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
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
    return serialize_dispute(dispute)


@router.post("/disputes/{dispute_id}/withdraw")
async def withdraw_dispute(
    dispute_id: uuid.UUID,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Withdraw your dispute: the job counts as accepted and the agent is paid."""
    out = Outbound(db)
    try:
        dispute = await DisputeService(db, out).withdraw(dispute_id, user.id)
    except SessionError as exc:
        raise_http(exc)
    await _commit(db, out)
    return serialize_dispute(dispute)
