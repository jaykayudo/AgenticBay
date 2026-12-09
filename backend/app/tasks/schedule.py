"""The beat schedule (D-27), defined in code with intervals from settings.

Run exactly one beat per deployment. Tasks are idempotent and lock against
overlap anyway (`@tracked_task`), so a second beat would only add SKIPPED runs.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from celery.schedules import crontab

from app.core.config import Settings
from app.core.modes import NetworkMode
from app.tasks.tracking import TaskTrigger

_BEAT = {"_trigger": TaskTrigger.BEAT.value}


def _every(task: str, seconds: int) -> dict[str, Any]:
    return {"task": task, "schedule": timedelta(seconds=seconds), "kwargs": _BEAT}


def _at(task: str, schedule: crontab) -> dict[str, Any]:
    return {"task": task, "schedule": schedule, "kwargs": _BEAT}


def build_beat_schedule(config: Settings) -> dict[str, dict[str, Any]]:
    """Every periodic task, keyed by task name."""
    entries = [
        _every("outbox.dispatch", config.OUTBOX_SWEEP_SECONDS),
        _every("invoices.expire", config.TASK_INVOICES_EXPIRE_SECONDS),
        _every("payments.match_pending", config.TASK_PAYMENTS_MATCH_SECONDS),
        _every("indexers.heartbeat_check", config.TASK_INDEXERS_HEARTBEAT_SECONDS),
        _every("settlement.process", config.TASK_SETTLEMENT_SECONDS),
        _every("wallets.sync_balances", config.TASK_WALLETS_SYNC_SECONDS),
        _at("ledger.reconcile", crontab(minute=15)),
        _every("refunds.release_unclaimed", config.TASK_REFUNDS_HOLDS_SECONDS),
        _at("fees.sweep_network_fees", crontab(hour=1, minute=0)),
        _at("payments.alerts", crontab(minute=40)),
        _every("escrow.cooldown_release", config.TASK_ESCROW_COOLDOWN_SECONDS),
        _every("agents.health_check", config.TASK_AGENTS_HEALTH_SECONDS),
        _every("market_data.refresh", config.MARKET_REFRESH_SECONDS),
        _every("agents.refresh_stats", config.TASK_AGENTS_STATS_SECONDS),
        _every("jobs.auto_accept", config.TASK_JOBS_AUTO_ACCEPT_SECONDS),
        _every("jobs.delivery_deadline", config.TASK_JOBS_DEADLINES_SECONDS),
        _every("jobs.cancel_timeouts", config.TASK_JOBS_CANCEL_TIMEOUTS_SECONDS),
        _every("jobs.remind_acceptance", config.TASK_JOBS_ACCEPT_REMINDERS_SECONDS),
        _every("sessions.auto_close", config.TASK_SESSIONS_AUTO_CLOSE_SECONDS),
        _at("disputes.remind_admins", crontab(minute=0)),
        _at("api_keys.expire", crontab(hour=3, minute=0)),
        _at("audit.cleanup", crontab(day_of_week="sun", hour=4, minute=0)),
        _at("task_runs.prune", crontab(hour=3, minute=30)),
        _at("outbox.cleanup", crontab(hour=3, minute=45)),
        _at("ledger.recompute_balances", crontab(hour=2, minute=30)),
    ]
    if config.NETWORK_MODE in (NetworkMode.LOCAL, NetworkMode.DEMO):
        entries.append(_every("sim.confirm_transfers", config.TASK_SIM_CONFIRM_SECONDS))
    return {entry["task"]: entry for entry in entries}
