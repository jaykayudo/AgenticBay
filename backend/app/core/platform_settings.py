"""DB-backed platform settings (D-46): business values admins change at runtime.

Keys are declared here with a pydantic schema and a default. A key with no row in
`platform_settings` uses its default. Reads go through a Redis cache; writes
validate, record history, commit and clear the cache.

Env settings (`app.core.config`) are for infrastructure; these are for business
rules (fees, windows, limits). Admin endpoints arrive in Phases 3 and 12; until
then use `uv run python -m app.cli settings get|set|list`.
"""

from __future__ import annotations

import enum
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Annotated, Any, Generic, TypeVar

from pydantic import AfterValidator, Field, StringConstraints, TypeAdapter, ValidationError
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.redis import get_redis
from app.models.platform_settings import PlatformSetting, PlatformSettingHistory

logger = logging.getLogger(__name__)

T = TypeVar("T")

_CACHE_PREFIX = "platform_setting"

PositiveInt = Annotated[int, Field(ge=1)]
NonNegativeInt = Annotated[int, Field(ge=0)]
BasisPoints = Annotated[int, Field(ge=0, le=10_000)]
# Money in base units as a decimal string (D-07), for example "1000000" = 1 USDC.
BaseUnits = Annotated[str, Field(pattern=r"^\d+$")]
# A decimal amount in USDC (not base units), for example "500" or "12.5" (D-47).
UsdcAmount = Annotated[str, Field(pattern=r"^(0|[1-9]\d*)(\.\d+)?$")]
# An agent tier name (D-47), for example "LEVEL_2".
TierName = Annotated[str, Field(pattern=r"^LEVEL_[1-9]\d*$")]
# {chain: {token: base units}}, for example {"STELLAR": {"USDC": "1000000"}} (C-3).
AmountMap = dict[str, dict[str, BaseUnits]]


class SettingValidationError(ValueError):
    """The value does not match the key's schema."""


class UnknownSettingError(KeyError):
    """No setting is declared under this key."""


class SettingScope(enum.StrEnum):
    """Who may change a setting (D-60): FINANCE for money keys, OPS for the rest."""

    MONEY = "money"
    OPERATIONS = "operations"


@dataclass(frozen=True)
class Setting(Generic[T]):
    """One declared setting: its key, schema, default, meaning and scope."""

    key: str
    adapter: TypeAdapter[T]
    default: T
    description: str
    scope: SettingScope = SettingScope.OPERATIONS
    schema_version: int = 1

    def validate(self, value: Any) -> T:
        """Validate (and coerce) a value against the schema."""
        try:
            return self.adapter.validate_python(value)
        except ValidationError as exc:
            raise SettingValidationError(f"{self.key}: {exc}") from exc


