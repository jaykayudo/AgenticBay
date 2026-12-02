"""sessions and jobs become database state machines (D-25, D-23, C-9)

- session_phase: STARTED | CONNECTED | IN_JOB | CLOSED (old phases mapped)
- sessions: created_via, initial_prompt, payment_chain, last_user_activity_at,
  last_message_seq, job_count, close_reason; drop graph_state and
  job_session_auth_token (tokens are issued per connection now)
- job_status: CREATED … RESOLVED (old statuses mapped); jobs gain seq
  (UNIQUE per session), action, arguments (was action_inputs) and lifecycle
  timestamps; drop llm_interpretation and formatted_response
- session_messages replaces the unused messages table (GAP-DATA-08)

0001 builds tables from the current models, so on a fresh database most of
this is already in place; every step checks first.

Revision ID: 0017_sessions_and_jobs
Revises: 0016_embedding_model
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017_sessions_and_jobs"
down_revision: str | None = "0016_embedding_model"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PHASES = ("STARTED", "CONNECTED", "IN_JOB", "CLOSED")
_PHASE_MAP = {
    "SEARCHING": "STARTED",
    "CONNECTING": "STARTED",
    "ACTIVE": "CONNECTED",
    "AWAITING_PAYMENT": "IN_JOB",
    "CLOSING": "CLOSED",
}
_OLD_PHASES = ("STARTED", "SEARCHING", "CONNECTING", "ACTIVE", "AWAITING_PAYMENT", "CLOSING", "CLOSED")

_STATUSES = (
    "CREATED",
    "AWAITING_PAYMENT",
    "IN_PROGRESS",
    "DELIVERED",
    "ACCEPTED",
    "SETTLED",
    "EXPIRED",
    "CANCELLED",
    "FAILED",
    "DISPUTED",
    "RESOLVED",
)
_STATUS_MAP = {
    "AWAITING_INVOICE": "CREATED",
    "INVOICE_GENERATED": "AWAITING_PAYMENT",
    "PAYMENT_VERIFIED": "IN_PROGRESS",
    "COMPLETED": "SETTLED",
    "REFUNDED": "CANCELLED",
}
_OLD_STATUSES = (
    "AWAITING_INVOICE",
    "INVOICE_GENERATED",
    "AWAITING_PAYMENT",
    "PAYMENT_VERIFIED",
    "IN_PROGRESS",
    "COMPLETED",
    "FAILED",
    "DISPUTED",
    "REFUNDED",
    "EXPIRED",
)


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _rebuild_enum(
    type_name: str, table: str, column: str, values: Sequence[str], mapping: dict[str, str]
) -> None:
    """Recreate an enum type with `values`, mapping old labels through `mapping`."""
    cases = " ".join(f"WHEN '{old}' THEN '{new}'" for old, new in mapping.items())
    op.execute(f"ALTER TYPE {type_name} RENAME TO {type_name}_old")
    labels = ", ".join(f"'{v}'" for v in values)
    op.execute(f"CREATE TYPE {type_name} AS ENUM ({labels})")
    op.execute(f"ALTER TABLE {table} ALTER COLUMN {column} DROP DEFAULT")
    op.execute(
        f"ALTER TABLE {table} ALTER COLUMN {column} TYPE {type_name} USING "
        f"(CASE {column}::text {cases} ELSE {column}::text END)::{type_name}"
    )
    op.execute(f"DROP TYPE {type_name}_old")


def upgrade() -> None:
    bind = op.get_bind()

    # ── sessions ────────────────────────────────────────────────────────────────
    _rebuild_enum("session_phase", "sessions", "phase", _PHASES, _PHASE_MAP)
    op.execute("ALTER TABLE sessions ALTER COLUMN phase SET DEFAULT 'STARTED'")
    op.execute(
        "DO $$ BEGIN CREATE TYPE session_origin AS ENUM ('WEB', 'EXTERNAL_API'); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    op.execute(
        "ALTER TABLE sessions ADD COLUMN IF NOT EXISTS created_via session_origin "
        "NOT NULL DEFAULT 'WEB'"
    )
    op.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS initial_prompt TEXT")
    op.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS payment_chain VARCHAR(32)")
    op.execute(
        "ALTER TABLE sessions ADD COLUMN IF NOT EXISTS last_user_activity_at "
        "TIMESTAMPTZ NOT NULL DEFAULT now()"
    )
    op.execute(
        "ALTER TABLE sessions ADD COLUMN IF NOT EXISTS last_message_seq INTEGER NOT NULL DEFAULT 0"
    )
    op.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS job_count INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS close_reason VARCHAR(32)")
    op.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS graph_state")
    op.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS job_session_auth_token")
    op.execute("UPDATE sessions SET closed_at = COALESCE(closed_at, updated_at) WHERE phase = 'CLOSED'")

    # ── jobs ────────────────────────────────────────────────────────────────────
    _rebuild_enum("job_status", "jobs", "status", _STATUSES, _STATUS_MAP)
    op.execute("ALTER TABLE jobs ALTER COLUMN status SET DEFAULT 'CREATED'")
    columns = _columns("jobs")
    if "action_inputs" in columns and "arguments" not in columns:
        op.execute("ALTER TABLE jobs RENAME COLUMN action_inputs TO arguments")
    op.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS arguments JSONB")
    op.execute("UPDATE jobs SET arguments = '{}'::jsonb WHERE arguments IS NULL")
    op.execute("ALTER TABLE jobs ALTER COLUMN arguments SET DEFAULT '{}'::jsonb")
    op.execute("ALTER TABLE jobs ALTER COLUMN arguments SET NOT NULL")
    op.execute("ALTER TABLE jobs DROP COLUMN IF EXISTS llm_interpretation")
    op.execute("ALTER TABLE jobs DROP COLUMN IF EXISTS formatted_response")
    for column, ddl in [
        ("seq", "INTEGER"),
        ("action", "VARCHAR(100)"),
        ("spend_report", "JSONB"),
        ("paid_at", "TIMESTAMPTZ"),
        ("deliver_deadline", "TIMESTAMPTZ"),
        ("delivered_at", "TIMESTAMPTZ"),
        ("accept_deadline", "TIMESTAMPTZ"),
        ("accept_reminded_at", "TIMESTAMPTZ"),
        ("accepted_at", "TIMESTAMPTZ"),
        ("accepted_automatically", "BOOLEAN NOT NULL DEFAULT false"),
        ("cancel_requested_at", "TIMESTAMPTZ"),
        ("cancelled_at", "TIMESTAMPTZ"),
        ("cancel_reason", "VARCHAR(32)"),
        ("cancel_outcome", "VARCHAR(32)"),
        ("failed_at", "TIMESTAMPTZ"),
        ("failure_reason", "TEXT"),
    ]:
        op.execute(f"ALTER TABLE jobs ADD COLUMN IF NOT EXISTS {column} {ddl}")
    # Number existing jobs 1, 2, 3 … per session, oldest first.
    op.execute(
        "UPDATE jobs SET seq = numbered.n FROM ("
        "  SELECT id, row_number() OVER (PARTITION BY session_id ORDER BY created_at, id) AS n"
        "  FROM jobs) AS numbered "
        "WHERE jobs.id = numbered.id AND jobs.seq IS NULL"
    )
    op.execute("ALTER TABLE jobs ALTER COLUMN seq SET NOT NULL")
    op.execute(
        "UPDATE sessions SET job_count = counts.n FROM ("
        "  SELECT session_id, max(seq) AS n FROM jobs GROUP BY session_id) AS counts "
        "WHERE sessions.id = counts.session_id"
    )
    op.execute(
        "DO $$ BEGIN ALTER TABLE jobs ADD CONSTRAINT uq_jobs_session_seq UNIQUE (session_id, seq); "
        "EXCEPTION WHEN duplicate_table OR duplicate_object THEN NULL; END $$"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_jobs_status_accept_deadline ON jobs (status, accept_deadline)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_jobs_status_deliver_deadline "
        "ON jobs (status, deliver_deadline)"
    )

    # ── messages → session_messages ─────────────────────────────────────────────
    op.execute("DROP TABLE IF EXISTS messages")
    op.execute("DROP TYPE IF EXISTS agent_type")
    if not sa.inspect(bind).has_table("session_messages"):
        op.execute("DROP TYPE IF EXISTS message_direction")
        op.execute(
            "CREATE TYPE message_direction AS ENUM "
            "('USER_TO_UA', 'UA_TO_USER', 'UA_TO_ORC', 'ORC_TO_UA', 'ORC_TO_SA', 'SA_TO_ORC')"
        )
        op.execute(
            "DO $$ BEGIN CREATE TYPE message_kind AS ENUM ('CHAT', 'PROTOCOL'); "
            "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
        )
        op.execute(
            """
            CREATE TABLE session_messages (
                id UUID PRIMARY KEY,
                session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                job_id UUID REFERENCES jobs(id) ON DELETE SET NULL,
                seq INTEGER NOT NULL,
                direction message_direction NOT NULL,
                kind message_kind NOT NULL,
                type VARCHAR(50) NOT NULL,
                payload JSONB NOT NULL,
                delivered_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                CONSTRAINT uq_session_messages_session_seq UNIQUE (session_id, seq)
            )
            """
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_session_messages_job_id ON session_messages (job_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_session_messages_undelivered "
        "ON session_messages (session_id, direction, seq) WHERE delivered_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS session_messages")
    op.execute("DROP TYPE IF EXISTS message_kind")
    op.execute("DROP TYPE IF EXISTS message_direction")
    op.execute("CREATE TYPE message_direction AS ENUM ('INBOUND', 'OUTBOUND')")
    op.execute("CREATE TYPE agent_type AS ENUM ('USER', 'ORCHESTRATOR', 'SERVICE')")
    op.execute(
        """
        CREATE TABLE messages (
            id UUID PRIMARY KEY,
            session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            direction message_direction NOT NULL,
            from_agent_type agent_type NOT NULL,
            to_agent_type agent_type NOT NULL,
            message_type VARCHAR(50) NOT NULL,
            content TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX ix_messages_session_id ON messages (session_id)")

    op.execute("ALTER TABLE jobs DROP CONSTRAINT IF EXISTS uq_jobs_session_seq")
    op.execute("DROP INDEX IF EXISTS ix_jobs_status_accept_deadline")
    op.execute("DROP INDEX IF EXISTS ix_jobs_status_deliver_deadline")
    for column in (
        "seq",
        "action",
        "spend_report",
        "paid_at",
        "deliver_deadline",
        "delivered_at",
        "accept_deadline",
        "accept_reminded_at",
        "accepted_at",
        "accepted_automatically",
        "cancel_requested_at",
        "cancelled_at",
        "cancel_reason",
        "cancel_outcome",
        "failed_at",
        "failure_reason",
    ):
        op.execute(f"ALTER TABLE jobs DROP COLUMN IF EXISTS {column}")
    op.execute("ALTER TABLE jobs ALTER COLUMN arguments DROP NOT NULL")
    op.execute("ALTER TABLE jobs ALTER COLUMN arguments DROP DEFAULT")
    op.execute("ALTER TABLE jobs RENAME COLUMN arguments TO action_inputs")
    op.execute("ALTER TABLE jobs ADD COLUMN llm_interpretation JSONB")
    op.execute("ALTER TABLE jobs ADD COLUMN formatted_response JSONB")
    _rebuild_enum(
        "job_status",
        "jobs",
        "status",
        _OLD_STATUSES,
        {
            "CREATED": "AWAITING_INVOICE",
            "DELIVERED": "IN_PROGRESS",
            "ACCEPTED": "COMPLETED",
            "SETTLED": "COMPLETED",
            "CANCELLED": "REFUNDED",
            "RESOLVED": "COMPLETED",
        },
    )
    op.execute("ALTER TABLE jobs ALTER COLUMN status SET DEFAULT 'AWAITING_INVOICE'")

    for column in (
        "created_via",
        "initial_prompt",
        "payment_chain",
        "last_user_activity_at",
        "last_message_seq",
        "job_count",
        "close_reason",
    ):
        op.execute(f"ALTER TABLE sessions DROP COLUMN IF EXISTS {column}")
    op.execute("DROP TYPE IF EXISTS session_origin")
    op.execute("ALTER TABLE sessions ADD COLUMN graph_state JSONB NOT NULL DEFAULT '{}'::jsonb")
    op.execute(
        "ALTER TABLE sessions ADD COLUMN job_session_auth_token VARCHAR(512) NOT NULL DEFAULT ''"
    )
    _rebuild_enum(
        "session_phase",
        "sessions",
        "phase",
        _OLD_PHASES,
        {"CONNECTED": "ACTIVE", "IN_JOB": "AWAITING_PAYMENT"},
    )
    op.execute("ALTER TABLE sessions ALTER COLUMN phase SET DEFAULT 'STARTED'")
