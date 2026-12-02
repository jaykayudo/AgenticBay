"""platform_settings and platform_setting_history (D-46)

Keys, schemas and defaults are declared in code (app/core/platform_settings.py);
a key without a row uses its default.

Revision ID: 0007_platform_settings
Revises: 0006_task_runs
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_platform_settings"
down_revision: str | None = "0006_task_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    # 0001 builds tables from the current models, so the tables may already exist.
    if not inspector.has_table("platform_settings"):
        op.create_table(
            "platform_settings",
            sa.Column("key", sa.String(100), primary_key=True),
            sa.Column("value", postgresql.JSONB(), nullable=False),
            sa.Column("schema_version", sa.Integer(), nullable=False),
            sa.Column("updated_by", sa.Uuid(), nullable=True),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )
    if not inspector.has_table("platform_setting_history"):
        op.create_table(
            "platform_setting_history",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("key", sa.String(100), nullable=False),
            sa.Column("old_value", postgresql.JSONB(), nullable=True),
            sa.Column("new_value", postgresql.JSONB(), nullable=False),
            sa.Column("changed_by", sa.Uuid(), nullable=True),
            sa.Column(
                "changed_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("reason", sa.Text(), nullable=True),
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_platform_setting_history_key_changed_at "
        "ON platform_setting_history (key, changed_at)"
    )


def downgrade() -> None:
    op.drop_table("platform_setting_history")
    op.drop_table("platform_settings")
