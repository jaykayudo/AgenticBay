"""A setting changed through the CLI is visible to the next read and recorded (D-46)."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from sqlalchemy import delete, select

from app.cli import settings_set
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import DISPUTES_REMINDER_HOURS, platform_settings
from app.core.redis import get_redis
from app.models.platform_settings import PlatformSetting, PlatformSettingHistory

KEY = DISPUTES_REMINDER_HOURS.key


@pytest.fixture(autouse=True)
async def clean_setting() -> AsyncGenerator[None, None]:
    yield
    async with AsyncSessionLocal() as db:
        await db.execute(delete(PlatformSetting).where(PlatformSetting.key == KEY))
        await db.execute(delete(PlatformSettingHistory).where(PlatformSettingHistory.key == KEY))
        await db.commit()
    await platform_settings.invalidate(DISPUTES_REMINDER_HOURS)


async def test_cli_change_is_visible_to_the_next_read_and_in_history() -> None:
    async with AsyncSessionLocal() as db:
        assert await platform_settings.get(db, DISPUTES_REMINDER_HOURS) == 24
    assert await (await get_redis()).get(f"platform_setting:{KEY}") is not None  # cached

    assert await settings_set(KEY, "6", reason="faster turnaround") == 0

    async with AsyncSessionLocal() as db:
        assert await platform_settings.get(db, DISPUTES_REMINDER_HOURS) == 6
        history = (
            await db.scalars(
                select(PlatformSettingHistory).where(PlatformSettingHistory.key == KEY)
            )
        ).one()
    assert (history.old_value, history.new_value, history.reason) == (
        None,
        6,
        "faster turnaround",
    )
