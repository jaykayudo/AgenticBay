"""drop dead columns, the agent_spending table and the DRAINING wallet status

- sessions.hmac_secret, sessions.webhook_url: never read or written (GAP-DATA-08)
- agents.proxy_contract_address: filled by a fake deploy step (GAP-AGT-06)
- agent_spending: agent spending is deferred (GAP-PAY-15)
- escrow_wallet_status DRAINING: never set (GAP-PAY-15)

Every step is idempotent, because 0001 builds tables from the current models.

Revision ID: 0004_drop_dead_columns
Revises: 0003_agent_status_draft
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004_drop_dead_columns"
down_revision: str | None = "0003_agent_status_draft"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_WALLET_STATUSES = ("AVAILABLE", "LOCKED", "MAINTENANCE")


def upgrade() -> None:
    op.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS hmac_secret")
    op.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS webhook_url")
    op.execute("ALTER TABLE agents DROP COLUMN IF EXISTS proxy_contract_address")
    op.execute("DROP TABLE IF EXISTS agent_spending")

    # Postgres can't drop an enum value: rebuild the type without DRAINING.
    op.execute(
        "UPDATE escrow_wallets SET status = 'MAINTENANCE' WHERE status::text = 'DRAINING'"
    )
    op.execute("ALTER TYPE escrow_wallet_status RENAME TO escrow_wallet_status_old")
    values = ", ".join(f"'{v}'" for v in _WALLET_STATUSES)
    op.execute(f"CREATE TYPE escrow_wallet_status AS ENUM ({values})")
    op.execute(
        "ALTER TABLE escrow_wallets ALTER COLUMN status TYPE escrow_wallet_status "
        "USING status::text::escrow_wallet_status"
    )
    op.execute("DROP TYPE escrow_wallet_status_old")


def downgrade() -> None:
    op.execute("ALTER TYPE escrow_wallet_status ADD VALUE IF NOT EXISTS 'DRAINING' AFTER 'LOCKED'")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_spending (
            id UUID PRIMARY KEY,
            job_id UUID NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            master_agent_id UUID NOT NULL REFERENCES agents(id) ON DELETE RESTRICT,
            sub_agent_id UUID NOT NULL REFERENCES agents(id) ON DELETE RESTRICT,
            invoice_id UUID NOT NULL REFERENCES invoices(id) ON DELETE RESTRICT,
            amount NUMERIC(20, 6) NOT NULL,
            description TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    for column in ("job_id", "master_agent_id", "sub_agent_id", "invoice_id"):
        op.execute(
            f"CREATE INDEX IF NOT EXISTS ix_agent_spending_{column} ON agent_spending ({column})"
        )
    op.execute("ALTER TABLE agents ADD COLUMN IF NOT EXISTS proxy_contract_address VARCHAR(255)")
    op.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS hmac_secret VARCHAR(255)")
    op.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS webhook_url VARCHAR(500)")
