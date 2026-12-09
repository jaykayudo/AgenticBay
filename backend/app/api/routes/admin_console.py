"""The rest of the admin area (Phase 17, entry 13 §3): the dashboard, user and agent
detail with their sub-resources, sign-in support, and task runs.

Roles (D-60): every admin reads; OPS and SUPERADMIN unlock a user's sign-in or reset
it. Every write is audited. Money actions stay where they are (FINANCE).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.admin import audit
from app.admin.deps import AdminContext, require_admin
from app.admin.queries import (
    dashboard,
    paged,
    search,
    serialize_entry,
    serialize_task_run,
    task_runs_query,
    user_ledger,
)
from app.api.deps import get_session
from app.api.routes.admin import serialize_user
from app.api.routes.notifications import serialize_notification
from app.api.routes.sessions import serialize_session
from app.api.routing import CommittingRoute
from app.auth.providers.password import lock_state, unlock
from app.auth.session_manager import SessionManager
from app.core.config import settings
from app.core.redis import get_redis
from app.dashboard.common import Page
from app.dashboard.invoices import InvoiceFilters, list_invoices
from app.dashboard.jobs import JobFilters, list_jobs
from app.models.admin import AdminRole
from app.models.agents import Agent
from app.models.api_keys import ApiKey
from app.models.auth import UserAuthProvider
from app.models.auth_session import AuthSession
from app.models.invoices import Invoice
from app.models.jobs import Job
from app.models.ledger import LedgerEntry
from app.models.notifications import Notification
from app.models.outbox import OutboxEvent
from app.models.reviews import Review
from app.models.sessions import Session
from app.models.task_runs import TaskRun
from app.models.user_wallets import UserPlatformWallet
from app.models.users import User
from app.notifications.sender import NotificationSender
from app.payments.invoices import serialize_invoice
from app.services.health_client import AgentHealthClient
from app.sessions.jobs import serialize_job
from app.sessions.reviews import serialize_review
from app.tasks.schedule import build_beat_schedule

router = APIRouter(route_class=CommittingRoute, prefix="/admin", tags=["admin"])

any_admin = require_admin()
ops_or_superadmin = require_admin(AdminRole.OPS, AdminRole.SUPERADMIN)


class ReasonRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


async def _user(db: AsyncSession, user_id: uuid.UUID) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")
    return user


async def _agent(db: AsyncSession, agent_id: uuid.UUID) -> Agent:
    agent = await db.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    return agent


def _page(limit: int, offset: int) -> Page:
    """The dashboard lists page by number; admin lists by offset (kept to a page boundary)."""
    return Page(offset // limit + 1, limit)


# ── Dashboard ─────────────────────────────────────────────────────────────────


@router.get("/dashboard")
async def get_dashboard(
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Volume per chain, fees and gas (cached 20 minutes), and what needs an operator now:
    active jobs, open disputes, stuck invoices, held refunds, failed transfers, pending
    reviews and approvals, indexer lag and task failures (live)."""
    return await dashboard(db, admin_id=admin.admin.id)


# ── Global search ─────────────────────────────────────────────────────────────


