"""Beat tasks for session and job timers (Phase 5); logic in `app.sessions.timers`."""

from __future__ import annotations

from app.sessions import timers
from app.tasks.tracking import tracked_task


@tracked_task("jobs.auto_accept")
async def auto_accept_jobs() -> dict[str, int]:
    """Accept delivered jobs past their acceptance deadline."""
    return {"accepted": await timers.auto_accept()}


@tracked_task("jobs.delivery_deadline")
async def enforce_delivery_deadlines() -> dict[str, int]:
    """Cancel overdue jobs (unpaid jobs expire with their invoice)."""
    return await timers.delivery_deadline()


@tracked_task("jobs.cancel_timeouts")
async def finish_cancel_timeouts() -> dict[str, int]:
    """End cancel requests the agent didn't acknowledge in time."""
    return {"cancelled": await timers.cancel_timeouts()}


@tracked_task("jobs.remind_acceptance")
async def remind_acceptance() -> dict[str, int]:
    """Remind users before their delivered job is accepted automatically."""
    return {"reminded": await timers.remind_acceptance()}


@tracked_task("sessions.auto_close")
async def auto_close_sessions() -> dict[str, int]:
    """Close sessions idle for sessions.inactivity_hours with no open job."""
    return {"closed": await timers.auto_close()}


@tracked_task("disputes.remind_admins")
async def remind_dispute_admins() -> dict[str, int]:
    """Remind FINANCE and SUPERADMIN about waiting disputes."""
    return {"reminded": await timers.remind_dispute_admins()}
