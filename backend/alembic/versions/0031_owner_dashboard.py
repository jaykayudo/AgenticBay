"""the agent owner dashboard (Phase 16)

- agent_tier_reviews: an owner's tier review request (D-64), one PENDING per agent
- agents.deleted_at: soft delete
- indexes jobs (agent_id, created_at) and invoices (agent_id, created_at)
- notification type TIER_REVIEW_REJECTED

0001 builds tables from the current models, so every step checks first.

Revision ID: 0031_owner_dashboard
Revises: 0030_dashboard_indexes
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0031_owner_dashboard"
down_revision: str | None = "0030_dashboard_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_TYPE = "TIER_REVIEW_REJECTED"
INDEXES = (
    ("ix_jobs_agent_created", "jobs", "agent_id, created_at"),
    ("ix_invoices_agent_created", "invoices", "agent_id, created_at"),
)


def upgrade() -> None:
    op.execute(f"ALTER TYPE notification_type ADD VALUE IF NOT EXISTS '{NEW_TYPE}'")
    op.execute(
        "DO $$ BEGIN CREATE TYPE tier_review_status AS ENUM "
        "('PENDING', 'APPROVED', 'REJECTED', 'WITHDRAWN'); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "agent_tier_reviews" not in inspector.get_table_names():
        op.create_table(
            "agent_tier_reviews",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "agent_id",
                sa.Uuid(),
                sa.ForeignKey("agents.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "requested_tier",
                postgresql.ENUM(name="agent_tier", create_type=False),
                nullable=False,
            ),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column(
                "links", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
            ),
            sa.Column(
                "status",
                postgresql.ENUM(name="tier_review_status", create_type=False),
                nullable=False,
            ),
            sa.Column(
                "decided_by",
                sa.Uuid(),
                sa.ForeignKey("admin_users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("decision_note", sa.Text(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        )
        op.create_index("ix_agent_tier_reviews_agent_id", "agent_tier_reviews", ["agent_id"])
        op.create_index("ix_agent_tier_reviews_status", "agent_tier_reviews", ["status"])
        op.create_index(
            "uq_agent_tier_reviews_pending",
            "agent_tier_reviews",
            ["agent_id"],
            unique=True,
            postgresql_where=sa.text("status = 'PENDING'"),
        )
    columns = {c["name"] for c in inspector.get_columns("agents")}
    if "deleted_at" not in columns:
        op.add_column("agents", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    for name, table, cols in INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({cols})")


def downgrade() -> None:
    for name, _table, _cols in INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    op.execute("ALTER TABLE agents DROP COLUMN IF EXISTS deleted_at")
    op.execute("DROP TABLE IF EXISTS agent_tier_reviews")
    op.execute("DROP TYPE IF EXISTS tier_review_status")

    # Postgres can't drop one enum value: rebuild the type without it (as 0025 does)
    bind = op.get_bind()
    op.execute(f"DELETE FROM notifications WHERE notification_type::text = '{NEW_TYPE}'")
    op.execute("ALTER TYPE notification_type RENAME TO notification_type_old")
    kept = [
        row[0]
        for row in bind.execute(
            sa.text(
                "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = 'notification_type_old' ORDER BY e.enumsortorder"
            )
        ).all()
        if row[0] != NEW_TYPE
    ]
    labels = ", ".join(f"'{v}'" for v in kept)
    op.execute(f"CREATE TYPE notification_type AS ENUM ({labels})")
    op.execute(
        "ALTER TABLE notifications ALTER COLUMN notification_type TYPE notification_type "
        "USING notification_type::text::notification_type"
    )
    op.execute("DROP TYPE notification_type_old")