@router.get("/search")
async def global_search(
    q: str = Query(min_length=1, max_length=200),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Jump to a record: an exact id of any kind or a tx hash, or a user's email or name, or
    an agent's name or slug. `[{kind, id, label, sublabel}]`, at most 20."""
    del admin
    return await search(db, q)


# ── Users ─────────────────────────────────────────────────────────────────────


@router.get("/users/{user_id}")
async def get_user(
    user_id: uuid.UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """A user: profile, limits, sign-in state and what they have."""
    del admin
    user = await _user(db, user_id)

    async def count(model: Any, *where: Any) -> int:
        return int(await db.scalar(select(func.count()).select_from(model).where(*where)) or 0)

    providers = await db.scalars(
        select(UserAuthProvider.provider).where(UserAuthProvider.user_id == user_id)
    )
    return {
        **serialize_user(user).model_dump(by_alias=True),
        "firstName": user.first_name,
        "lastName": user.last_name,
        "limits": {
            "perJob": user.per_job_limit,
            "daily": user.daily_limit,
            "confirmAbove": user.confirm_above,
            "autoPay": user.auto_pay_enabled,
            "autoPayMaxPerJob": user.auto_pay_max_per_job,
            "autoPayMaxPerDay": user.auto_pay_max_per_day,
        },
        "signIn": {
            "providers": sorted(p.value for p in providers),
            "activeSessions": await count(
                AuthSession, AuthSession.user_id == user_id, AuthSession.is_active.is_(True)
            ),
            **await lock_state(await get_redis(), user.email),
        },
        "counts": {
            "sessions": await count(Session, Session.user_id == user_id),
            "jobs": await count(Job, Job.buyer_id == user_id),
            "invoices": await count(Invoice, Invoice.user_id == user_id),
            "wallets": await count(UserPlatformWallet, UserPlatformWallet.user_id == user_id),
            "apiKeys": await count(ApiKey, ApiKey.user_id == user_id, ApiKey.is_active.is_(True)),
            "agents": await count(Agent, Agent.owner_id == user_id),
        },
    }


@router.get("/users/{user_id}/invoices")
async def get_user_invoices(
    user_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The user's invoices, newest first (as the user sees them)."""
    del admin
    await _user(db, user_id)
    return await list_invoices(db, user_id, InvoiceFilters(), _page(limit, offset))


@router.get("/users/{user_id}/jobs")
async def get_user_jobs(
    user_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The user's jobs, newest first."""
    del admin
    await _user(db, user_id)
    return await list_jobs(db, user_id, JobFilters(), _page(limit, offset))


@router.get("/users/{user_id}/sessions")
async def get_user_sessions(
    user_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The user's agent sessions, newest first."""
    del admin
    await _user(db, user_id)
    rows, meta = await paged(
        db,
        select(Session).where(Session.user_id == user_id).order_by(Session.created_at.desc()),
        limit=limit,
        offset=offset,
    )
    return {"items": [serialize_session(s) for s in rows], "meta": meta}


@router.get("/users/{user_id}/transactions")
async def get_user_transactions(
    user_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Ledger entries on the user's platform wallets, newest first."""
    del admin
    await _user(db, user_id)
    rows, meta = await paged(
        db,
        user_ledger(user_id).options(selectinload(LedgerEntry.transaction)),
        limit=limit,
        offset=offset,
    )
    return {"items": [serialize_entry(e, e.transaction) for e in rows], "meta": meta}


@router.get("/users/{user_id}/api-keys")
async def get_user_api_keys(
    user_id: uuid.UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """The user's API keys (never the key or its hash)."""
    del admin
    await _user(db, user_id)
    keys = await db.scalars(
        select(ApiKey).where(ApiKey.user_id == user_id).order_by(ApiKey.created_at.desc())
    )
    return [
        {
            "id": str(k.id),
            "name": k.name,
            "keyPrefix": k.key_prefix,
            "networkMode": k.network_mode,
            "scopes": k.scopes,
            "spendLimitPerJob": k.spend_limit_per_job,
            "spendLimitPerDay": k.spend_limit_per_day,
            "allowedChains": k.allowed_chains,
            "ipAllowlist": k.ip_allowlist,
            "isActive": k.is_active,
            "expiresAt": k.expires_at,
            "lastUsedAt": k.last_used_at,
            "usageCount": k.usage_count,
            "revokedAt": k.revoked_at,
            "revokedReason": k.revoked_reason,
            "createdAt": k.created_at,
        }
        for k in keys
    ]


@router.get("/users/{user_id}/notifications")
async def get_user_notifications(
    user_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """What the user was told, newest first."""
    del admin
    await _user(db, user_id)
    rows, meta = await paged(
        db,
        select(Notification)
        .where(Notification.user_id == user_id)
        .order_by(Notification.created_at.desc()),
        limit=limit,
        offset=offset,
    )
    return {
        "items": [serialize_notification(n).model_dump(by_alias=True) for n in rows],
        "meta": meta,
    }


class MessageRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1, max_length=4000)


@router.post("/users/{user_id}/message", status_code=202)
async def message_user(
    user_id: uuid.UUID,
    payload: MessageRequest,
    admin: AdminContext = Depends(ops_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Send the user an in-app message (and email, by their preferences), audited."""
    user = await _user(db, user_id)
    NotificationSender(db).admin_message(user.id, title=payload.title, body=payload.body, data={})
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="user.message",
        target_type="user",
        target_id=user.id,
        after={"title": payload.title},
        ip=admin.ip,
    )
    await db.commit()
    return {"queued": True}


@router.post("/users/{user_id}/unlock")
async def unlock_user(
    user_id: uuid.UUID,
    payload: ReasonRequest,
    admin: AdminContext = Depends(ops_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Clear a password lockout after too many failed sign-ins."""
    user = await _user(db, user_id)
    redis = await get_redis()
    before = await lock_state(redis, user.email)
    await unlock(redis, user.email)
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="user.unlock",
        target_type="user",
        target_id=user.id,
        before=before,
        after={"locked": False, "reason": payload.reason},
        ip=admin.ip,
    )
    await db.commit()
    return await lock_state(redis, user.email)


@router.post("/users/{user_id}/reset-sign-in")
async def reset_sign_in(
    user_id: uuid.UUID,
    payload: ReasonRequest,
    admin: AdminContext = Depends(ops_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Sign the user out everywhere and clear any lockout (e.g. a lost device)."""
    user = await _user(db, user_id)
    revoked = await SessionManager(db).revoke_all_user_sessions(user.id, reason="admin_reset")
    await unlock(await get_redis(), user.email)
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="user.reset_sign_in",
        target_type="user",
        target_id=user.id,
        before={"activeSessions": revoked},
        after={"activeSessions": 0, "reason": payload.reason},
        ip=admin.ip,
    )
    await db.commit()
    return {"revokedSessions": revoked}


# ── Agents ────────────────────────────────────────────────────────────────────


@router.get("/agents/{agent_id}/jobs")
async def get_agent_jobs(
    agent_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The agent's jobs, newest first."""
    del admin
    await _agent(db, agent_id)
    rows, meta = await paged(
        db,
        select(Job).where(Job.agent_id == agent_id).order_by(Job.created_at.desc()),
        limit=limit,
        offset=offset,
    )
    return {
        "items": [{**serialize_job(j), "buyerId": str(j.buyer_id)} for j in rows],
        "meta": meta,
    }


@router.get("/agents/{agent_id}/invoices")
async def get_agent_invoices(
    agent_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The agent's invoices, newest first."""
    del admin
    await _agent(db, agent_id)
    rows, meta = await paged(
        db,
        select(Invoice).where(Invoice.agent_id == agent_id).order_by(Invoice.created_at.desc()),
        limit=limit,
        offset=offset,
    )
    return {"items": [serialize_invoice(i) for i in rows], "meta": meta}


@router.get("/agents/{agent_id}/reviews")
async def get_agent_reviews(
    agent_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Every review of the agent (hidden ones too), newest first."""
    del admin
    await _agent(db, agent_id)
    rows, meta = await paged(
        db,
        select(Review).where(Review.agent_id == agent_id).order_by(Review.created_at.desc()),
        limit=limit,
        offset=offset,
    )
    return {"items": [serialize_review(r) for r in rows], "meta": meta}


@router.get("/agents/{agent_id}/health")
async def get_agent_health(
    agent_id: uuid.UUID,
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The last health check, the failure streak and the cached result."""
    del admin
    agent = await _agent(db, agent_id)
    try:
        cached = await AgentHealthClient().get_cached(str(agent.id))
    except Exception:  # noqa: BLE001 - Redis down: the stored columns still say enough
        cached = None
    return {
        "agentId": str(agent.id),
        "status": agent.status.value,
        "baseUrl": agent.base_url,
        "lastCheckAt": agent.last_health_check_at,
        "lastStatus": agent.last_health_status,
        "consecutiveFailures": agent.consecutive_health_failures,
        "cached": cached,
    }


# ── Task runs ─────────────────────────────────────────────────────────────────


@router.get("/task-runs")
async def list_task_runs(
    task: str | None = Query(default=None, max_length=100),
    name: str | None = Query(default=None, max_length=100, description="Exact task name"),
    status: Literal["RUNNING", "SUCCESS", "FAILED"] | None = Query(default=None),
    trigger: Literal["BEAT", "MANUAL", "EVENT"] | None = Query(default=None),
    start: datetime | None = Query(default=None, alias="from"),
    end: datetime | None = Query(default=None, alias="to"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Background task runs, newest first. SUPERADMIN also gets the Flower link (when
    FLOWER_URL is set)."""
    rows, meta = await paged(
        db,
        task_runs_query(task=task, name=name, status=status, trigger=trigger, start=start, end=end),
        limit=limit,
        offset=offset,
    )
    # Every task name to filter by: the beat schedule, and any that has run
    ran = await db.scalars(select(TaskRun.task_name).distinct())
    meta["tasks"] = sorted(set(build_beat_schedule(settings)) | set(ran))
    if admin.admin.role == AdminRole.SUPERADMIN and settings.FLOWER_URL:
        meta["flowerUrl"] = settings.FLOWER_URL
    return {"items": [serialize_task_run(r) for r in rows], "meta": meta}


# ── Outbox ────────────────────────────────────────────────────────────────────


def _serialize_event(event: OutboxEvent) -> dict[str, Any]:
    return {
        "id": str(event.id),
        "eventType": event.event_type,
        "aggregateType": event.aggregate_type,
        "aggregateId": str(event.aggregate_id),
        "payload": event.payload,
        "attempts": event.attempts,
        "createdAt": event.created_at,
        "availableAt": event.available_at,
        "processedAt": event.processed_at,
        "failedAt": event.failed_at,
        "lastError": event.last_error,
    }


@router.get("/outbox")
async def list_outbox(
    state: Literal["failed", "pending"] = Query(default="failed"),
    event_type: str | None = Query(default=None, alias="eventType", max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminContext = Depends(any_admin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Outbox events that were given up (newest first), or still waiting (oldest first)."""
    del admin
    if state == "failed":
        stmt = (
            select(OutboxEvent)
            .where(OutboxEvent.failed_at.is_not(None))
            .order_by(OutboxEvent.failed_at.desc())
        )
    else:
        stmt = (
            select(OutboxEvent)
            .where(OutboxEvent.processed_at.is_(None), OutboxEvent.failed_at.is_(None))
            .order_by(OutboxEvent.available_at)
        )
    if event_type:
        stmt = stmt.where(OutboxEvent.event_type == event_type)
    rows, meta = await paged(db, stmt, limit=limit, offset=offset)
    return {"items": [_serialize_event(e) for e in rows], "meta": meta}


@router.post("/outbox/{event_id}/retry")
async def retry_outbox_event(
    event_id: uuid.UUID,
    admin: AdminContext = Depends(ops_or_superadmin),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Put a failed event back in the queue, due now, with its attempts reset."""
    event = await db.get(OutboxEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found.")
    if event.failed_at is None:
        raise HTTPException(status_code=409, detail="Only a failed event can be retried.")
    before = {"failedAt": event.failed_at.isoformat(), "attempts": event.attempts}
    event.failed_at = None
    event.attempts = 0
    event.available_at = datetime.now(UTC)
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="outbox.retry",
        target_type="outbox_event",
        target_id=event.id,
        before=before,
        after={"eventType": event.event_type},
        ip=admin.ip,
    )
    await db.commit()
    return _serialize_event(event)
