"""indexes for the user dashboard (Phase 15)

- jobs (buyer_id, created_at): the jobs list and analytics
- invoices (user_id, created_at): the Payments list
- chain_deposits (custody_wallet_id, block_time): a wallet's top-ups
- transfers (to_address, chain): refunds into a wallet

0001 builds tables from the current models, so every index is created only if missing.

Revision ID: 0030_dashboard_indexes
Revises: 0029_session_inputs
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0030_dashboard_indexes"
down_revision: str | None = "0029_session_inputs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEXES = (
    ("ix_jobs_buyer_created", "jobs", "buyer_id, created_at"),
    ("ix_invoices_user_created", "invoices", "user_id, created_at"),
    ("ix_chain_deposits_wallet_time", "chain_deposits", "custody_wallet_id, block_time"),
    ("ix_transfers_to_address_chain", "transfers", "to_address, chain"),
)


def upgrade() -> None:
    for name, table, columns in INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({columns})")


def downgrade() -> None:
    for name, _table, _columns in INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
