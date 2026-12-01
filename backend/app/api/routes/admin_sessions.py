"""Admin views and actions on sessions, jobs, agents and disputes (D-60, D-53).

Every admin role reads. OPS and SUPERADMIN force-close sessions and suspend or
reactivate agents. Every role may add internal notes to a dispute; FINANCE and
SUPERADMIN move it to review (resolution, which moves money, is Phase 9). Every
write is audited.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.admin import audit
from app.admin.deps import AdminContext, require_admin
from app.api.deps import get_session
from app.api.routes.admin_payments import serialize_ledger_tx
from app.api.routes.agents import serialize_agent
from app.api.routes.sessions import serialize_session
from app.api.routing import CommittingRoute
from app.dashboard.jobs import job_detail
from app.models.admin import AdminRole
from app.models.agents import Agent, AgentStatus, AgentTier
from app.models.disputes import Dispute, DisputeStatus
from app.models.jobs import Job
from app.models.ledger import LedgerTransaction
from app.models.sessions import CloseReason, Session, SessionPhase
from app.models.transfers import Transfer
from app.notifications.sender import NotificationSender
from app.payments.invoices import money
from app.payments.release import disputed_escrow
from app.payments.transfer_engine import serialize_transfer
from app.services.agent_index_service import AgentIndexService
from app.sessions import messages
from app.sessions.disputes import DisputeService, serialize_dispute
from app.sessions.errors import SessionError
from app.sessions.jobs import JobService, serialize_job
from app.sessions.outbound import Outbound

router = APIRouter(route_class=CommittingRoute, prefix="/admin", tags=["admin"])

any_admin = require_admin()
ops_or_superadmin = require_admin(AdminRole.OPS, AdminRole.SUPERADMIN)
money_admin = require_admin(AdminRole.FINANCE, AdminRole.SUPERADMIN)


class NoteRequest(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class ReasonRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


def _http(exc: SessionError) -> HTTPException:
    return HTTPException(
        status_code=exc.http_status, detail={"code": exc.code, "message": exc.message}
    )


async def _jobs(db: AsyncSession, session_id: uuid.UUID) -> list[Job]:
    return list(await db.scalars(select(Job).where(Job.session_id == session_id).order_by(Job.seq)))


# ── Sessions ──────────────────────────────────────────────────────────────────


@router.get("/sessions")
async def list_sessions(
    phase: SessionPhase | None = None,
    user_id: uuid.UUID | None = Query(default=None, alias="userId"),
    agent_id: uuid.UUID | None = Query(default=None, alias="agentId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Sessions, newest first."""
    del admin
    stmt = select(Session).order_by(Session.created_at.desc())
    if phase is not None:
        stmt = stmt.where(Session.phase == phase)
    if user_id is not None:
        stmt = stmt.where(Session.user_id == user_id)
    if agent_id is not None:
        stmt = stmt.where(Session.agent_id == agent_id)
    rows = await db.scalars(stmt.offset(offset).limit(limit))
    return [serialize_session(s) for s in rows]


