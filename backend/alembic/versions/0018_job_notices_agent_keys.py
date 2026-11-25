"""job notification types; orchestrator keys encrypted at rest; action durations

- notification_type gains JOB_DELIVERED, JOB_ACCEPTED, JOB_CANCELLED,
  ACCEPTANCE_WINDOW_ENDING, SESSION_CLOSED
- agents.orchestrator_api_key (plaintext) becomes orchestrator_key_encrypted
  (AES-256-GCM, C-4) plus orchestrator_key_hash (unique). Existing keys are
  encrypted here, so KEY_MASTER_KEY must be set when agents exist.
- agent_actions.max_duration_minutes: the delivery deadline of a paid job

Revision ID: 0018_job_notices_agent_keys
Revises: 0017_sessions_and_jobs
Create Date: 2026-11-25
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018_job_notices_agent_keys"
down_revision: str | None = "0017_sessions_and_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_TYPES = (
    "JOB_DELIVERED",
    "JOB_ACCEPTED",
    "JOB_CANCELLED",
    "ACCEPTANCE_WINDOW_ENDING",
    "SESSION_CLOSED",
)
_CONTEXT = "agent.orchestrator_key"  # app.models.agents.ORCHESTRATOR_KEY_CONTEXT


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    from app.core.crypto import encrypt

    for value in NEW_TYPES:
        op.execute(f"ALTER TYPE notification_type ADD VALUE IF NOT EXISTS '{value}'")

    op.execute("ALTER TABLE agent_actions ADD COLUMN IF NOT EXISTS max_duration_minutes INTEGER")

    op.execute("ALTER TABLE agents ADD COLUMN IF NOT EXISTS orchestrator_key_encrypted TEXT")
    op.execute("ALTER TABLE agents ADD COLUMN IF NOT EXISTS orchestrator_key_hash VARCHAR(64)")
    if "orchestrator_api_key" in _columns("agents"):
        bind = op.get_bind()
        rows = bind.execute(sa.text("SELECT id, orchestrator_api_key FROM agents")).all()
        for agent_id, key in rows:
            bind.execute(
                sa.text(
                    "UPDATE agents SET orchestrator_key_encrypted = :enc, "
                    "orchestrator_key_hash = :hash WHERE id = :id"
                ),
                {
                    "enc": encrypt(key.encode(), context=_CONTEXT),
                    "hash": hashlib.sha256(key.encode()).hexdigest(),
                    "id": agent_id,
                },
            )
        op.execute("DROP INDEX IF EXISTS ix_agents_orchestrator_api_key")
        op.execute("ALTER TABLE agents DROP COLUMN orchestrator_api_key")
    op.execute("ALTER TABLE agents ALTER COLUMN orchestrator_key_encrypted SET NOT NULL")
    op.execute("ALTER TABLE agents ALTER COLUMN orchestrator_key_hash SET NOT NULL")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_agents_orchestrator_key_hash "
        "ON agents (orchestrator_key_hash)"
    )


def downgrade() -> None:
    from app.core.crypto import decrypt

    op.execute("ALTER TABLE agents ADD COLUMN orchestrator_api_key VARCHAR(64)")
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, orchestrator_key_encrypted FROM agents")).all()
    for agent_id, token in rows:
        bind.execute(
            sa.text("UPDATE agents SET orchestrator_api_key = :key WHERE id = :id"),
            {"key": decrypt(token, context=_CONTEXT).decode(), "id": agent_id},
        )
    op.execute("ALTER TABLE agents ALTER COLUMN orchestrator_api_key SET NOT NULL")
    op.execute(
        "CREATE UNIQUE INDEX ix_agents_orchestrator_api_key ON agents (orchestrator_api_key)"
    )
    op.execute("DROP INDEX IF EXISTS ix_agents_orchestrator_key_hash")
    op.execute("ALTER TABLE agents DROP COLUMN orchestrator_key_hash")
    op.execute("ALTER TABLE agents DROP COLUMN orchestrator_key_encrypted")
    op.execute("ALTER TABLE agent_actions DROP COLUMN IF EXISTS max_duration_minutes")
    new = ", ".join(f"'{v}'" for v in NEW_TYPES)
    op.execute(f"DELETE FROM notifications WHERE notification_type::text IN ({new})")
    op.execute("ALTER TYPE notification_type RENAME TO notification_type_old")
    old = (
        "SELECT unnest(enum_range(NULL::notification_type_old))::text AS v "
        f"EXCEPT SELECT unnest(ARRAY[{new}])"
    )
    values = [row[0] for row in bind.execute(sa.text(old)).all()]
    labels = ", ".join(f"'{v}'" for v in sorted(values))
    op.execute(f"CREATE TYPE notification_type AS ENUM ({labels})")
    op.execute(
        "ALTER TABLE notifications ALTER COLUMN notification_type TYPE notification_type "
        "USING notification_type::text::notification_type"
    )
    op.execute("DROP TYPE notification_type_old")
