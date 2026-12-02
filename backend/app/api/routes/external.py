"""The external API (D-31): `/external/v1`, for user agents outside the platform.

Auth is an API key: `Authorization: Bearer ab_<mode>_…`. Each endpoint needs one
scope (`agents:read`, `sessions:write`, `payments:write`, `wallets:read`) and the
key's IP allowlist, rate limits and spend limits apply.

The endpoints are the same typed actions as the platform's own user agent, never
raw protocol messages: search, start a session, connect an agent, choose the chain,
run an action, answer a form, pay (from the key owner's platform wallet), accept,
cancel, dispute, review, close. What happens after a call (the agent's reply, an
invoice, a delivery) arrives as session events: poll `GET /sessions/{id}/events`
or stream them from `WS /external/v1/ws/sessions/{id}`.

Errors are `{"detail": {"code": …, "message": …}}`.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator.agent import orchestrator
from app.api.deps import get_session
from app.api.routes.marketplace import (
    MarketplaceAgentDetail,
    MarketplaceAgentListResponse,
    get_marketplace_agent_detail,
    list_marketplace_agents,
    marketplace_filters,
)
from app.api.routes.sessions import OpenDisputeRequest, serialize_session
from app.api.routing import CommittingRoute
from app.core.database import AsyncSessionLocal
from app.dashboard.invoices import invoice_detail
from app.models.agents import AgentAction
from app.models.api_keys import ApiKeyScope
from app.models.invoices import Invoice
from app.models.jobs import Job
from app.models.reviews import ReviewAuthorKind
from app.models.sessions import CloseReason, Session, SessionOrigin
from app.models.user_wallets import UserPlatformWallet
from app.payments.pay import PaymentActor, PaymentAuthorizationService
from app.payments.platform_wallets import WalletError, serialize_wallet
from app.schemas.sessions import DisputeRead, InputAnswerRead, InvoiceDetailRead, JobRead
from app.services.api_key_service import (
    ApiKeyForbiddenError,
    ApiKeyInvalidError,
    ApiKeyRateLimitError,
    ApiKeyService,
    KeyAuth,
)
from app.sessions.disputes import DisputeService, serialize_dispute
from app.sessions.errors import InvalidInputError, NotFoundError, SessionError
from app.sessions.feed import session_feed
from app.sessions.feed_live import FeedFollower
from app.sessions.feed_models import FeedPage
from app.sessions.inputs import InputService
from app.sessions.jobs import JobService, serialize_job
from app.sessions.outbound import Outbound
from app.sessions.payment_chain import choose_payment_chain, payment_options
from app.sessions.reviews import serialize_review, submit_review
from app.sessions.service import SessionService

router = APIRouter(route_class=CommittingRoute, prefix="/external/v1", tags=["external"])

S = ApiKeyScope


# ── Auth ──────────────────────────────────────────────────────────────────────


def _raw_key(authorization: str | None, x_api_key: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return x_api_key.strip() if x_api_key else None


def _client_ip(headers: Any, client: Any) -> str | None:
    forwarded = headers.get("x-forwarded-for")
    if forwarded:
        return str(forwarded).split(",", 1)[0].strip()
    return client.host if client else None


def _key_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ApiKeyRateLimitError):
        return HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            {"code": "rate_limited", "message": str(exc)},
            headers={"Retry-After": str(exc.retry_after)},
        )
    if isinstance(exc, ApiKeyForbiddenError):
        return HTTPException(status.HTTP_403_FORBIDDEN, {"code": "forbidden", "message": str(exc)})
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        {"code": "unauthorized", "message": "A valid API key is required."},
        headers={"WWW-Authenticate": "Bearer"},
    )


def require(scope: ApiKeyScope) -> Any:
    """A dependency: the caller's key, which must have `scope`."""

    async def dependency(request: Request, db: AsyncSession = Depends(get_session)) -> KeyAuth:
        raw = _raw_key(request.headers.get("authorization"), request.headers.get("x-api-key"))
        if raw is None:
            raise _key_error(ApiKeyInvalidError("missing"))
        try:
            return await ApiKeyService(db).authenticate(
                raw,
                ip=_client_ip(request.headers, request.client),
                user_agent=request.headers.get("user-agent"),
                scope=scope,
            )
        except (ApiKeyInvalidError, ApiKeyForbiddenError, ApiKeyRateLimitError) as exc:
            raise _key_error(exc) from exc

    return dependency


def _fail(exc: SessionError) -> HTTPException:
    return HTTPException(exc.http_status, {"code": exc.code, "message": exc.message})


