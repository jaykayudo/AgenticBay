"""Checks every process runs before it starts work: web app, Celery workers and beat.

A failed check raises `StartupCheckError`; the process must exit rather than run
against the wrong database or with email delivery misconfigured.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.deployment import DeploymentMeta
from app.notifications.providers import EmailConfigurationError, get_email_transport
from app.payments.registry import ChainConfigError, check_chain_configs


class StartupCheckError(RuntimeError):
    """The process is misconfigured and must not start."""


async def check_deployment_mode(db: AsyncSession) -> None:
    """Refuse to run unless `deployment_meta` says this database belongs to NETWORK_MODE."""
    meta = await db.scalar(select(DeploymentMeta).where(DeploymentMeta.id == 1))
    if meta is None:
        raise StartupCheckError(
            "deployment_meta has no row: run `uv run alembic upgrade head` for this database"
        )
    if meta.network_mode != settings.NETWORK_MODE.value:
        raise StartupCheckError(
            f"NETWORK_MODE={settings.NETWORK_MODE.value} but this database belongs to "
            f"{meta.network_mode}. Point DATABASE_URL at the {settings.NETWORK_MODE.value} "
            "database (one database per mode, D-59)."
        )


def check_admin_secret() -> None:
    """Admin tokens need their own strong secret (D-30)."""
    secret = settings.ADMIN_JWT_SECRET
    if len(secret) < 32:
        raise StartupCheckError("ADMIN_JWT_SECRET must be set to at least 32 characters")
    if secret in {settings.SECRET_KEY, settings.JWT_SECRET}:
        raise StartupCheckError("ADMIN_JWT_SECRET must differ from SECRET_KEY and JWT_SECRET")


async def run_startup_checks() -> None:
    """Admin secret, chain configs (D-59), email delivery (D-62), then the database's mode."""
    check_admin_secret()
    try:
        check_chain_configs()
    except ChainConfigError as exc:
        raise StartupCheckError(str(exc)) from exc
    try:
        get_email_transport()
    except EmailConfigurationError as exc:
        raise StartupCheckError(str(exc)) from exc
    async with AsyncSessionLocal() as db:
        await check_deployment_mode(db)
