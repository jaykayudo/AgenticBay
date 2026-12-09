"""The orchestrator: the protocol between a session's user agent and service agent.

State lives in Postgres (`sessions`, `jobs`, `session_messages`), not in Redis
(D-25, GAP-ORC-01). Every command is checked against the session phase
(INVALID_PHASE otherwise, GAP-ORC-06), every inbound and outbound message is
logged (C-9), and replies are delivered through the relay, which replays them
to a peer that was offline (GAP-ORC-12). Any web instance can handle any message.

`CLOSE` never moves money (GAP-ORC-03); payouts follow acceptance (Phase 9).

Payment (protocol v2, Phase 7): the agent's PAYMENT becomes an invoice on the
session's payment chain, checked against the action's declared price and
accepted chains; the user agent gets PAYMENT_REQUIRED. Nobody reports payment:
the matcher sees the deposit and sends PAYMENT_CONFIRMED to both agents.
"""

from __future__ import annotations

import json
import logging
import uuid
from decimal import Decimal
from typing import Any

import httpx
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.orchestrator.llm import OrchestratorLLM
from app.agents.orchestrator.schema import (
    AcceptRequest,
    CancelRequest,
    ConnectAgentRequest,
    DisputeRequest,
    ProvideInputRequest,
    SearchAgentRequest,
    ServiceAgentInvokeRequest,
    ServiceAgentRequest,
    ServiceCancelAck,
    ServiceConnectRequest,
    ServiceDisputeResponse,
    ServiceFailed,
    ServiceGenericResponse,
    ServiceInputRequired,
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
from app.models.agents import Agent, AgentAction, AgentStatus, AgentTier
from app.models.disputes import DisputeReason
from app.models.invoices import InvoiceItemKind, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.sessions import CloseReason, MessageDirection, MessageKind, Session
from app.payments.core.enums import Chain
from app.payments.invoices import (
    CreatedInvoice,
    InvoiceError,
    InvoiceService,
    ItemRequest,
    money,
    parse_item_amount,
    principal_base,
    token_for,
)
from app.payments.payout import active_addresses, buyable_chains, payable_chains
from app.payments.tiers import funding_summary
from app.services.capabilities import (
    CapabilitiesError,
    check_accepted_payment,
    parse_capabilities,
    price_range,
    sync_actions,
)
from app.services.health_client import AgentHealthClient
from app.sessions import messages
from app.sessions.disputes import DisputeService
from app.sessions.errors import (
    AgentUnavailableError,
    CommandValidationError,
    InvalidPhaseError,
    NotFoundError,
    SessionError,
)
from app.sessions.inputs import InputService
from app.sessions.jobs import JobService, serialize_job
from app.sessions.outbound import Outbound, unit_of_work
from app.sessions.payment_chain import ChainNotAcceptedError, action_chains, payment_options
from app.sessions.service import SessionService, agent_for_connect
from app.sessions.states import JOB_COMMAND_STATUSES, command_allowed

logger = logging.getLogger(__name__)


class _NoSessionError(NotFoundError):
    """A message for a session that doesn't exist: dropped, nobody to tell."""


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
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.session_factory = session_factory
        self._vector_search = vector_search
        self._llm = llm
        self.health_client = health_client or AgentHealthClient()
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

    def _uow(self) -> Any:
        return unit_of_work(self.session_factory)

    # ══════════════════════════════════════════════════════════════════════════
    # USER AGENT → ORCHESTRATOR
    # ══════════════════════════════════════════════════════════════════════════

    async def handle_user_message(self, session_id: uuid.UUID, raw: str | dict[str, Any]) -> None:
        """One message from the session's user agent. Never raises: a refusal goes back
        to the user agent as ERROR."""
        msg_type = "INVALID"
        try:
            msg_type = await self._handle_user(session_id, raw)
        except _NoSessionError:
            return
        except SessionError as exc:
            await self._error(session_id, exc.code, exc.message)
        except Exception:
            logger.exception("Orchestrator failed on %s for session %s", msg_type, session_id)
            await self._error(session_id, "internal_error", "Something went wrong; try again.")

    async def run_user_command(self, session_id: uuid.UUID, payload: dict[str, Any]) -> None:
        """The same command for a typed API call (`/external/v1`): logged and checked the
        same way, but a refusal raises its SessionError for the caller instead."""
        await self._handle_user(session_id, payload)

    async def _handle_user(self, session_id: uuid.UUID, raw: str | dict[str, Any]) -> str:
        payload = _as_dict(raw)
        msg_type = str(payload.get("type") or "").upper() if payload else "INVALID"
        refusal: SessionError | None = None
        async with self._uow() as (db, out):
            session = await db.get(Session, session_id)
            if session is None:
                raise _NoSessionError("Session not found.")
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
                refusal = CommandValidationError(_short(exc))
            else:
                if not command_allowed(session.phase, message.type):
                    refusal = InvalidPhaseError(
                        f"{message.type} is not allowed while the session is {session.phase.value}."
                    )
        if refusal is not None:  # raised after the inbound message is logged (C-9)
            raise refusal
        await self._dispatch_user(session_id, message)
        return msg_type

    async def _dispatch_user(self, session_id: uuid.UUID, message: UserAgentMessage) -> None:
        if isinstance(message, SearchAgentRequest):
            await self._search(session_id, message)
        elif isinstance(message, ConnectAgentRequest):
            await self._connect(session_id, message)
        elif isinstance(message, ServiceAgentRequest):
            await self._service_request(session_id, message)
        elif isinstance(message, AcceptRequest):
            async with self._uow() as (db, out):
                job = await self._job_for_command(db, session_id, message.data.job_id, "ACCEPT")
                await JobService(db, out).accept(job.id)
        elif isinstance(message, CancelRequest):
            async with self._uow() as (db, out):
                job = await self._job_for_command(db, session_id, message.data.job_id, "CANCEL")
                await JobService(db, out).request_cancel(job.id, message.data.reason)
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
        elif isinstance(message, ProvideInputRequest):
            async with self._uow() as (db, out):
                await InputService(db, out).provide_from_agent(
                    session_id,
                    message.data.request_id,
                    message.data.values,
                    final=message.data.final,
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
        facts = await self._listing_facts([i for i in (_maybe_uuid(a["id"]) for a in ranked) if i])
        agents = [
            {
                "id": str(a["id"]),
                "name": str(a["name"]),
                "description": str(a["description"]),
                "rating": float(a["rating"]),
                "pricing": a.get("pricing") or {},
                "payable_chains": list(a.get("payable_chains") or []),
                **facts.get(str(a["id"]), {"price_range": None}),
            }
            for a in ranked
        ]
        async with self._uow() as (_db, out):
            await out.to_user(
                session_id,
                "SEARCH_AGENT",
                {"agents": agents, "next_suggested_command": "CONNECT_AGENT"},
            )

    async def _listing_facts(self, agent_ids: list[uuid.UUID]) -> dict[str, dict[str, Any]]:
        """Per agent: its price range, tier, whether it is funded, its principal cap."""
        if not agent_ids:
            return {}
        async with self.session_factory() as db:
            rows = list(
                await db.scalars(select(AgentAction).where(AgentAction.agent_id.in_(agent_ids)))
            )
            tier_rows = await db.execute(
                select(Agent.id, Agent.tier).where(Agent.id.in_(agent_ids))
            )
            tiers: dict[uuid.UUID, AgentTier] = {row[0]: row[1] for row in tier_rows.all()}
            by_agent: dict[uuid.UUID, list[AgentAction]] = {}
            for row in rows:
                by_agent.setdefault(row.agent_id, []).append(row)
            facts: dict[str, dict[str, Any]] = {}
            for agent_id, tier in tiers.items():
                actions = by_agent.get(agent_id, [])
                facts[str(agent_id)] = {
                    "price_range": price_range(actions),
                    **await funding_summary(db, tier, actions),
                }
        return facts

    # ── CONNECT_AGENT (one agent per session, D-25) ─────────────────────────────

    async def connect_for_user(self, session_id: uuid.UUID, agent_id: uuid.UUID) -> bool:
        """Start a session already connected to the agent the user picked (FE-28, D-93).

        Success puts CONNECT first in the session's log (the user agent gets it when the
        chat opens); failure leaves an ERROR saying why. Never raises.
        """
        message = ConnectAgentRequest(type="CONNECT_AGENT", data={"agent_id": str(agent_id)})  # type: ignore[arg-type]
        try:
            await self._connect(session_id, message)
        except SessionError as exc:
            await self._error(session_id, exc.code, exc.message)
            return False
        except Exception:
            logger.exception("Connecting session %s to agent %s failed", session_id, agent_id)
            await self._error(session_id, "agent_unavailable", "The agent couldn't be reached.")
            return False
        return True

    async def _connect(self, session_id: uuid.UUID, message: ConnectAgentRequest) -> None:
        agent_id = _uuid(message.data.agent_id)
        async with self.session_factory() as db:
            agent = await agent_for_connect(db, agent_id)
            if agent is None:
                raise NotFoundError(f"Agent {message.data.agent_id} not found.")
            if agent.status != AgentStatus.ACTIVE:
                raise AgentUnavailableError("This agent isn't available in the marketplace.")
            base_url, key = agent.base_url, agent.orchestrator_api_key

        async with self.session_factory() as db:
            chains = [c.value for c in await buyable_chains(db, agent_id)]
        if not chains:
            raise AgentUnavailableError(
                "This agent can't be paid on any enabled chain yet (no ready payout address, "
                "or no network fee set on its chains)."
            )

        health = await self.health_client.check(base_url)
        await self.health_client.set_cached(str(agent_id), health, 0 if health.healthy else 1)
        if not health.healthy or not health.ready:
            raise AgentUnavailableError(
                "The selected agent is currently unavailable "
                f"({health.reason or health.status}). Choose a different agent."
            )
        document = await self._fetch_capabilities(base_url, key)
        if document is None:
            raise AgentUnavailableError("The agent didn't return its capabilities.")
        try:
            capabilities = parse_capabilities(document)
        except CapabilitiesError as exc:
            raise AgentUnavailableError(f"The agent's capabilities are invalid: {exc}") from exc

        async with self._uow() as (db, out):
            stored = await db.get(Agent, agent_id)
            assert stored is not None
            try:
                payout_chains = {p.chain for p in await active_addresses(db, agent_id)}
                check_accepted_payment(capabilities, payout_chains)
            except CapabilitiesError as exc:
                raise AgentUnavailableError(f"The agent's capabilities are invalid: {exc}") from exc
            await sync_actions(db, stored, capabilities)
            if not await SessionService(db, out).bind_agent(session_id, agent_id):
                raise InvalidPhaseError(
                    "This session already has an agent; start a new session for another one."
                )

        if not await self._send_connect(base_url, key, session_id, agent_id):
            async with self._uow() as (db, out):
                await SessionService(db, out).unbind_agent(session_id)
            raise AgentUnavailableError("The agent didn't accept the connection.")

        await self._announce_connect(session_id, agent_id, capabilities.message, chains)

    async def connect_without_handshake(self, session_id: uuid.UUID, agent_id: uuid.UUID) -> None:
        """LOCAL and DEMO only (the dev session routes): bind the agent and send CONNECT
        from its listed actions, skipping the health check, capabilities and /connect.
        The test or demo then plays the agent through `handle_service_message`."""
        async with self.session_factory() as db:
            agent = await agent_for_connect(db, agent_id)
            if agent is None or agent.status != AgentStatus.ACTIVE:
                raise AgentUnavailableError("This agent isn't available in the marketplace.")
            chains = [c.value for c in await buyable_chains(db, agent_id)]
            description = agent.description
        async with self._uow() as (db, out):
            if not await SessionService(db, out).bind_agent(session_id, agent_id):
                raise InvalidPhaseError("This session already has an agent.")
        await self._announce_connect(session_id, agent_id, description, chains)

    async def _announce_connect(
        self, session_id: uuid.UUID, agent_id: uuid.UUID, capabilities: str, chains: list[str]
    ) -> None:
        """CONNECT to the user agent: the agent's actions, chains and payment options."""
        async with self._uow() as (db, out):
            session = await SessionService(db, out).load(session_id)
            options = await payment_options(db, session)
            listed = list(
                await db.scalars(
                    select(AgentAction).where(
                        AgentAction.agent_id == agent_id, AgentAction.is_active.is_(True)
                    )
                )
            )
            tier = await db.scalar(select(Agent.tier).where(Agent.id == agent_id))
            funding = await funding_summary(db, tier or AgentTier.LEVEL_1, listed)
            actions = [
                {
                    "name": a.name,
                    "description": a.description,
                    "input_schema": a.input_schema,
                    "pricing": a.pricing,
                    "accepted_payment": a.accepted_payment,
                    "max_duration_minutes": a.max_duration_minutes,
                    "funding": _effective_funding(a, funding["principal_cap"]),
                }
                for a in listed
            ]
            await out.to_user(
                session_id,
                "CONNECT",
                {
                    "agent_id": str(agent_id),
                    "capabilities": capabilities,
                    "actions": actions,
                    "payable_chains": chains,
                    "payment_options": options,
                    "next_suggested_command": "SERVICE_AGENT",
                },
            )

    async def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=_HTTP_TIMEOUT)
        return self._http

    async def _fetch_capabilities(self, base_url: str, key: str) -> dict[str, Any] | None:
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
        return body if isinstance(body, dict) else None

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
                report = parsed.data.spend_report
                await jobs.deliver(
                    job.id,
                    {"message": parsed.data.message, "details": parsed.data.details},
                    report.model_dump(exclude_none=True) if report else None,
                )
            elif isinstance(parsed, ServiceFailed):
                job = await self._require_service_job(db, session_id, parsed.data.job_id)
                if await jobs.fail(job.id, parsed.data.reason) is None:
                    raise InvalidPhaseError(f"FAILED is not allowed while the job is {job.status}.")
            elif isinstance(parsed, ServiceCancelAck):
                job = await self._require_service_job(db, session_id, parsed.data.job_id)
                await jobs.cancel_acknowledged(job.id)
            elif isinstance(parsed, ServiceInputRequired):
                job = await self._require_service_job(db, session_id, parsed.data.job_id)
                await InputService(db, out).open(
                    session_id,
                    job,
                    request_id=parsed.data.request_id,
                    message=parsed.data.message,
                    fields=parsed.data.fields,
                )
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
        """PAYMENT v2 → an invoice on the session's payment chain, then PAYMENT_REQUIRED.

        Checked first: the job hasn't started, or it is running and this is a
        principal top-up (PRINCIPAL only, D-49); the chain is one the agent can be
        paid on and the action accepts (CHAIN_NOT_ACCEPTED); a FIXED action asks for
        exactly its declared price (PRICE_MISMATCH); principal stays within the caps
        (PRINCIPAL_CAP_EXCEEDED, see `InvoiceService.create`). A new PAYMENT while the
        job's invoice is still unpaid replaces it (the old one is CANCELLED, C-6).
        """
        try:
            async with self._uow() as (db, out):
                await self._issue_invoice(db, out, session_id, request)
        except ChainChoiceRequiredError as exc:
            async with self._uow() as (_db, out):
                await out.to_user(
                    session_id,
                    "PAYMENT_CHAIN_REQUIRED",
                    {"chains": exc.chains, "message": "Choose the chain to pay this agent on."},
                )
            raise

    async def _issue_invoice(
        self, db: AsyncSession, out: Outbound, session_id: uuid.UUID, request: ServicePaymentRequest
    ) -> None:
        sessions = SessionService(db, out)
        session = await sessions.load(session_id)
        job = await sessions.open_job(session_id)
        top_up = all(i.kind == "PRINCIPAL" for i in request.data.items)
        allowed = {JobStatus.CREATED, JobStatus.AWAITING_PAYMENT}
        if top_up:
            allowed.add(JobStatus.IN_PROGRESS)
        if job is None or job.status not in allowed:
            raise InvalidPhaseError(
                "A payment can only be requested before the job starts; while it runs, only "
                "a principal top-up (a PAYMENT with only a PRINCIPAL item) is allowed."
            )
        action_name = request.data.action or job.action
        action = await db.scalar(
            select(AgentAction).where(
                AgentAction.agent_id == job.agent_id,
                AgentAction.name == action_name,
                AgentAction.is_active.is_(True),
            )
        )
        payable = set(await payable_chains(db, job.agent_id))
        chain = await _session_chain(db, out, session, action_chains(action, payable))
        items = [
            ItemRequest(InvoiceItemKind(i.kind), i.amount, i.token) for i in request.data.items
        ]
        if job.status != JobStatus.IN_PROGRESS:
            _check_price(action, action_name, chain, items)

        invoices = InvoiceService(db)
        replaced = await invoices.open_for_job(job.id)
        for old in replaced:
            if old.status != InvoiceStatus.PENDING or old.detected_at is not None:
                raise InvalidPhaseError(
                    "A payment for this job is already arriving; it can't be replaced now."
                )
        created = await invoices.create(
            job,
            chain=chain,
            items=items,
            action=action_name,
            description=request.data.description or None,
            breakdown=request.data.breakdown,
            replacing=[old.id for old in replaced],
        )
        for old in replaced:
            await invoices.cancel(old, replaced_by=created.invoice.id)
        if (
            job.status == JobStatus.CREATED
            and await JobService(db, out).awaiting_payment(job.id) is None
        ):
            raise InvalidPhaseError("The job is no longer new.")
        await out.to_user(
            session_id, "PAYMENT_REQUIRED", payment_required(created, job.id), job_id=job.id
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


class ChainChoiceRequiredError(ChainNotAcceptedError):
    """The session has no payment chain and the user must pick one of several."""

    def __init__(self, chains: list[str]) -> None:
        super().__init__(
            "The user hasn't chosen a payment chain yet (options: "
            + ", ".join(chains)
            + "). They were asked to; send PAYMENT again once they have."
        )
        self.chains = chains


class PriceMismatchError(InvoiceError):
    """The PAYMENT amount isn't the action's declared FIXED price (D-20)."""

    def __init__(self, message: str) -> None:
        super().__init__("PRICE_MISMATCH", message)


async def _session_chain(
    db: AsyncSession, out: Outbound, session: Session, allowed: set[Chain]
) -> Chain:
    """The session's payment chain; picked automatically when only one is possible."""
    if session.payment_chain:
        chain = Chain(session.payment_chain)
        if chain not in allowed:
            raise ChainNotAcceptedError(
                f"The session pays on {chain.value}, which this action doesn't accept "
                f"(it accepts {', '.join(sorted(c.value for c in allowed)) or 'no payable chain'})."
            )
        return chain
    if not allowed:
        raise ChainNotAcceptedError("This action accepts no chain the agent can be paid on.")
    if len(allowed) > 1:
        raise ChainChoiceRequiredError(sorted(c.value for c in allowed))
    (chain,) = allowed
    session.payment_chain = chain.value
    await db.flush()
    out.session_changed(session.id)
    return chain


def _effective_funding(action: AgentAction, tier_cap: str | None) -> dict[str, Any] | None:
    """The action's funding block with the principal the agent may really take now
    (its max_principal, lowered to the tier cap); None if it can't take any."""
    if not action.funding or tier_cap is None:
        return None
    ceiling = min(Decimal(action.funding["max_principal"]), Decimal(tier_cap))
    return {**action.funding, "max_principal": format(ceiling.normalize(), "f")}


def _check_price(
    action: AgentAction | None, action_name: str | None, chain: Chain, items: list[ItemRequest]
) -> None:
    """FIXED: the service fee must equal the declared price. QUOTED: any amount (D-48)."""
    if action is None:
        raise PriceMismatchError(f"{action_name!r} isn't a listed action, so it can't be priced.")
    pricing = action.pricing
    if pricing is None:
        raise PriceMismatchError(f"{action.name!r} is declared free in your capabilities.")
    if pricing.get("model") != "FIXED":
        return
    token = token_for(chain, pricing.get("token", "USDC"))
    try:
        declared = parse_item_amount(str(pricing["amount"]), token)
    except InvoiceError as exc:
        raise PriceMismatchError(
            f"{action.name!r}'s declared price can't be paid on {chain.value}: {exc.message}"
        ) from exc
    asked = sum(
        parse_item_amount(i.amount, token) for i in items if i.kind == InvoiceItemKind.SERVICE_FEE
    )
    if asked != declared:
        raise PriceMismatchError(
            f"{action.name!r} is priced at {pricing['amount']} {token.symbol.value}; the "
            "PAYMENT asked for a different amount."
        )


def payment_required(created: CreatedInvoice, job_id: uuid.UUID) -> dict[str, Any]:
    """The PAYMENT_REQUIRED payload: decimal strings, the deposit target, a wallet URI."""
    invoice, target = created.invoice, created.target
    return {
        "invoice_id": str(invoice.id),
        "job_id": str(job_id),
        "chain": invoice.chain.value,
        "token": invoice.token,
        "total": money(invoice, invoice.total_base),
        "items": [
            {"kind": item.kind.value, "amount": money(invoice, item.amount_base)}
            for item in invoice.items
        ],
        "network_fee": money(invoice, invoice.network_fee_base),
        "principal": money(invoice, principal_base(invoice)),
        "deposit_target": {"address": target.address, "to_ref": target.to_ref or None},
        "payment_uri": created.request.uri,
        "expires_at": invoice.expires_at.isoformat(),
        "description": invoice.description,
        "breakdown": invoice.breakdown,
    }


def _as_dict(raw: str | dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _maybe_uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise NotFoundError(f"{value!r} is not a valid id.") from None


def _short(exc: Exception) -> str:
    return str(exc).splitlines()[0][:300] if str(exc) else exc.__class__.__name__


orchestrator = OrchestratorAgent()

__all__ = ["Outbound", "OrchestratorAgent", "orchestrator"]
