"""The deployment-mode guard (D-59) against the real deployment_meta row."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.modes import NetworkMode
from app.core.startup import StartupCheckError, check_deployment_mode


async def test_matching_mode_passes(db: AsyncSession) -> None:
    await check_deployment_mode(db)


async def test_other_mode_is_refused(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "NETWORK_MODE", NetworkMode.DEMO)
    with pytest.raises(StartupCheckError, match="belongs to LOCAL"):
        await check_deployment_mode(db)


async def test_missing_row_is_refused(db: AsyncSession) -> None:
    await db.execute(text("DELETE FROM deployment_meta"))
    with pytest.raises(StartupCheckError, match="alembic upgrade head"):
        await check_deployment_mode(db)


async def test_only_one_row_is_allowed(db: AsyncSession) -> None:
    with pytest.raises(Exception, match="ck_deployment_meta_single_row"):
        await db.execute(text("INSERT INTO deployment_meta (id, network_mode) VALUES (2, 'DEMO')"))
