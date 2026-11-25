"""disputes and dispute_notes (D-53, C-5)

Revision ID: 0019_disputes
Revises: 0018_job_notices_agent_keys
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019_disputes"
down_revision: str | None = "0018_job_notices_agent_keys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _enum(name: str, values: Sequence[str]) -> None:
    labels = ", ".join(f"'{v}'" for v in values)
    op.execute(
        f"DO $$ BEGIN CREATE TYPE {name} AS ENUM ({labels}); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )


def upgrade() -> None:
    _enum("dispute_reason", ("NOT_DELIVERED", "WRONG_RESULT", "POOR_QUALITY", "OTHER"))
    _enum("dispute_status", ("OPEN", "UNDER_REVIEW", "RESOLVED", "WITHDRAWN"))
    _enum("dispute_outcome", ("FULL_TO_AGENT", "FULL_TO_USER", "SPLIT"))
    # 0001 builds tables from the current models, so they may already exist.
    if not sa.inspect(op.get_bind()).has_table("disputes"):
        op.execute(
            """
            CREATE TABLE disputes (
                id UUID PRIMARY KEY,
                job_id UUID NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                invoice_id UUID,
                opened_by_user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
                reason dispute_reason NOT NULL,
                description TEXT NOT NULL,
                evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
                agent_response TEXT,
                agent_responded_at TIMESTAMPTZ,
                status dispute_status NOT NULL,
                outcome dispute_outcome,
                agent_amount_base BIGINT,
                user_amount_base BIGINT,
                platform_fee_base BIGINT,
                resolved_by_admin_id UUID
                    CONSTRAINT fk_disputes_resolved_by_admin_users REFERENCES admin_users(id),
                resolution_note TEXT,
                opened_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                review_started_at TIMESTAMPTZ,
                resolved_at TIMESTAMPTZ,
                last_reminded_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    op.execute("CREATE INDEX IF NOT EXISTS ix_disputes_job_id ON disputes (job_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_disputes_status_opened_at ON disputes (status, opened_at)"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_disputes_active_job ON disputes (job_id) "
        "WHERE status IN ('OPEN', 'UNDER_REVIEW')"
    )
    if not sa.inspect(op.get_bind()).has_table("dispute_notes"):
        op.execute(
            """
            CREATE TABLE dispute_notes (
                id UUID PRIMARY KEY,
                dispute_id UUID NOT NULL REFERENCES disputes(id) ON DELETE CASCADE,
                admin_id UUID NOT NULL
                    CONSTRAINT fk_dispute_notes_admin_users REFERENCES admin_users(id),
                body TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_dispute_notes_dispute_id ON dispute_notes (dispute_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS dispute_notes")
    op.execute("DROP TABLE IF EXISTS disputes")
    op.execute("DROP TYPE IF EXISTS dispute_outcome")
    op.execute("DROP TYPE IF EXISTS dispute_status")
    op.execute("DROP TYPE IF EXISTS dispute_reason")
