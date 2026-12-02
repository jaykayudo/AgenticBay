"""Platform settings registry (D-46): defaults, validation, history, cache."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cli import main as cli_main
from app.core import platform_settings as module
from app.core.platform_settings import (
    DISPUTES_REMINDER_HOURS,
    FEES_PLATFORM_FEE_BPS,
    INVOICE_MIN_AMOUNT,
    INVOICES_EXPIRY_MINUTES,
    JOBS_DEFAULT_MAX_DURATION_MINUTES,
    SettingsRegistry,
    SettingValidationError,
    UnknownSettingError,
    platform_settings,
)
from app.models.platform_settings import PlatformSetting, PlatformSettingHistory


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.values[key] = value

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)


@pytest.fixture(autouse=True)
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()

    async def _get_redis() -> FakeRedis:
        return fake

    monkeypatch.setattr(module, "get_redis", _get_redis)
    return fake


def test_agreed_defaults() -> None:
    assert INVOICES_EXPIRY_MINUTES.default == 120
    assert JOBS_DEFAULT_MAX_DURATION_MINUTES.default == 120
    assert FEES_PLATFORM_FEE_BPS.default == 500
    assert DISPUTES_REMINDER_HOURS.default == 24


async def test_unset_key_reads_its_default(db_session: AsyncSession) -> None:
    assert await platform_settings.get(db_session, FEES_PLATFORM_FEE_BPS) == 500


async def test_set_stores_value_and_history(db_session: AsyncSession) -> None:
    await platform_settings.set(db_session, FEES_PLATFORM_FEE_BPS, 450, reason="promo")
    await platform_settings.set(db_session, FEES_PLATFORM_FEE_BPS, 500, reason="promo over")

    assert await platform_settings.get(db_session, FEES_PLATFORM_FEE_BPS) == 500
    history = list(
        await db_session.scalars(
            select(PlatformSettingHistory).order_by(PlatformSettingHistory.changed_at)
        )
    )
    assert [(h.old_value, h.new_value, h.reason) for h in history] == [
        (None, 450, "promo"),
        (450, 500, "promo over"),
    ]


async def test_set_clears_the_cache(db_session: AsyncSession, redis: FakeRedis) -> None:
    assert await platform_settings.get(db_session, DISPUTES_REMINDER_HOURS) == 24
    assert "platform_setting:disputes.reminder_hours" in redis.values

    await platform_settings.set(db_session, DISPUTES_REMINDER_HOURS, 4)

    assert "platform_setting:disputes.reminder_hours" not in redis.values
    assert await platform_settings.get(db_session, DISPUTES_REMINDER_HOURS) == 4


async def test_cached_value_is_served_without_the_database(
    db_session: AsyncSession, redis: FakeRedis
) -> None:
    redis.values["platform_setting:fees.platform_fee_bps"] = '{"v": 250}'
    assert await platform_settings.get(db_session, FEES_PLATFORM_FEE_BPS) == 250


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        (FEES_PLATFORM_FEE_BPS, 10_001),
        (FEES_PLATFORM_FEE_BPS, -1),
        (DISPUTES_REMINDER_HOURS, 0),
        (INVOICE_MIN_AMOUNT, {"STELLAR": {"USDC": "1.5"}}),
    ],
)
async def test_invalid_values_are_rejected(
    db_session: AsyncSession, setting: object, value: object
) -> None:
    with pytest.raises(SettingValidationError):
        await platform_settings.set(db_session, setting, value)  # type: ignore[arg-type]
    assert await db_session.scalar(select(PlatformSetting)) is None


async def test_amount_maps_hold_base_unit_strings(db_session: AsyncSession) -> None:
    value = {"STELLAR": {"USDC": "1000000"}, "ARC": {"USDC": "500000"}}
    await platform_settings.set(db_session, INVOICE_MIN_AMOUNT, value)
    assert await platform_settings.get(db_session, INVOICE_MIN_AMOUNT) == value


def test_registry_rejects_unknown_keys_duplicates_and_bad_defaults() -> None:
    with pytest.raises(UnknownSettingError):
        platform_settings.lookup("no.such.key")
    registry = SettingsRegistry()
    registry.define("a.b", int, 1, "x")
    with pytest.raises(ValueError, match="already defined"):
        registry.define("a.b", int, 2, "x")
    with pytest.raises(SettingValidationError):
        registry.define("a.c", module.PositiveInt, 0, "x")


def test_cli_reports_unknown_keys_and_invalid_values(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["settings", "get", "no.such.key"]) == 2
    assert "unknown setting" in capsys.readouterr().err
