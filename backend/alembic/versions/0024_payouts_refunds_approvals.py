"""payouts, refunds, disputes and approvals (Phase 9)

- new: approval_requests (four-eyes: approved_by <> requested_by), treasury_addresses
- invoices.refund_hold_until and refund_hold_reminded_at (held refunds, D-44)
- transfers.gas_payer_custody_wallet_id (the GAS wallet fronts escrow and FEES gas)
- sim_transfers.fee_payer_address (who paid the simulated gas)
- notification types for payouts and refunds
- escrow_wallet_status regains COOLDOWN and RETIRED: on a fresh database 0001
  builds the enum from the models and 0004 rebuilds it from its old list, and
  0021 only recreates it when the legacy Circle table is there, so a pooled
  address could never go to cooldown (found when Phase 9 freed escrow)

0001 builds tables from the current models, so every step checks first.

Revision ID: 0024_payouts_refunds_approvals
Revises: 0023_transfers_and_user_wallets
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024_payouts_refunds_approvals"
down_revision: str | None = "0023_transfers_and_user_wallets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_NOTIFICATION_TYPES = (
    "PAYOUT_SENT",
    "PAYOUT_HELD",
    "REFUND_ISSUED",
    "REFUND_HELD",
    "REFUND_UNCLAIMED",
)

ENUMS = {
    "approval_kind": ("FEE_WITHDRAWAL", "REFUND_RESOLVED", "LEDGER_ADJUSTMENT"),
    "approval_status": (
        "PENDING_APPROVAL",
        "APPROVED",
        "REJECTED",
        "EXECUTING",
        "EXECUTED",
        "FAILED",
    ),
}

TABLES = {
    "approval_requests": """
        id UUID PRIMARY KEY,
        kind approval_kind NOT NULL,
        payload JSONB NOT NULL,
        status approval_status NOT NULL,
        requested_by UUID NOT NULL REFERENCES admin_users(id) ON DELETE RESTRICT,
        requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        reason TEXT NOT NULL DEFAULT '',
        approved_by UUID REFERENCES admin_users(id) ON DELETE RESTRICT,
        approved_at TIMESTAMPTZ,
        rejected_by UUID REFERENCES admin_users(id) ON DELETE RESTRICT,
        rejected_at TIMESTAMPTZ,
        rejection_note TEXT,
        transfer_id UUID REFERENCES transfers(id) ON DELETE RESTRICT,
        ledger_transaction_id UUID REFERENCES ledger_transactions(id) ON DELETE RESTRICT,
        executed_at TIMESTAMPTZ,
        failure_reason TEXT,
        CONSTRAINT ck_approval_requests_four_eyes
            CHECK (approved_by IS NULL OR approved_by <> requested_by)
    """,
    "treasury_addresses": """
        id UUID PRIMARY KEY,
        chain chain NOT NULL,
        token VARCHAR(16) NOT NULL,
        address VARCHAR(128) NOT NULL,
        label VARCHAR(120) NOT NULL DEFAULT '',
        added_by UUID NOT NULL REFERENCES admin_users(id) ON DELETE RESTRICT,
        added_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        is_active BOOLEAN NOT NULL DEFAULT true,
        deactivated_by UUID REFERENCES admin_users(id) ON DELETE RESTRICT,
        deactivated_at TIMESTAMPTZ
    """,
}

INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_approval_requests_status_requested_at "
    "ON approval_requests (status, requested_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_treasury_addresses_active "
    "ON treasury_addresses (chain, token, address) WHERE is_active",
]


def _enum(name: str, values: Sequence[str]) -> None:
    labels = ", ".join(f"'{v}'" for v in values)
    op.execute(
        f"DO $$ BEGIN CREATE TYPE {name} AS ENUM ({labels}); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )


def upgrade() -> None:
    for value in NEW_NOTIFICATION_TYPES:
        op.execute(f"ALTER TYPE notification_type ADD VALUE IF NOT EXISTS '{value}'")
    for value in ("COOLDOWN", "RETIRED"):
        op.execute(f"ALTER TYPE escrow_wallet_status ADD VALUE IF NOT EXISTS '{value}'")
    for name, values in ENUMS.items():
        _enum(name, values)
    inspector = sa.inspect(op.get_bind())
    for table, ddl in TABLES.items():
        if not inspector.has_table(table):
            op.execute(f"CREATE TABLE {table} ({ddl})")
    for statement in INDEXES:
        op.execute(statement)
    op.execute("ALTER TABLE invoices ADD COLUMN IF NOT EXISTS refund_hold_until TIMESTAMPTZ")
    op.execute("ALTER TABLE invoices ADD COLUMN IF NOT EXISTS refund_hold_reminded_at TIMESTAMPTZ")
    op.execute(
        "ALTER TABLE transfers ADD COLUMN IF NOT EXISTS gas_payer_custody_wallet_id UUID "
        "REFERENCES custody_wallets(id) ON DELETE RESTRICT"
    )
    op.execute("ALTER TABLE sim_transfers ADD COLUMN IF NOT EXISTS fee_payer_address VARCHAR(128)")


def downgrade() -> None:
    bind = op.get_bind()
    quoted = ", ".join(f"'{v}'" for v in NEW_NOTIFICATION_TYPES)
    op.execute(f"DELETE FROM notifications WHERE notification_type::text IN ({quoted})")
    op.execute("ALTER TYPE notification_type RENAME TO notification_type_old")
    kept = [
        row[0]
        # Read from the catalog (see 0023): a cast would reuse a cached plan.
        for row in bind.execute(
            sa.text(
                "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = 'notification_type_old' ORDER BY e.enumsortorder"
            )
        ).all()
        if row[0] not in NEW_NOTIFICATION_TYPES
    ]
    labels = ", ".join(f"'{v}'" for v in sorted(kept))
    op.execute(f"CREATE TYPE notification_type AS ENUM ({labels})")
    op.execute(
        "ALTER TABLE notifications ALTER COLUMN notification_type TYPE notification_type "
        "USING notification_type::text::notification_type"
    )
    op.execute("DROP TYPE notification_type_old")

    op.execute("ALTER TABLE sim_transfers DROP COLUMN IF EXISTS fee_payer_address")
    op.execute("ALTER TABLE transfers DROP COLUMN IF EXISTS gas_payer_custody_wallet_id")
    op.execute("ALTER TABLE invoices DROP COLUMN IF EXISTS refund_hold_reminded_at")
    op.execute("ALTER TABLE invoices DROP COLUMN IF EXISTS refund_hold_until")
    for table in reversed(list(TABLES)):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    for name in ENUMS:
        op.execute(f"DROP TYPE IF EXISTS {name}")