@router.get("/sessions/{session_id}")
async def get_session_detail(
    session_id: uuid.UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """A session with its jobs and full transcript (chat and protocol)."""
    del admin
    session = await db.get(Session, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    data = serialize_session(session, await _jobs(db, session_id))
    data["transcript"] = [messages.serialize(m) for m in await messages.transcript(db, session_id)]
    return data


@router.post("/sessions/{session_id}/close")
async def force_close_session(
    session_id: uuid.UUID,
    payload: ReasonRequest,
    admin: AdminContext = Depends(ops_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Close a session in any phase; its open job is ended (no money moves here)."""
    session = await db.get(Session, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    before = {"phase": session.phase.value}
    out = Outbound(db)
    try:
        closed = await JobService(db, out).force_close_session(session_id, CloseReason.ADMIN)
    except SessionError as exc:
        raise _http(exc) from exc
    if closed:
        agent = await db.get(Agent, session.agent_id) if session.agent_id else None
        NotificationSender(db).session_closed(
            session.user_id,
            session_id=session_id,
            agent_name=agent.name if agent else None,
            reason_text=f"An administrator closed it: {payload.reason}",
        )
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="session.force_close",
        target_type="session",
        target_id=session_id,
        before=before,
        after={"phase": SessionPhase.CLOSED.value, "reason": payload.reason},
        ip=admin.ip,
    )
    await db.commit()
    await out.flush()
    session = await db.get(Session, session_id, populate_existing=True)
    assert session is not None
    return serialize_session(session)


# ── Jobs ──────────────────────────────────────────────────────────────────────


@router.get("/jobs/{job_id}")
async def get_job_detail(
    job_id: uuid.UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """A job with its timeline, invoices (items, deposit target, deposits), transfers,
    ledger transactions, every dispute and the full transcript (chat and protocol)."""
    del admin
    job = await db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    disputes = await db.scalars(
        select(Dispute).where(Dispute.job_id == job_id).order_by(Dispute.opened_at)
    )
    transfers = await db.scalars(
        select(Transfer).where(Transfer.job_id == job_id).order_by(Transfer.created_at)
    )
    ledger = await db.scalars(
        select(LedgerTransaction)
        .where(LedgerTransaction.job_id == job_id)
        .options(selectinload(LedgerTransaction.entries))
        .order_by(LedgerTransaction.created_at)
    )
    return {
        **await job_detail(db, job),
        "buyerId": str(job.buyer_id),
        "agentId": str(job.agent_id),
        "transfers": [serialize_transfer(t) for t in transfers],
        "ledger": [serialize_ledger_tx(tx) for tx in ledger],
        "disputes": [serialize_dispute(d) for d in disputes],
        "messages": [
            messages.serialize(m)
            for m in await messages.transcript(db, job.session_id, job_id=job_id)
        ],
    }


# ── Agents ────────────────────────────────────────────────────────────────────


@router.get("/agents")
async def list_agents(
    status: AgentStatus | None = None,
    tier: AgentTier | None = None,
    q: str | None = Query(default=None, max_length=200, description="Name, slug or URL"),
    unhealthy: bool = Query(default=False, description="Only agents failing health checks"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Agents, newest first."""
    del admin
    stmt = select(Agent).options(selectinload(Agent.actions)).order_by(Agent.created_at.desc())
    if status is not None:
        stmt = stmt.where(Agent.status == status)
    if tier is not None:
        stmt = stmt.where(Agent.tier == tier)
    if unhealthy:
        stmt = stmt.where(Agent.consecutive_health_failures > 0)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(Agent.name.ilike(like), Agent.slug.ilike(like), Agent.base_url.ilike(like))
        )
    rows = await db.scalars(stmt.offset(offset).limit(limit))
    return [serialize_agent(a).model_dump(by_alias=True) for a in rows]


@router.get("/agents/{agent_id}")
async def get_agent(
    agent_id: uuid.UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """One agent with its actions."""
    del admin
    agent = await db.scalar(
        select(Agent).where(Agent.id == agent_id).options(selectinload(Agent.actions))
    )
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    return serialize_agent(agent).model_dump(by_alias=True)


async def _set_agent_status(
    db: AsyncSession,
    admin: AdminContext,
    agent_id: uuid.UUID,
    target: AgentStatus,
    allowed_from: set[AgentStatus],
    action: str,
    reason: str,
) -> dict[str, Any]:
    agent = await db.scalar(
        select(Agent).where(Agent.id == agent_id).options(selectinload(Agent.actions))
    )
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    if agent.status not in allowed_from:
        raise HTTPException(
            status_code=409, detail=f"Agent is {agent.status.value}; can't {action}."
        )
    before = {"status": agent.status.value}
    agent.status = target
    if target == AgentStatus.ACTIVE:
        agent.consecutive_health_failures = 0
    await AgentIndexService(db).sync_status(agent)
    audit.record(
        db,
        actor_id=admin.admin.id,
        action=f"agent.{action}",
        target_type="agent",
        target_id=agent.id,
        before=before,
        after={"status": target.value, "reason": reason},
        ip=admin.ip,
    )
    await db.flush()
    fresh = await db.scalar(
        select(Agent)
        .where(Agent.id == agent_id)
        .options(selectinload(Agent.actions))
        .execution_options(populate_existing=True)
    )
    assert fresh is not None
    return serialize_agent(fresh).model_dump(by_alias=True)


@router.post("/agents/{agent_id}/suspend")
async def suspend_agent(
    agent_id: uuid.UUID,
    payload: ReasonRequest,
    admin: AdminContext = Depends(ops_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Take a live or paused agent out of the marketplace."""
    return await _set_agent_status(
        db,
        admin,
        agent_id,
        AgentStatus.SUSPENDED,
        {AgentStatus.ACTIVE, AgentStatus.PAUSED},
        "suspend",
        payload.reason,
    )


@router.post("/agents/{agent_id}/reactivate")
async def reactivate_agent(
    agent_id: uuid.UUID,
    payload: ReasonRequest,
    admin: AdminContext = Depends(ops_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Put a suspended agent back in the marketplace."""
    return await _set_agent_status(
        db,
        admin,
        agent_id,
        AgentStatus.ACTIVE,
        {AgentStatus.SUSPENDED},
        "reactivate",
        payload.reason,
    )


# ── Disputes ──────────────────────────────────────────────────────────────────


@router.get("/disputes")
async def list_disputes(
    status: DisputeStatus | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Disputes, oldest open first."""
    del admin
    stmt = select(Dispute).order_by(Dispute.opened_at)
    if status is not None:
        stmt = stmt.where(Dispute.status == status)
    rows = await db.scalars(stmt.offset(offset).limit(limit))
    return [serialize_dispute(d) for d in rows]


@router.get("/disputes/{dispute_id}")
async def get_dispute(
    dispute_id: uuid.UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Everything on one page (D-53): the dispute, the job, the session transcript,
    the agent's response, notes, and both sides' dispute history."""
    del admin
    service = DisputeService(db)
    try:
        dispute = await service.load(dispute_id)
        job = await JobService(db).load(dispute.job_id)
    except SessionError as exc:
        raise _http(exc) from exc
    agent_history = await db.scalars(
        select(Dispute)
        .join(Job, Job.id == Dispute.job_id)
        .where(Job.agent_id == job.agent_id, Dispute.id != dispute.id)
        .order_by(Dispute.opened_at.desc())
    )
    user_history = await db.scalars(
        select(Dispute)
        .where(Dispute.opened_by_user_id == dispute.opened_by_user_id, Dispute.id != dispute.id)
        .order_by(Dispute.opened_at.desc())
    )
    try:
        invoice, escrowed = await disputed_escrow(db, Outbound(db), dispute)
        escrow: dict[str, Any] | None = (
            {
                "invoiceId": str(invoice.id),
                "chain": invoice.chain.value,
                "token": invoice.token,
                "amount": money(invoice, escrowed),
                "amountBase": str(escrowed),
            }
            if invoice is not None
            else None
        )
    except SessionError as exc:  # several paid invoices: resolved by hand
        escrow = {"error": exc.message}
    return {
        "dispute": serialize_dispute(dispute),
        "job": serialize_job(job),
        "escrow": escrow,
        "transcript": [
            messages.serialize(m) for m in await messages.transcript(db, job.session_id)
        ],
        "notes": [
            {
                "id": str(n.id),
                "adminId": str(n.admin_id),
                "body": n.body,
                "createdAt": n.created_at,
            }
            for n in await service.notes(dispute_id)
        ],
        "agentHistory": [serialize_dispute(d) for d in agent_history],
        "userHistory": [serialize_dispute(d) for d in user_history],
    }


@router.post("/disputes/{dispute_id}/notes", status_code=201)
async def add_dispute_note(
    dispute_id: uuid.UUID,
    payload: NoteRequest,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """An internal note (every admin role)."""
    try:
        note = await DisputeService(db).add_note(dispute_id, admin.admin.id, payload.body)
    except SessionError as exc:
        raise _http(exc) from exc
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="dispute.note",
        target_type="dispute",
        target_id=dispute_id,
        after={"note_id": str(note.id)},
        ip=admin.ip,
    )
    return {"id": str(note.id), "body": note.body, "createdAt": note.created_at}


@router.post("/disputes/{dispute_id}/review")
async def start_dispute_review(
    dispute_id: uuid.UUID,
    admin: AdminContext = Depends(money_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """OPEN → UNDER_REVIEW (FINANCE or SUPERADMIN)."""
    try:
        dispute = await DisputeService(db).start_review(dispute_id)
    except SessionError as exc:
        raise _http(exc) from exc
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="dispute.review",
        target_type="dispute",
        target_id=dispute_id,
        before={"status": DisputeStatus.OPEN.value},
        after={"status": dispute.status.value},
        ip=admin.ip,
    )
    return serialize_dispute(dispute)
