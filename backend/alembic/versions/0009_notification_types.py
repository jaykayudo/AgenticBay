"""notification_type values for the Phase 3 catalogue

Revision ID: 0009_notification_types
Revises: 0008_outbox_events
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0009_notification_types"
down_revision: str | None = "0008_outbox_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_VALUES = (
    "WELCOME",
    "ACCOUNT_SECURITY",
    "API_KEY_CREATED",
    "API_KEY_REVOKED",
    "API_KEY_ROTATED",
    "AGENT_LISTING_REVIEWED",
    "SYSTEM",
)
OLD_VALUES = (
    "JOB_STARTED",
    "JOB_COMPLETED",
    "JOB_FAILED",
    "PAYMENT_SENT",
    "PAYMENT_RECEIVED",
    "INVOICE_GENERATED",
    "INVOICE_PAID",
    "DISPUTE_OPENED",
    "DISPUTE_RESOLVED",
    "AGENT_HIRED",
    "REVIEW_RECEIVED",
    "LOW_BALANCE",
    "AGENT_HEALTH_DEGRADED",
    "AGENT_SUSPENDED",
)


def upgrade() -> None:
    for value in NEW_VALUES:
        op.execute(f"ALTER TYPE notification_type ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    new = ", ".join(f"'{v}'" for v in NEW_VALUES)
    op.execute(f"DELETE FROM notifications WHERE notification_type::text IN ({new})")
    op.execute("ALTER TYPE notification_type RENAME TO notification_type_old")
    old = ", ".join(f"'{v}'" for v in OLD_VALUES)
    op.execute(f"CREATE TYPE notification_type AS ENUM ({old})")
    op.execute(
        "ALTER TABLE notifications ALTER COLUMN notification_type TYPE notification_type "
        "USING notification_type::text::notification_type"
    )
    op.execute("DROP TYPE notification_type_old")
