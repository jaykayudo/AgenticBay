"""outbox_events: the transactional outbox

Pending rows (processed_at and failed_at both NULL) are the only ones the
dispatcher reads, so the index on available_at covers pending rows only.

Revision ID: 0008_outbox_events
Revises: 0007_platform_settings
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_outbox_events"
down_revision: str | None = "0007_platform_settings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 0001 builds tables from the current models, so the table may already exist.
    if not sa.inspect(op.get_bind()).has_table("outbox_events"):
        op.create_table(
            "outbox_events",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("event_type", sa.String(100), nullable=False),
            sa.Column("aggregate_type", sa.String(50), nullable=False),
            sa.Column("aggregate_id", sa.Uuid(), nullable=False),
            sa.Column("payload", postgresql.JSONB(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "available_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_outbox_events_pending ON outbox_events (available_at) "
        "WHERE processed_at IS NULL AND failed_at IS NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_outbox_events_aggregate "
        "ON outbox_events (aggregate_type, aggregate_id)"
    )


def downgrade() -> None:
    op.drop_table("outbox_events")
