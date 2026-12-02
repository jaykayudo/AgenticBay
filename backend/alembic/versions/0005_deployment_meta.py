"""deployment_meta: the network mode this database belongs to (D-59)

The row is written once, from NETWORK_MODE at the time of the migration. Every
process compares it with its own NETWORK_MODE at startup and refuses to run on
a mismatch.

Revision ID: 0005_deployment_meta
Revises: 0004_drop_dead_columns
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_deployment_meta"
down_revision: str | None = "0004_drop_dead_columns"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    from app.core.config import settings

    # 0001 builds tables from the current models, so the table may already exist.
    if not sa.inspect(op.get_bind()).has_table("deployment_meta"):
        op.create_table(
            "deployment_meta",
            sa.Column("id", sa.SmallInteger(), primary_key=True),
            sa.Column("network_mode", sa.String(16), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.CheckConstraint("id = 1", name="ck_deployment_meta_single_row"),
        )
    op.execute(
        sa.text(
            "INSERT INTO deployment_meta (id, network_mode) VALUES (1, :mode) "
            "ON CONFLICT (id) DO NOTHING"
        ).bindparams(mode=settings.NETWORK_MODE.value)
    )


def downgrade() -> None:
    op.drop_table("deployment_meta")