async def _own_session(db: AsyncSession, session_id: uuid.UUID, auth: KeyAuth) -> Session:
    try:
        return await SessionService(db).load_for_user(session_id, auth.user.id)
    except SessionError as exc:
        raise _fail(exc) from exc


async def _commit(db: AsyncSession, out: Outbound) -> None:
    await db.commit()
    await out.flush()


# ── Models ────────────────────────────────────────────────────────────────────


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class ExternalSessionRead(APIModel):
    """A session and its jobs."""

    id: str
    agent_id: str | None = Field(alias="agentId")
    phase: str
    payment_chain: str | None = Field(alias="paymentChain")
    created_at: Any = Field(alias="createdAt")
    closed_at: Any = Field(default=None, alias="closedAt")
    jobs: list[JobRead] = Field(default_factory=list)
    events_url: str = Field(alias="eventsUrl")


class CreateSessionRequest(APIModel):
    initial_prompt: str | None = Field(default=None, alias="initialPrompt", max_length=8000)
    # Connect at once (the same as POST /sessions/{id}/connect)
    agent_id: uuid.UUID | None = Field(default=None, alias="agentId")


class ConnectRequest(APIModel):
    agent_id: uuid.UUID = Field(alias="agentId")


class ChainRequest(APIModel):
    chain: str = Field(min_length=1, max_length=32)


class RunActionRequest(APIModel):
    action: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)


class InputAnswerRequest(APIModel):
    values: dict[str, Any] = Field(default_factory=dict)


class CancelRequest(APIModel):
    reason: str | None = Field(default=None, min_length=1, max_length=500)


class ReviewRequest(APIModel):
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=4000)


class PayRead(APIModel):
    status: str
    amount: str
    token: str
    transfer_id: str | None = Field(alias="transferId")
    reason: str | None = None


class ExternalWallet(APIModel):
    id: str
    chain: str
    address: str
    activation_status: str = Field(alias="activationStatus")
    balances: dict[str, str]
    spendable: str


def _session_read(request: Request, session: Session, jobs: list[Job]) -> ExternalSessionRead:
    data = serialize_session(session, jobs)
    return ExternalSessionRead.model_validate(
        {
            **data,
            "eventsUrl": _events_url(request, session.id),
        }
    )


def _events_url(request: Request, session_id: uuid.UUID) -> str:
    base = str(request.base_url).rstrip("/")
    scheme = "wss://" if base.startswith("https://") else "ws://"
    host = base.split("://", 1)[1]
    return f"{scheme}{host}/external/v1/ws/sessions/{session_id}"


async def _jobs(db: AsyncSession, session_id: uuid.UUID) -> list[Job]:
    return list(await db.scalars(select(Job).where(Job.session_id == session_id).order_by(Job.seq)))


async def _session_out(request: Request, db: AsyncSession, session_id: uuid.UUID) -> Any:
    session = await SessionService(db).load(session_id)
    await db.refresh(session)
    return _session_read(request, session, await _jobs(db, session_id))


async def _command(session_id: uuid.UUID, payload: dict[str, Any]) -> None:
    """Run a typed command through the orchestrator; a refusal becomes the HTTP error."""
    try:
        await orchestrator.run_user_command(session_id, payload)
    except SessionError as exc:
        raise _fail(exc) from exc


# ── Agents (agents:read) ──────────────────────────────────────────────────────


@router.get("/agents", response_model=MarketplaceAgentListResponse)
async def search_agents(
    q: str | None = Query(default=None, max_length=500),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
    filters: Any = Depends(marketplace_filters),
    _auth: KeyAuth = Depends(require(S.AGENTS_READ)),
    db: AsyncSession = Depends(get_session),
) -> MarketplaceAgentListResponse:
    """Search the marketplace (the same filters as the public marketplace)."""
    return await list_marketplace_agents(
        filters=filters, sort="relevance", page=page, page_size=page_size, q=q, db=db
    )


@router.get("/agents/{agent_id}", response_model=MarketplaceAgentDetail)
async def get_agent(
    agent_id: uuid.UUID,
    auth: KeyAuth = Depends(require(S.AGENTS_READ)),
    db: AsyncSession = Depends(get_session),
) -> MarketplaceAgentDetail:
    """An agent with its actions, prices, chains and recent reviews."""
    return await get_marketplace_agent_detail(agent_id, viewer=auth.user, db=db)


# ── Sessions (sessions:write) ─────────────────────────────────────────────────