class SettingsRegistry:
    """Declarations plus cached reads and audited writes."""

    def __init__(self) -> None:
        self._settings: dict[str, Setting[Any]] = {}

    def define(
        self,
        key: str,
        schema: Any,
        default: T,
        description: str,
        *,
        scope: SettingScope = SettingScope.OPERATIONS,
        schema_version: int = 1,
    ) -> Setting[T]:
        """Declare a key. The default must satisfy the schema."""
        if key in self._settings:
            raise ValueError(f"setting {key} is already defined")
        setting: Setting[T] = Setting(
            key, TypeAdapter(schema), default, description, scope, schema_version
        )
        setting.validate(default)
        self._settings[key] = setting
        return setting

    def declared(self) -> list[Setting[Any]]:
        """Every declared setting, sorted by key."""
        return [self._settings[key] for key in sorted(self._settings)]

    def lookup(self, key: str) -> Setting[Any]:
        """The declaration for `key`, or UnknownSettingError."""
        try:
            return self._settings[key]
        except KeyError:
            raise UnknownSettingError(key) from None

    async def get(self, db: AsyncSession, setting: Setting[T]) -> T:
        """The current value: cache, then the database row, then the default."""
        cache_key = f"{_CACHE_PREFIX}:{setting.key}"
        try:
            cached = await (await get_redis()).get(cache_key)
        except RedisError:
            logger.warning("Settings cache read failed for %s", setting.key)
            cached = None
        if cached is not None:
            return setting.validate(json.loads(cached)["v"])

        row = await db.get(PlatformSetting, setting.key)
        value = setting.default if row is None else setting.validate(row.value)
        try:
            await (await get_redis()).set(
                cache_key, json.dumps({"v": value}), ex=settings.PLATFORM_SETTINGS_CACHE_SECONDS
            )
        except RedisError:
            logger.warning("Settings cache write failed for %s", setting.key)
        return value

    async def set(
        self,
        db: AsyncSession,
        setting: Setting[T],
        value: Any,
        *,
        by: uuid.UUID | None = None,
        reason: str | None = None,
    ) -> T:
        """Validate and store a new value, record it in history, commit, clear the cache."""
        validated = setting.validate(value)
        row = await db.scalar(
            select(PlatformSetting).where(PlatformSetting.key == setting.key).with_for_update()
        )
        old_value = row.value if row is not None else None
        if row is None:
            db.add(
                PlatformSetting(
                    key=setting.key,
                    value=validated,
                    schema_version=setting.schema_version,
                    updated_by=by,
                )
            )
        else:
            row.value = validated
            row.schema_version = setting.schema_version
            row.updated_by = by
        db.add(
            PlatformSettingHistory(
                key=setting.key,
                old_value=old_value,
                new_value=validated,
                changed_by=by,
                reason=reason,
            )
        )
        await db.commit()
        await self.invalidate(setting)
        return validated

    async def invalidate(self, setting: Setting[Any]) -> None:
        """Drop the cached value so the next read sees the database."""
        try:
            await (await get_redis()).delete(f"{_CACHE_PREFIX}:{setting.key}")
        except RedisError:
            logger.warning("Settings cache clear failed for %s", setting.key)

    async def overrides(self, db: AsyncSession) -> dict[str, Any]:
        """Keys that have a stored value, with that value."""
        rows = await db.scalars(select(PlatformSetting))
        return {row.key: row.value for row in rows}


platform_settings = SettingsRegistry()
define = platform_settings.define

# ── Declared settings (Phase 2 seeds; "used from" is the phase that reads them) ──

