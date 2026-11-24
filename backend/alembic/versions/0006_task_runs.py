"""task_runs: one row per background task run (D-27)

Revision ID: 0006_task_runs
Revises: 0005_deployment_meta
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_task_runs"
down_revision: str | None = "0005_deployment_meta"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 0001 builds tables from the current models, so the table may already exist.
    if not sa.inspect(op.get_bind()).has_table("task_runs"):
        op.create_table(
            "task_runs",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("task_name", sa.String(100), nullable=False),
            sa.Column("celery_task_id", sa.String(255), nullable=True),
            sa.Column("trigger", sa.String(16), nullable=False),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column(
                "started_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("duration_ms", sa.Integer(), nullable=True),
            sa.Column("attempt", sa.Integer(), nullable=False),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("result", postgresql.JSONB(), nullable=True),
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_task_runs_task_name_started_at "
        "ON task_runs (task_name, started_at DESC)"
    )


def downgrade() -> None:
    op.drop_table("task_runs")
