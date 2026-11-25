"""llm_usage: tokens used per LLM call (GAP-LLM-03)

Revision ID: 0015_llm_usage
Revises: 0014_settings_admin_fks
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_llm_usage"
down_revision: str | None = "0014_settings_admin_fks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 0001 builds tables from the current models, so the table may already exist.
    if not sa.inspect(op.get_bind()).has_table("llm_usage"):
        op.create_table(
            "llm_usage",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("session_id", sa.Uuid(), nullable=True),
            sa.Column(
                "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
            ),
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("model", sa.String(128), nullable=False),
            sa.Column("purpose", sa.String(64), nullable=False),
            sa.Column("input_tokens", sa.Integer(), nullable=False),
            sa.Column("output_tokens", sa.Integer(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )
    op.execute("CREATE INDEX IF NOT EXISTS ix_llm_usage_created_at ON llm_usage (created_at)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_llm_usage_user_id_created_at "
        "ON llm_usage (user_id, created_at)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_llm_usage_session_id ON llm_usage (session_id)")


def downgrade() -> None:
    op.drop_table("llm_usage")