@router.post("/sessions", response_model=ExternalSessionRead, status_code=201)
async def create_session(
    request: Request,
    payload: CreateSessionRequest | None = None,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> Any:
    """Start a session; with `agentId`, connect it too (409 if the agent can't be reached)."""
    session = await SessionService(db).create(
        auth.user,
        created_via=SessionOrigin.EXTERNAL_API,
        initial_prompt=payload.initial_prompt if payload else None,
    )
    await db.commit()
    if payload is not None and payload.agent_id is not None:
        await _command(
            session.id, {"type": "CONNECT_AGENT", "data": {"agent_id": str(payload.agent_id)}}
        )
    return await _session_out(request, db, session.id)


@router.get("/sessions/{session_id}", response_model=ExternalSessionRead)
async def get_session_detail(
    session_id: uuid.UUID,
    request: Request,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> Any:
    """The session's phase, agent, chain and jobs."""
    session = await _own_session(db, session_id, auth)
    return _session_read(request, session, await _jobs(db, session_id))


@router.post("/sessions/{session_id}/connect", response_model=ExternalSessionRead)
async def connect_agent(
    session_id: uuid.UUID,
    payload: ConnectRequest,
    request: Request,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> Any:
    """Connect the session's one agent (checks its health and capabilities first)."""
    await _own_session(db, session_id, auth)
    await _command(
        session_id, {"type": "CONNECT_AGENT", "data": {"agent_id": str(payload.agent_id)}}
    )
    return await _session_out(request, db, session_id)


@router.get("/sessions/{session_id}/payment-options")
async def get_payment_options(
    session_id: uuid.UUID,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The chains this session can pay on, overall and per action, and the one chosen."""
    return await payment_options(db, await _own_session(db, session_id, auth))


@router.put("/sessions/{session_id}/payment-chain")
async def set_payment_chain(
    session_id: uuid.UUID,
    payload: ChainRequest,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Choose the chain to pay on; only while no invoice of the session is open."""
    if auth.api_key.allowed_chains and payload.chain.upper() not in auth.api_key.allowed_chains:
        raise HTTPException(
            403, {"code": "CHAIN_NOT_ALLOWED", "message": "This API key can't pay on that chain."}
        )
    out = Outbound(db)
    session = await _own_session(db, session_id, auth)
    try:
        await choose_payment_chain(db, out, session, payload.chain)
    except SessionError as exc:
        raise _fail(exc) from exc
    await _commit(db, out)
    return await payment_options(db, await SessionService(db).load(session_id))


@router.post("/sessions/{session_id}/actions", response_model=JobRead, status_code=202)
async def run_action(
    session_id: uuid.UUID,
    payload: RunActionRequest,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> Any:
    """Run one of the connected agent's actions: starts a job, or sends a follow-up
    command to the open one. The arguments are checked against the action's schema."""
    session = await _own_session(db, session_id, auth)
    if session.agent_id is None:
        raise HTTPException(
            409, {"code": "INVALID_PHASE", "message": "Connect an agent to this session first."}
        )
    listed = await db.scalar(
        select(AgentAction).where(
            AgentAction.agent_id == session.agent_id,
            AgentAction.name == payload.action,
            AgentAction.is_active.is_(True),
        )
    )
    if listed is None:
        raise HTTPException(
            422,
            {"code": "UNKNOWN_ACTION", "message": f"The agent has no action {payload.action!r}."},
        )
    problems = _schema_errors(listed.input_schema or {}, payload.arguments)
    if problems:
        raise HTTPException(
            422,
            {
                "code": "INVALID_ARGUMENTS",
                "message": "The arguments don't match the action's schema: " + "; ".join(problems),
            },
        )
    await _command(
        session_id,
        {
            "type": "SERVICE_AGENT",
            "data": {"command": payload.action, "arguments": payload.arguments},
        },
    )
    job = await SessionService(db).latest_job(session_id)
    if job is None:
        raise _fail(NotFoundError("The job didn't start."))
    await db.refresh(job)
    return JobRead.model_validate(serialize_job(job))


def _schema_errors(schema: dict[str, Any], arguments: dict[str, Any]) -> list[str]:
    if not schema:
        return []
    try:
        errors = sorted(Draft202012Validator(schema).iter_errors(arguments), key=lambda e: e.path)
    except SchemaError:
        return []
    return [e.message for e in errors[:5]]


@router.post("/sessions/{session_id}/inputs/{request_id}", response_model=InputAnswerRead)
async def answer_input(
    session_id: uuid.UUID,
    request_id: str,
    payload: InputAnswerRequest,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> InputAnswerRead:
    """Answer the agent's form (an INPUT_REQUIRED event); 422 with `fields` when an
    answer doesn't fit."""
    out = Outbound(db)
    await _own_session(db, session_id, auth)
    try:
        answered = await InputService(db, out).answer_from_user(
            session_id, request_id, payload.values
        )
    except InvalidInputError as exc:
        raise HTTPException(
            422, {"code": exc.code, "message": exc.message, "fields": exc.fields}
        ) from exc
    except SessionError as exc:
        raise _fail(exc) from exc
    await _commit(db, out)
    return InputAnswerRead(
        request_id=answered.request_id,
        status=answered.status.value,
        answered_by=answered.answered_by.value if answered.answered_by else None,
    )


@router.get("/sessions/{session_id}/events", response_model=FeedPage)
async def get_events(
    session_id: uuid.UUID,
    after_seq: int = Query(default=0, ge=0, alias="afterSeq"),
    limit: int = Query(default=200, ge=1, le=500),
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> FeedPage:
    """What happened in the session after `afterSeq`: messages, jobs, invoices, forms,
    deliveries. Poll with the last `lastSeq`, or use the WebSocket."""
    session = await _own_session(db, session_id, auth)
    items, last = await session_feed(db, session, after_seq=after_seq, limit=limit)
    return FeedPage(items=items, last_seq=last)


@router.post("/sessions/{session_id}/close", response_model=ExternalSessionRead)
async def close_session(
    session_id: uuid.UUID,
    request: Request,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> Any:
    """Close the session (never moves money); 409 while a job is open."""
    out = Outbound(db)
    await _own_session(db, session_id, auth)
    try:
        await SessionService(db, out).close(session_id, CloseReason.USER)
    except SessionError as exc:
        raise _fail(exc) from exc
    await _commit(db, out)
    return await _session_out(request, db, session_id)


# ── Jobs (sessions:write) ─────────────────────────────────────────────────────


async def _own_job(
    db: AsyncSession, job_id: uuid.UUID, auth: KeyAuth, out: Outbound | None = None
) -> JobService:
    jobs = JobService(db, out) if out is not None else JobService(db)
    try:
        await jobs.load_for_user(job_id, auth.user.id)
    except SessionError as exc:
        raise _fail(exc) from exc
    return jobs


@router.get("/jobs/{job_id}", response_model=JobRead)
async def get_job(
    job_id: uuid.UUID,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> JobRead:
    """The job's status and, once delivered, its result."""
    jobs = await _own_job(db, job_id, auth)
    return JobRead.model_validate(serialize_job(await jobs.load(job_id)))


@router.post("/jobs/{job_id}/accept", response_model=JobRead)
async def accept_job(
    job_id: uuid.UUID,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> JobRead:
    """Accept the delivered job now; the agent is paid."""
    out = Outbound(db)
    jobs = await _own_job(db, job_id, auth, out)
    try:
        job = await jobs.accept(job_id)
    except SessionError as exc:
        raise _fail(exc) from exc
    await _commit(db, out)
    return JobRead.model_validate(serialize_job(job))


@router.post("/jobs/{job_id}/cancel", response_model=JobRead)
async def cancel_job(
    job_id: uuid.UUID,
    payload: CancelRequest | None = None,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> JobRead:
    """Cancel a job not yet delivered; in progress, the agent is asked first."""
    out = Outbound(db)
    jobs = await _own_job(db, job_id, auth, out)
    try:
        job = await jobs.request_cancel(job_id, payload.reason if payload else None)
    except SessionError as exc:
        raise _fail(exc) from exc
    await _commit(db, out)
    return JobRead.model_validate(serialize_job(job))


@router.post("/jobs/{job_id}/disputes", response_model=DisputeRead, status_code=201)
async def dispute_job(
    job_id: uuid.UUID,
    payload: OpenDisputeRequest,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> DisputeRead:
    """Dispute a delivered job inside its acceptance window."""
    out = Outbound(db)
    try:
        dispute = await DisputeService(db, out).open(
            job_id,
            auth.user.id,
            reason=payload.reason,
            description=payload.description,
            evidence=payload.evidence,
        )
    except SessionError as exc:
        raise _fail(exc) from exc
    await _commit(db, out)
    return DisputeRead.model_validate(serialize_dispute(dispute))


@router.post("/jobs/{job_id}/review")
async def review_job(
    job_id: uuid.UUID,
    payload: ReviewRequest,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Review the accepted job (or edit the review while it's editable)."""
    try:
        review = await submit_review(
            db,
            job_id,
            auth.user.id,
            rating=payload.rating,
            comment=payload.comment,
            author_kind=ReviewAuthorKind.USER,
        )
    except SessionError as exc:
        raise _fail(exc) from exc
    return serialize_review(review)


# ── Invoices (sessions:write to read, payments:write to pay) ──────────────────


async def _own_invoice(db: AsyncSession, invoice_id: uuid.UUID, auth: KeyAuth) -> Invoice:
    invoice = await db.get(Invoice, invoice_id, populate_existing=True)
    if invoice is None or invoice.user_id != auth.user.id:
        raise HTTPException(404, {"code": "not_found_error", "message": "Invoice not found."})
    return invoice


@router.get("/invoices/{invoice_id}", response_model=InvoiceDetailRead)
async def get_invoice(
    invoice_id: uuid.UUID,
    auth: KeyAuth = Depends(require(S.SESSIONS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The invoice's status, items, deposit target and deposits."""
    return await invoice_detail(db, await _own_invoice(db, invoice_id, auth))


@router.post("/invoices/{invoice_id}/pay", response_model=PayRead, status_code=202)
async def pay_invoice(
    invoice_id: uuid.UUID,
    auth: KeyAuth = Depends(require(S.PAYMENTS_WRITE)),
    db: AsyncSession = Depends(get_session),
) -> PayRead:
    """Pay what's left from the key owner's platform wallet on the invoice's chain.

    The user's limits and the key's (per job, per day, chains) apply. SUBMITTED means
    the transfer is on its way; the invoice turns PAID when the deposit lands."""
    try:
        result = await PaymentAuthorizationService(db).pay_invoice(
            auth.user, invoice_id, PaymentActor.EXTERNAL_API_KEY, api_key=auth.api_key
        )
    except WalletError as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from exc
    await db.commit()
    return PayRead(
        status=result.status.value,
        amount=result.amount,
        token=result.token,
        transferId=str(result.transfer_id) if result.transfer_id else None,
        reason=result.reason,
    )


# ── Wallets (wallets:read) ────────────────────────────────────────────────────


@router.get("/wallets", response_model=list[ExternalWallet])
async def list_wallets(
    auth: KeyAuth = Depends(require(S.WALLETS_READ)),
    db: AsyncSession = Depends(get_session),
) -> list[ExternalWallet]:
    """The key owner's platform wallets, their balances and spendable USDC."""
    wallets = await db.scalars(
        select(UserPlatformWallet)
        .where(UserPlatformWallet.user_id == auth.user.id)
        .order_by(UserPlatformWallet.created_at)
    )
    return [ExternalWallet.model_validate(await serialize_wallet(db, w)) for w in wallets]


# ── Events over WebSocket (sessions:write) ────────────────────────────────────


@router.websocket("/ws/sessions/{session_id}")
async def session_events(
    websocket: WebSocket,
    session_id: uuid.UUID,
    after_seq: int = Query(default=0, ge=0, alias="afterSeq"),
) -> None:
    """The session's events as they happen: `{"type": "FEED_EVENT", "data": event}`.

    Auth with the `Authorization: Bearer` header (or `x-api-key`). Events after
    `afterSeq` are sent first, so a client that reconnects with its last seq misses
    nothing. Read-only: send commands through the REST endpoints."""
    raw = _raw_key(websocket.headers.get("authorization"), websocket.headers.get("x-api-key"))
    async with AsyncSessionLocal() as db:
        try:
            if raw is None:
                raise ApiKeyInvalidError("missing")
            auth = await ApiKeyService(db).authenticate(
                raw,
                ip=_client_ip(websocket.headers, websocket.client),
                user_agent=websocket.headers.get("user-agent"),
                scope=S.SESSIONS_WRITE,
            )
            await SessionService(db).load_for_user(session_id, auth.user.id)
        except (ApiKeyInvalidError, ApiKeyForbiddenError, ApiKeyRateLimitError, SessionError):
            await websocket.close(code=4401)
            return
    await websocket.accept()
    send_lock = asyncio.Lock()

    async def send(frame: dict[str, Any]) -> None:
        async with send_lock:
            await websocket.send_json(frame)

    follower = FeedFollower(session_id, send, after_seq=after_seq)
    try:
        await follower.start()
        while True:
            message = await websocket.receive_text()
            if message.strip().lower() == "ping":
                await send({"type": "PONG"})
    except WebSocketDisconnect:
        pass
    finally:
        follower.stop()


__all__ = ["router"]