TASK_RUNS_RETENTION_DAYS = define(
    "task_runs.retention_days", PositiveInt, 30, "Days task_runs rows are kept (used from 2)."
)
SESSIONS_INACTIVITY_HOURS = define(
    "sessions.inactivity_hours", PositiveInt, 24, "Idle hours before a session closes (5)."
)
JOBS_ACCEPTANCE_WINDOW_HOURS = define(
    "jobs.acceptance_window_hours",
    PositiveInt,
    24,
    "Hours a user has to accept or dispute a delivered job before it auto-accepts (5).",
)
JOBS_DEFAULT_MAX_DURATION_MINUTES = define(
    "jobs.default_max_duration_minutes",
    PositiveInt,
    120,
    "Job time limit when the action doesn't set max_duration_minutes (5).",
)
INVOICES_EXPIRY_MINUTES = define(
    "invoices.expiry_minutes", PositiveInt, 120, "Minutes an unpaid invoice stays payable (7)."
)
INVOICES_PARTIAL_EXTENSION_MINUTES = define(
    "invoices.partial_payment_extension_minutes",
    NonNegativeInt,
    60,
    "When part of an invoice arrives, it stays payable at least this many minutes from "
    "then (0 = never extended) (7).",
)
INVOICE_MIN_AMOUNT: Setting[AmountMap] = define(
    "invoice.min_amount",
    AmountMap,
    {},
    "Smallest invoice total per chain and token, in base units (C-3, used from 7).",
    scope=SettingScope.MONEY,
)
DEPOSIT_DUST_THRESHOLD: Setting[AmountMap] = define(
    "deposit.dust_threshold",
    AmountMap,
    {},
    "Underpayment tolerated per chain and token, in base units; missing or 0 = exact (7).",
    scope=SettingScope.MONEY,
)
FEES_PLATFORM_FEE_BPS = define(
    "fees.platform_fee_bps",
    BasisPoints,
    500,
    "Platform fee in basis points; 500 = 5 % (7).",
    scope=SettingScope.MONEY,
)
FEES_PLATFORM_FEE_BPS_BY_TIER: Setting[dict[str, int]] = define(
    "fees.platform_fee_bps_by_tier",
    dict[TierName, BasisPoints],
    {},
    'Platform fee per agent tier, overriding fees.platform_fee_bps; {"LEVEL_3": 400} (10).',
    scope=SettingScope.MONEY,
)
TIER_CAP_BASE = define(
    "tier_cap.base",
    UsdcAmount,
    "500",
    "Principal cap per job at LEVEL_2, in USDC (D-47, 10).",
    scope=SettingScope.MONEY,
)
TIER_CAP_STEP_PCT = define(
    "tier_cap.step_pct",
    UsdcAmount,
    "50",
    "Percent the principal cap grows per tier above LEVEL_2: "
    "cap = base × (1 + step_pct/100)^(level − 2) (D-47, 10).",
    scope=SettingScope.MONEY,
)
TIER_CAP_OVERRIDES: Setting[dict[str, str]] = define(
    "tier_cap.overrides",
    dict[TierName, UsdcAmount],
    {},
    'Principal cap pinned per tier, in USDC; wins over the formula. {"LEVEL_4": "2000"} (10).',
    scope=SettingScope.MONEY,
)
PRINCIPAL_CAP_PER_USER_PER_DAY = define(
    "principal_cap.per_user_per_day",
    UsdcAmount,
    "1000",
    "Total principal one user may fund per UTC day, across chains, in USDC (10).",
    scope=SettingScope.MONEY,
)
REFUNDS_HOLD_HOURS = define(
    "refunds.hold_hours",
    PositiveInt,
    24,
    "Hours a refund with no destination is held before it becomes unclaimed (9).",
    scope=SettingScope.MONEY,
)
REFUNDS_HOLD_REMINDER_HOURS = define(
    "refunds.hold_reminder_hours",
    PositiveInt,
    2,
    "Hours before a held refund becomes unclaimed that the user is reminded (9).",
)
INVOICES_RELEASING_ALERT_HOURS = define(
    "invoices.releasing_alert_hours",
    PositiveInt,
    6,
    "Hours an invoice may stay RELEASING before FINANCE and SUPERADMIN are alerted (9).",
    scope=SettingScope.MONEY,
)
FEES_NETWORK_FEE_DRIFT_RATIO = define(
    "fees.network_fee_drift_ratio",
    Annotated[float, Field(ge=0)],
    1.0,
    "FINANCE is alerted when network fees collected over 30 days fall below this multiple "
    "of the gas spent, on chains whose gas token is the payment token (9).",
    scope=SettingScope.MONEY,
)
WALLETS_GAS_LOW_THRESHOLD: Setting[dict[str, str]] = define(
    "wallets.gas_low_threshold",
    dict[str, BaseUnits],
    {"ARC": "1000000", "SOLANA": "50000000", "STELLAR": "50000000"},
    "Native balance per chain (base units) below which the platform GAS wallet is reported "
    "low to FINANCE and SUPERADMIN (9).",
    scope=SettingScope.MONEY,
)
DISPUTES_REMINDER_HOURS = define(
    "disputes.reminder_hours",
    PositiveInt,
    24,
    "Hours an open dispute waits before FINANCE and SUPERADMIN are reminded, and again "
    "every this many hours until it is resolved (5).",
)
WALLETS_BALANCE_POLL_MINUTES = define(
    "wallets.balance_poll_minutes", PositiveInt, 5, "Minutes between on-chain balance polls (8)."
)
WALLETS_WITHDRAW_DAILY_LIMIT: Setting[AmountMap] = define(
    "wallets.withdraw_daily_limit",
    AmountMap,
    {},
    "Most a user may withdraw per chain and token per day, in base units; missing = no limit (8).",
    scope=SettingScope.MONEY,
)
WALLETS_MIN_NATIVE_BALANCE: Setting[dict[str, str]] = define(
    "wallets.min_native_balance",
    dict[str, BaseUnits],
    {"ARC": "10000", "SOLANA": "1000000", "STELLAR": "15000000"},
    "Native balance per chain (base units) a platform wallet needs for gas (and, on Stellar, "
    "its reserve); below it the wallet is flagged low on gas (8).",
    scope=SettingScope.MONEY,
)
TRANSFERS_MAX_ATTEMPTS = define(
    "transfers.max_attempts",
    PositiveInt,
    5,
    "Send attempts before a transfer is FAILED and FINANCE and SUPERADMIN are alerted (8).",
    scope=SettingScope.MONEY,
)
ESCROW_COOLDOWN_DAYS = define(
    "escrow.cooldown_days",
    NonNegativeInt,
    7,
    "Days a released escrow address rests before reuse (6).",
    scope=SettingScope.MONEY,
)
SESSIONS_SERVICE_RECONNECT_MINUTES = define(
    "sessions.service_reconnect_minutes",
    PositiveInt,
    10,
    "Minutes a dropped service agent may reconnect to a session with a fresh token (5).",
)
JOBS_CANCEL_ACK_SECONDS = define(
    "jobs.cancel_ack_seconds",
    PositiveInt,
    60,
    "Seconds an agent has to answer CANCEL_ACK when a user cancels a job in progress; "
    "acknowledged in time the service fee is refunded, otherwise not (5).",
)
JOBS_ACCEPTANCE_REMINDER_HOURS = define(
    "jobs.acceptance_reminder_hours",
    PositiveInt,
    3,
    "Hours before auto-accept that the user is reminded to accept or dispute (5).",
)
REVIEWS_EDIT_DAYS = define(
    "reviews.edit_days", PositiveInt, 7, "Days a user may edit their review of a job (5)."
)
SESSIONS_REDIRECT_MIN_CONFIDENCE = define(
    "sessions.redirect_min_confidence",
    Annotated[float, Field(ge=0, le=1)],
    0.7,
    "Least confidence for new-session routing to redirect a prompt that doesn't fit the "
    "connected agent; below it the user agent asks the user (5).",
)
SIM_CONFIRM_DELAY_SECONDS = define(
    "sim.confirm_delay_seconds",
    NonNegativeInt,
    3,
    "Seconds a simulated transfer stays PENDING before it confirms (LOCAL and DEMO, 6).",
)
SIM_FAILURE_RATE = define(
    "sim.failure_rate",
    Annotated[float, Field(ge=0, le=1)],
    0.0,
    "Share of simulated transfers that fail at confirmation, to test retries (6).",
)
OUTBOX_MAX_ATTEMPTS = define(
    "outbox.max_attempts",
    PositiveInt,
    10,
    "Handler attempts before an outbox event is marked failed and admins are alerted (2).",
)
OUTBOX_RETENTION_DAYS = define(
    "outbox.retention_days", PositiveInt, 30, "Days processed outbox events are kept (2)."
)


