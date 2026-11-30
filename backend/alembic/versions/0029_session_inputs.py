"""session input requests and the cancel note (Phase 14, FE-06, FE-09)

- session_input_requests: a service agent's INPUT_REQUIRED, its prefill and the
  redacted answer (the real values only go to the agent)
- jobs.cancel_note: the person's own words when they cancel

0001 builds tables from the current models, so every step checks first.

Revision ID: 0029_session_inputs
Revises: 0028_newsletter
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029_session_inputs"
down_revision: str | None = "0028_newsletter"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "DO $$ BEGIN CREATE TYPE input_request_status AS ENUM ('OPEN', 'ANSWERED', 'CANCELLED'); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    op.execute(
        "DO $$ BEGIN CREATE TYPE input_answered_by AS ENUM ('AGENT', 'USER'); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("session_input_requests"):
        op.execute(
            """
            CREATE TABLE session_input_requests (
                id UUID PRIMARY KEY,
                session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                job_id UUID REFERENCES jobs(id) ON DELETE SET NULL,
                request_id VARCHAR(100) NOT NULL,
                message TEXT NOT NULL,
                schema JSONB NOT NULL,
                status input_request_status NOT NULL DEFAULT 'OPEN',
                prefill JSONB NOT NULL DEFAULT '{}'::jsonb,
                values_redacted JSONB,
                answered_by input_answered_by,
                answered_at TIMESTAMPTZ,
                cancel_reason VARCHAR(200),
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                CONSTRAINT uq_session_input_request UNIQUE (session_id, request_id)
            )
            """
        )
        op.execute(
            "CREATE INDEX ix_session_input_requests_session_id ON session_input_requests (session_id)"
        )
        op.execute(
            "CREATE INDEX ix_session_input_requests_job_id ON session_input_requests (job_id)"
        )
    columns = {c["name"] for c in inspector.get_columns("jobs")}
    if "cancel_note" not in columns:
        op.add_column("jobs", sa.Column("cancel_note", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "cancel_note")
    op.execute("DROP TABLE IF EXISTS session_input_requests")
    op.execute("DROP TYPE IF EXISTS input_answered_by")
    op.execute("DROP TYPE IF EXISTS input_request_status")
