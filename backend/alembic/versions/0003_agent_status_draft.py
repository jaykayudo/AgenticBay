"""agent status DRAFT for register-then-verify onboarding

A submitted agent is now registered as DRAFT and gets its orchestrator key;
it moves to PENDING only after the full probe (health, capabilities with the
key, /connect dry run and WebSocket dial-back) passes.

Revision ID: 0003_agent_status_draft
Revises: 0002_drop_registered_agents
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003_agent_status_draft"
down_revision: str | None = "0002_drop_registered_agents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_VALUES = ("PENDING", "ACTIVE", "PAUSED", "SUSPENDED", "REJECTED")


def upgrade() -> None:
    op.execute("ALTER TYPE agent_status ADD VALUE IF NOT EXISTS 'DRAFT' BEFORE 'PENDING'")


def downgrade() -> None:
    # Before this revision every submitted agent started as PENDING.
    op.execute("UPDATE agents SET status = 'PENDING' WHERE status = 'DRAFT'")
    op.execute("ALTER TYPE agent_status RENAME TO agent_status_old")
    values = ", ".join(f"'{v}'" for v in _OLD_VALUES)
    op.execute(f"CREATE TYPE agent_status AS ENUM ({values})")
    op.execute(
        "ALTER TABLE agents ALTER COLUMN status TYPE agent_status "
        "USING status::text::agent_status"
    )
    op.execute("DROP TYPE agent_status_old")
