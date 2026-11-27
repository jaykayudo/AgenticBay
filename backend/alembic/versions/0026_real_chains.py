"""real chains (Phase 11)

- stellar_transactions: signed envelopes, stored before submission (one per
  provider idempotency key), so a retry never signs a second payment
- stellar_deposit_details and circle_deposit_details (D-50)

0001 builds tables from the current models, so every step checks first.

Revision ID: 0026_real_chains
Revises: 0025_funded_services
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026_real_chains"
down_revision: str | None = "0025_funded_services"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = {
    "stellar_transactions": """
        id UUID PRIMARY KEY,
        idempotency_key VARCHAR(200) NOT NULL UNIQUE,
        source_address VARCHAR(128) NOT NULL,
        fee_source_address VARCHAR(128),
        envelope_xdr TEXT NOT NULL,
        tx_hash VARCHAR(64) NOT NULL UNIQUE,
        inner_tx_hash VARCHAR(64) NOT NULL,
        sequence BIGINT NOT NULL,
        status stellar_tx_status NOT NULL,
        attempt INTEGER NOT NULL DEFAULT 1,
        ledger INTEGER,
        fee_charged BIGINT,
        error TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        submitted_at TIMESTAMPTZ
    """,
    "stellar_deposit_details": """
        deposit_id UUID PRIMARY KEY REFERENCES chain_deposits(id) ON DELETE CASCADE,
        muxed_account VARCHAR(80),
        muxed_id VARCHAR(24),
        memo VARCHAR(64),
        memo_type VARCHAR(16),
        paging_token VARCHAR(64) NOT NULL,
        ledger_seq INTEGER,
        operation_id VARCHAR(32) NOT NULL
    """,
    "circle_deposit_details": """
        deposit_id UUID PRIMARY KEY REFERENCES chain_deposits(id) ON DELETE CASCADE,
        circle_transaction_id VARCHAR(64) NOT NULL UNIQUE,
        circle_wallet_id VARCHAR(64),
        state VARCHAR(16) NOT NULL,
        raw JSONB NOT NULL DEFAULT '{}'::jsonb
    """,
}


def upgrade() -> None:
    op.execute(
        "DO $$ BEGIN CREATE TYPE stellar_tx_status AS ENUM "
        "('SIGNED', 'APPLIED', 'FAILED', 'DEAD'); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    inspector = sa.inspect(op.get_bind())
    for table, ddl in TABLES.items():
        if not inspector.has_table(table):
            op.execute(f"CREATE TABLE {table} ({ddl})")


def downgrade() -> None:
    for table in reversed(list(TABLES)):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP TYPE IF EXISTS stellar_tx_status")
