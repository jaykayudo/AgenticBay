"""The orchestrator: the protocol between a session's user agent and service agent.

State lives in Postgres (`sessions`, `jobs`, `session_messages`), not in Redis
(D-25, GAP-ORC-01). Every command is checked against the session phase
(INVALID_PHASE otherwise, GAP-ORC-06), every inbound and outbound message is
logged (C-9), and replies are delivered through the relay, which replays them
to a peer that was offline (GAP-ORC-12). Any web instance can handle any message.

`CLOSE` never moves money (GAP-ORC-03); payouts follow acceptance (Phase 9).
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import httpx
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.orchestrator.llm import OrchestratorLLM
from app.agents.orchestrator.schema import (
    AcceptRequest,
    CancelRequest,
    ConnectAgentRequest,
    DisputeRequest,
    PaymentSuccessfulRequest,
    SearchAgentRequest,
    ServiceAgentInvokeRequest,
    ServiceAgentRequest,
    ServiceCancelAck,
    ServiceConnectRequest,
    ServiceDisputeResponse,
    ServiceFailed,
    ServiceGenericResponse,
    ServiceJobDone,
    ServicePaymentRequest,
    ServiceProgressUpdate,
    UserAgentMessage,
    parse_service_agent_response,
    parse_user_agent_message,
)
from app.agents.orchestrator.vector_search import VectorSearch
from app.agents.signing import signed_headers
from app.auth.ws_tokens import create_service_ws_token
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.agents import Agent, AgentStatus
from app.models.disputes import DisputeReason
from app.models.invoices import Invoice
from app.models.jobs import Job, JobStatus
from app.models.sessions import CloseReason, MessageDirection, MessageKind, Session
from app.payments.payout import payable_chains
from app.services.health_client import AgentHealthClient
from app.services.invoice_service import InvoiceError, InvoiceService
from app.sessions import messages
from app.sessions.disputes import DisputeService
from app.sessions.errors import (
    AgentUnavailableError,
    InvalidPhaseError,
    NotFoundError,
    SessionError,
)
from app.sessions.jobs import JobService, serialize_job
from app.sessions.outbound import Outbound, unit_of_work
from app.sessions.service import SessionService, agent_for_connect
from app.sessions.states import JOB_COMMAND_STATUSES, command_allowed

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT = httpx.Timeout(30.0)


def api_base_url() -> str:
    """The public HTTP base of this API, derived from ORCHESTRATOR_WS_URL."""
    base = settings.ORCHESTRATOR_WS_URL.rstrip("/")
    if base.startswith("wss://"):
        return "https://" + base.removeprefix("wss://")
    if base.startswith("ws://"):
        return "http://" + base.removeprefix("ws://")
    return base


def service_ws_url(session_id: uuid.UUID, token: str) -> str:
    """The URL a service agent opens to join a session."""
    return f"{settings.ORCHESTRATOR_WS_URL.rstrip('/')}/ws/service/{session_id}?token={token}"


def reconnect_url(session_id: uuid.UUID) -> str:
    """Where a dropped service agent gets a fresh token (signed POST)."""
    return f"{api_base_url()}/api/agent-sessions/{session_id}/token"


class OrchestratorAgent:
    """Handles every session's protocol messages; one instance per process."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
        vector_search: VectorSearch | None = None,
        llm: OrchestratorLLM | None = None,
        health_client: AgentHealthClient | None = None,
        invoice_service: InvoiceService | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.session_factory = session_factory
        self._vector_search = vector_search
        self._llm = llm
        self.health_client = health_client or AgentHealthClient()
        self._invoice_service = invoice_service
        self._http = http_client

    # Built on first use, so importing the orchestrator needs no credentials.
    @property
    def vector_search(self) -> VectorSearch:
        """Search over the agent index."""
        if self._vector_search is None:
            self._vector_search = VectorSearch()
        return self._vector_search

    @property
    def llm(self) -> OrchestratorLLM:
        """The orchestrator's LLM calls."""
        if self._llm is None:
            self._llm = OrchestratorLLM()
        return self._llm

    @property
    def invoice_service(self) -> InvoiceService:
        """Invoices (rebuilt in Phase 7)."""
        if self._invoice_service is None:
            self._invoice_service = InvoiceService()
        return self._invoice_service

    def _uow(self) -> Any:
        return unit_of_work(self.session_factory)

    # ══════════════════════════════════════════════════════════════════════════
    # USER AGENT → ORCHESTRATOR
    # ══════════════════════════════════════════════════════════════════════════

    async def handle_user_message(self, session_id: uuid.UUID, raw: str | dict[str, Any]) -> None:
        """One message from the session's user agent. Never raises."""
        payload = _as_dict(raw)
        msg_type = str(payload.get("type") or "").upper() if payload else "INVALID"
        try:
            async with self._uow() as (db, out):
                session = await db.get(Session, session_id)
                if session is None:
                    return
                await messages.append(
                    db,
                    session_id,
                    direction=MessageDirection.UA_TO_ORC,
                    kind=MessageKind.PROTOCOL,
                    type=msg_type or "UNKNOWN",
                    payload=payload or {"raw": str(raw)[:2000]},
                    delivered=True,
                )
                await SessionService(db, out).touch(session_id)
                try:
                    message = parse_user_agent_message(json.dumps(payload) if payload else "")
                except (ValueError, ValidationError) as exc:
                    await out.error(session_id, "validation_error", _short(exc))
                    return
                if not command_allowed(session.phase, message.type):
                    await out.error(
                        session_id,
                        InvalidPhaseError.code,
                        f"{message.type} is not allowed while the session is "
                        f"{session.phase.value}.",
                    )
                    return
            await self._dispatch_user(session_id, message)
        except SessionError as exc:
            await self._error(session_id, exc.code, exc.message)
        except Exception:
            logger.exception("Orchestrator failed on %s for session %s", msg_type, session_id)
            await self._error(session_id, "internal_error", "Something went wrong; try again.")

    async def _dispatch_user(self, session_id: uuid.UUID, message: UserAgentMessage) -> None:
        if isinstance(message, SearchAgentRequest):
            await self._search(session_id, message)
        elif isinstance(message, ConnectAgentRequest):
            await self._connect(session_id, message)
        elif isinstance(message, ServiceAgentRequest):
            await self._service_request(session_id, message)
        elif isinstance(message, PaymentSuccessfulRequest):
            await self._payment_successful(session_id, message)
        elif isinstance(message, AcceptRequest):
            async with self._uow() as (db, out):
                job = await self._job_for_command(db, session_id, message.data.job_id, "ACCEPT")
                await JobService(db, out).accept(job.id)
        elif isinstance(message, CancelRequest):
            async with self._uow() as (db, out):
                job = await self._job_for_command(db, session_id, message.data.job_id, "CANCEL")
                await JobService(db, out).request_cancel(job.id)
        elif isinstance(message, DisputeRequest):
            async with self._uow() as (db, out):
                job = await self._job_for_command(db, session_id, message.data.job_id, "DISPUTE")
                await DisputeService(db, out).open(
                    job.id,
                    job.buyer_id,
                    reason=DisputeReason(message.data.reason),
                    description=message.data.description,
                    evidence=message.data.evidence,
                )
        else:  # CloseRequest
            async with self._uow() as (db, out):
                await SessionService(db, out).close(session_id, CloseReason.USER)

    async def _job_for_command(
        self, db: AsyncSession, session_id: uuid.UUID, job_id: str, command: str
    ) -> Job:
        job = await db.get(Job, _uuid(job_id), populate_existing=True)
        if job is None or job.session_id != session_id:
            raise NotFoundError("Job not found in this session.")
        if job.status not in JOB_COMMAND_STATUSES[command]:
            raise InvalidPhaseError(
                f"{command} is not allowed while the job is {job.status.value}."
            )
        return job

    # ── SEARCH_AGENT ─────────────────────────────────────────────────────────────

    async def _search(self, session_id: uuid.UUID, message: SearchAgentRequest) -> None:
        try:
            query = await self.llm.enrich_search_query(message.data.message)
            found = await self.vector_search.search(query=query, top_k=10)
            ranked = await self.llm.rerank_agents(original_query=message.data.message, agents=found)
        except Exception:
            logger.exception("Search failed for session %s", session_id)
            await self._error(session_id, "search_error", "Failed to search for agents.")
            return
        agents = [
            {
                "id": str(a["id"]),
                "name": str(a["name"]),
                "description": str(a["description"]),
                "rating": float(a["rating"]),
                "pricing": a.get("pricing") or {},
                "payable_chains": list(a.get("payable_chains") or []),
            }
            for a in ranked
        ]
        async with self._uow() as (_db, out):
            await out.to_user(
                session_id,
                "SEARCH_AGENT",
                {"agents": agents, "next_suggested_command": "CONNECT_AGENT"},
            )

    # ── CONNECT_AGENT (one agent per session, D-25) ─────────────────────────────

    async def _connect(self, session_id: uuid.UUID, message: ConnectAgentRequest) -> None:
        agent_id = _uuid(message.data.agent_id)
        async with self.session_factory() as db:
            agent = await agent_for_connect(db, agent_id)
            if agent is None:
                raise NotFoundError(f"Agent {message.data.agent_id} not found.")
            if agent.status != AgentStatus.ACTIVE:
                raise AgentUnavailableError("This agent isn't available in the marketplace.")
            base_url, key = agent.base_url, agent.orchestrator_api_key
            actions = [
                {
                    "name": a.name,
                    "description": a.description,
                    "input_schema": a.input_schema,
                    "max_duration_minutes": a.max_duration_minutes,
                }
                for a in agent.actions
                if a.is_active
            ]

        async with self.session_factory() as db:
            chains = [c.value for c in await payable_chains(db, agent_id)]
        if not chains:
            raise AgentUnavailableError(
                "This agent can't be paid on any enabled chain yet (no ready payout address)."
            )

        health = await self.health_client.check(base_url)
        await self.health_client.set_cached(str(agent_id), health, 0 if health.healthy else 1)
        if not health.healthy or not health.ready:
            raise AgentUnavailableError(
                "The selected agent is currently unavailable "
                f"({health.reason or health.status}). Choose a different agent."
            )
        capabilities = await self._fetch_capabilities(base_url, key)
        if capabilities is None:
            raise AgentUnavailableError("The agent didn't return its capabilities.")

        async with self._uow() as (db, out):
            if not await SessionService(db, out).bind_agent(session_id, agent_id):
                raise InvalidPhaseError(
                    "This session already has an agent; start a new session for another one."
                )
            stored = await db.get(Agent, agent_id)
            if stored is not None:
                stored.capabilities_cache = {"message": capabilities}

        if not await self._send_connect(base_url, key, session_id, agent_id):
            async with self._uow() as (db, out):
                await SessionService(db, out).unbind_agent(session_id)
            raise AgentUnavailableError("The agent didn't accept the connection.")

        async with self._uow() as (_db, out):
            await out.to_user(
                session_id,
                "CONNECT",
                {
                    "agent_id": str(agent_id),
                    "capabilities": capabilities,
                    "actions": actions,
                    "payable_chains": chains,
                    "next_suggested_command": "SERVICE_AGENT",
                },
            )

    async def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=_HTTP_TIMEOUT)
        return self._http

    async def _fetch_capabilities(self, base_url: str, key: str) -> str | None:
        try:
            response = await (await self._client()).get(
                f"{base_url.rstrip('/')}/capabilities", headers={"X-Orchestrator-Key": key}
            )
            if response.status_code != 200:
                return None
            body = response.json()
        except (httpx.HTTPError, ValueError):
            logger.warning("Capabilities fetch failed for %s", base_url)
            return None
        message = body.get("message") if isinstance(body, dict) else None
        return str(message) if message is not None else None

    async def _send_connect(
        self, base_url: str, key: str, session_id: uuid.UUID, agent_id: uuid.UUID
    ) -> bool:
        """POST /connect, signed with the agent's key, carrying a single-use token."""
        token = await create_service_ws_token(agent_id=agent_id, session_id=session_id)
        body = (
            ServiceConnectRequest(
                session_id=str(session_id),
                token=token,
                orchestrator_ws_url=settings.ORCHESTRATOR_WS_URL,
                ws_url=service_ws_url(session_id, token),
                reconnect_url=reconnect_url(session_id),
                agent_id=str(agent_id),
            )
            .model_dump_json()
            .encode()
        )
        headers = {
            "Content-Type": "application/json",
            "X-Orchestrator-Key": key,
            **signed_headers(key, body),
        }
        try:
            response = await (await self._client()).post(
                f"{base_url.rstrip('/')}/connect", content=body, headers=headers
            )
        except httpx.HTTPError as exc:
            logger.warning("POST /connect failed for session %s: %s", session_id, exc)
            return False
        if response.status_code != 200:
            logger.warning(
                "POST /connect returned %s for session %s", response.status_code, session_id
            )
            return False
        return True

    # ── SERVICE_AGENT: start a job, or a follow-up command on the open job ──────

    async def _service_request(self, session_id: uuid.UUID, message: ServiceAgentRequest) -> None:
        async with self._uow() as (db, out):
            sessions = SessionService(db, out)
            session = await sessions.load(session_id)
            job = await sessions.open_job(session_id)
            if job is None:
                job = await sessions.start_job(
                    session_id,
                    action=message.data.command,
                    arguments=message.data.arguments,
                    raw_user_request=None,
                )
                await out.to_user(session_id, "JOB_UPDATE", serialize_job(job), job_id=job.id)
            elif job.status not in JOB_COMMAND_STATUSES["SERVICE_AGENT"]:
                raise InvalidPhaseError(
                    f"The open job is {job.status.value}; finish it before sending commands."
                )
            assert session.agent_id is not None
            await out.to_service(
                session_id,
                ServiceAgentInvokeRequest(
                    command=message.data.command,
                    arguments=message.data.arguments,
                    job_id=str(job.id),
                ).model_dump(),
                job_id=job.id,
            )

    # ── PAYMENT_SUCCESSFUL (unchanged flow until Phase 7) ───────────────────────

    async def _payment_successful(
        self, session_id: uuid.UUID, message: PaymentSuccessfulRequest
    ) -> None:
        invoice_id = _uuid(message.data.invoice_id)
        async with self.session_factory() as db:
            job = await SessionService(db).open_job(session_id)
            invoice = await db.get(Invoice, invoice_id)
            if job is None or job.status != JobStatus.AWAITING_PAYMENT:
                raise InvalidPhaseError("No job is waiting for payment.")
            if invoice is None or invoice.job_id != job.id:
                raise NotFoundError("That invoice doesn't belong to this session's job.")
            job_id = job.id
            agent = await db.get(Agent, job.agent_id)
            capabilities = str((agent.capabilities_cache or {}).get("message", "")) if agent else ""

        if not await self.invoice_service.confirm_payment(str(invoice_id)):
            raise SessionError(
                "Payment not yet received in the escrow wallet. Wait a moment and try again."
            )
        command = await self.llm.find_payment_success_command(capabilities=capabilities)
        async with self._uow() as (db, out):
            job = await JobService(db, out).paid(job_id)
            if job is None:
                raise InvalidPhaseError("The job is no longer waiting for payment.")
            await out.to_user(
                session_id,
                "PAYMENT_SUCCESSFUL",
                {"invoice_id": str(invoice_id), "job_id": str(job_id)},
                job_id=job_id,
            )
            await out.to_service(
                session_id,
                ServiceAgentInvokeRequest(
                    command=str(command["command"]),
                    arguments={"invoice_id": str(invoice_id)},
                    job_id=str(job_id),
                ).model_dump(),
                job_id=job_id,
            )

    # ══════════════════════════════════════════════════════════════════════════
    # SERVICE AGENT → ORCHESTRATOR
    # ══════════════════════════════════════════════════════════════════════════

    async def handle_service_message(self, session_id: uuid.UUID, raw: str) -> None:
        """One message from the session's service agent. Never raises."""
        payload = _as_dict(raw)
        if payload is None:
            await self._service_error(session_id, "validation_error", "Message is not JSON.")
            return
        try:
            async with self._uow() as (db, _out):
                if await db.get(Session, session_id) is None:
                    return
                await messages.append(
                    db,
                    session_id,
                    direction=MessageDirection.SA_TO_ORC,
                    kind=MessageKind.PROTOCOL,
                    type=str(payload.get("type") or "DATA").upper(),
                    payload=payload,
                    delivered=True,
                )
            try:
                parsed = parse_service_agent_response(payload)
            except ValidationError as exc:
                await self._service_error(session_id, "validation_error", _short(exc))
                return
            await self._dispatch_service(session_id, parsed)
        except SessionError as exc:
            await self._service_error(session_id, exc.code, exc.message)
        except Exception:
            logger.exception("Orchestrator failed on a service message for session %s", session_id)
            await self._service_error(session_id, "internal_error", "Message could not be handled.")

    async def _dispatch_service(self, session_id: uuid.UUID, parsed: Any) -> None:
        if isinstance(parsed, ServicePaymentRequest):
            await self._payment_request(session_id, parsed)
            return
        async with self._uow() as (db, out):
            jobs = JobService(db, out)
            if isinstance(parsed, ServiceProgressUpdate):
                job = await self._service_job(db, session_id, None)
                if job is not None and job.status == JobStatus.CREATED:
                    await jobs.working(job.id)
                await out.to_user(
                    session_id,
                    "SERVICE_AGENT",
                    {"progress": parsed.data.progress, "message": parsed.data.message},
                    job_id=job.id if job else None,
                )
            elif isinstance(parsed, ServiceJobDone):
                job = await self._require_service_job(db, session_id, parsed.data.job_id)
                await jobs.deliver(
                    job.id, {"message": parsed.data.message, "details": parsed.data.details}
                )
            elif isinstance(parsed, ServiceFailed):
                job = await self._require_service_job(db, session_id, parsed.data.job_id)
                if await jobs.fail(job.id, parsed.data.reason) is None:
                    raise InvalidPhaseError(f"FAILED is not allowed while the job is {job.status}.")
            elif isinstance(parsed, ServiceCancelAck):
                job = await self._require_service_job(db, session_id, parsed.data.job_id)
                await jobs.cancel_acknowledged(job.id)
            elif isinstance(parsed, ServiceDisputeResponse):
                session = await db.get(Session, session_id)
                assert session is not None and session.agent_id is not None
                await DisputeService(db, out).agent_respond(
                    _uuid(parsed.data.dispute_id), agent_id=session.agent_id, text=parsed.data.text
                )
            else:
                assert isinstance(parsed, ServiceGenericResponse)
                job = await self._service_job(db, session_id, None)
                await out.to_user(
                    session_id,
                    "SERVICE_AGENT",
                    {"data": parsed.data},
                    job_id=job.id if job else None,
                )

    async def _service_job(
        self, db: AsyncSession, session_id: uuid.UUID, job_id: str | None
    ) -> Job | None:
        if job_id:
            job = await db.get(Job, _uuid(job_id), populate_existing=True)
            if job is None or job.session_id != session_id:
                raise NotFoundError("Job not found in this session.")
            return job
        return await SessionService(db).open_job(session_id)

    async def _require_service_job(
        self, db: AsyncSession, session_id: uuid.UUID, job_id: str | None
    ) -> Job:
        job = await self._service_job(db, session_id, job_id)
        if job is None:
            raise InvalidPhaseError("There is no open job in this session.")
        return job

    async def _payment_request(self, session_id: uuid.UUID, request: ServicePaymentRequest) -> None:
        """An invoice on one of the agent's payable chains, paid to its registered address.

        The agent's own `address` in the message is ignored: payouts go only to
        payout addresses the owner registered (D-36).
        """
        async with self.session_factory() as db:
            job = await SessionService(db).open_job(session_id)
            if job is None or job.status != JobStatus.CREATED:
                raise InvalidPhaseError("A payment can only be requested for a new job.")
            job_id, buyer_id, agent_id = job.id, job.buyer_id, job.agent_id
        try:
            created = await self.invoice_service.create_invoice(
                session_id=str(session_id),
                job_id=str(job_id),
                payer_user_id=str(buyer_id),
                service_agent_id=str(agent_id),
                amount=request.data.amount,
                description=request.data.description,
            )
        except InvoiceError as exc:
            raise SessionError(str(exc)) from exc
        invoice, target, payment = created.invoice, created.target, created.request
        async with self._uow() as (db, out):
            if await JobService(db, out).awaiting_payment(job_id) is None:
                raise InvalidPhaseError("The job is no longer new.")
            await out.to_user(
                session_id,
                "PAYMENT",
                {
                    "job_id": str(job_id),
                    "amount": payment.amount,
                    "token": payment.token,
                    "description": request.data.description,
                    "payment_info": {
                        "invoice_id": str(invoice.id),
                        "chain": target.chain.value,
                        "address": target.address,
                        "to_ref": target.to_ref,
                        "payment_uri": payment.uri,
                        # kept for clients that read the old fields
                        "invoice_wallet": target.address,
                        "blockchain": target.chain.value,
                    },
                },
                job_id=job_id,
            )

    # ── Errors ───────────────────────────────────────────────────────────────────

    async def _error(self, session_id: uuid.UUID, error_type: str, message: str) -> None:
        try:
            async with self._uow() as (db, out):
                if await db.get(Session, session_id) is not None:
                    await out.error(session_id, error_type, message)
        except Exception:
            logger.exception("Could not send an error to session %s", session_id)

    async def _service_error(self, session_id: uuid.UUID, error_type: str, message: str) -> None:
        try:
            async with self._uow() as (db, out):
                if await db.get(Session, session_id) is not None:
                    await out.to_service(
                        session_id,
                        {"type": "ERROR", "data": {"error_type": error_type, "message": message}},
                    )
        except Exception:
            logger.exception("Could not send an error to the agent of session %s", session_id)


def _as_dict(raw: str | dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise NotFoundError(f"{value!r} is not a valid id.") from None


def _short(exc: Exception) -> str:
    return str(exc).splitlines()[0][:300] if str(exc) else exc.__class__.__name__


orchestrator = OrchestratorAgent()

__all__ = ["Outbound", "OrchestratorAgent", "orchestrator"]