def _unique_categories(names: list[str]) -> list[str]:
    seen: set[str] = set()
    for name in names:
        if name.casefold() in seen:
            raise ValueError(f"category {name!r} is listed twice")
        seen.add(name.casefold())
    return names


CategoryName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
MARKETPLACE_CATEGORIES = define(
    "marketplace.categories",
    Annotated[list[CategoryName], AfterValidator(_unique_categories)],
    [
        "Analysis",
        "Automation",
        "Code",
        "Data",
        "Finance",
        "Marketing",
        "Productivity",
        "Research",
        "Writing",
    ],
    "Categories agent owners choose from, in display order. Removing one stops offering it; "
    "agents that have it keep it.",
)


def _peg_band(band: dict[str, str]) -> dict[str, str]:
    from decimal import Decimal, InvalidOperation  # noqa: PLC0415

    try:
        low, high = Decimal(band["low"]), Decimal(band["high"])
    except (KeyError, InvalidOperation) as exc:
        raise ValueError('the band needs "low" and "high" as decimal strings') from exc
    if not low < 1 < high:
        raise ValueError("the band must contain 1: low < 1 < high")
    return {"low": band["low"], "high": band["high"]}


MARKET_USDC_PEG_BAND = define(
    "market.usdc_peg_band",
    Annotated[dict[str, str], AfterValidator(_peg_band)],
    {"low": "0.99", "high": "1.01"},
    "USDC's USD price band; outside it for market.usdc_depeg_refreshes refreshes in a row, "
    "FINANCE and SUPERADMIN are alerted (Phase 20). An alert only: payments aren't paused.",
    scope=SettingScope.MONEY,
)
MARKET_USDC_DEPEG_REFRESHES = define(
    "market.usdc_depeg_refreshes",
    PositiveInt,
    3,
    "Price refreshes in a row outside market.usdc_peg_band before the depeg alert (Phase 20).",
    scope=SettingScope.MONEY,
)
