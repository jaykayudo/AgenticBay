"""transfers, user platform wallets, polled balances, connected addresses (Phase 8)

- new: transfers (the settlement worker's queue), user_platform_wallets,
  custody_wallet_balances, user_connected_addresses
- ledger_transactions.transfer_id → transfers
- sim_transfers gain the gas the sender paid (fee_base, fee_token)
- notification types for wallets, withdrawals and payment confirmation

0001 builds tables from the current models, so every step checks first.

Revision ID: 0023_transfers_and_user_wallets
Revises: 0022_ledger_invoices_deposits
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023_transfers_and_user_wallets"
down_revision: str | None = "0022_ledger_invoices_deposits"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_NOTIFICATION_TYPES = (
    "WALLET_CREATED",
    "WALLET_ACTIVATED",
    "WITHDRAWAL_REQUESTED",
    "WITHDRAWAL_COMPLETED",
    "WITHDRAWAL_FAILED",
    "PAYMENT_NEEDS_CONFIRMATION",
)

ENUMS = {
    "transfer_kind": (
        "PAY_INVOICE",
        "WITHDRAWAL",
        "ESCROW_RELEASE",
        "PLATFORM_FEE",
        "REFUND",
        "NETWORK_FEE_SWEEP",
        "REFUND_UNCLAIMED",
        "REFUND_RESOLVED",
        "DISPUTE_RELEASE",
        "DISPUTE_REFUND",
        "FEE_WITHDRAWAL",
        "GAS_FUNDING",
        "PRINCIPAL_RELEASE",
        "TRUSTLINE",
    ),
    "transfer_status": (
        "PENDING",
        "SUBMITTING",
        "SUBMITTED",
        "CONFIRMED",
        "FAILED",
        "HELD",
        "CANCELLED",
    ),
    "activation_status": ("AWAITING_FUNDING", "ACTIVATING", "ACTIVE", "FROZEN"),
}

AMOUNT = "NUMERIC(78, 0)"

TABLES = {
    "transfers": f"""
        id UUID PRIMARY KEY,
        kind transfer_kind NOT NULL,
        chain chain NOT NULL,
        token VARCHAR(16) NOT NULL,
        from_custody_wallet_id UUID NOT NULL REFERENCES custody_wallets(id) ON DELETE RESTRICT,
        from_sub_ref VARCHAR(80) NOT NULL DEFAULT '',
        to_address VARCHAR(128) NOT NULL,
        to_ref VARCHAR(64),
        amount_base {AMOUNT} NOT NULL,
        network_fee_base {AMOUNT} NOT NULL DEFAULT 0,
        gas_base {AMOUNT},
        status transfer_status NOT NULL,
        hold_reason TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        generation INTEGER NOT NULL DEFAULT 0,
        next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        idempotency_key VARCHAR(200) NOT NULL UNIQUE,
        provider_ref VARCHAR(200),
        tx_hash VARCHAR(200),
        ledger_transaction_id UUID REFERENCES ledger_transactions(id) ON DELETE RESTRICT,
        invoice_id UUID REFERENCES invoices(id) ON DELETE RESTRICT,
        job_id UUID REFERENCES jobs(id) ON DELETE SET NULL,
        user_id UUID REFERENCES users(id) ON DELETE SET NULL,
        requested_by_admin_id UUID REFERENCES admin_users(id) ON DELETE SET NULL,
        approved_by_admin_id UUID REFERENCES admin_users(id) ON DELETE SET NULL,
        last_error TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        submitted_at TIMESTAMPTZ,
        confirmed_at TIMESTAMPTZ
    """,
    "user_platform_wallets": """
        id UUID PRIMARY KEY,
        user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        custody_wallet_id UUID NOT NULL UNIQUE REFERENCES custody_wallets(id) ON DELETE RESTRICT,
        chain chain NOT NULL,
        activation_status activation_status NOT NULL,
        activated_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_user_platform_wallets_chain UNIQUE (user_id, chain)
    """,
    "custody_wallet_balances": f"""
        custody_wallet_id UUID NOT NULL REFERENCES custody_wallets(id) ON DELETE CASCADE,
        token VARCHAR(16) NOT NULL,
        balance_base {AMOUNT} NOT NULL,
        polled_at TIMESTAMPTZ NOT NULL,
        block_ref VARCHAR(120),
        PRIMARY KEY (custody_wallet_id, token)
    """,
    "user_connected_addresses": """
        id UUID PRIMARY KEY,
        user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        chain chain NOT NULL,
        address VARCHAR(128) NOT NULL,
        verified_at TIMESTAMPTZ NOT NULL,
        last_used_at TIMESTAMPTZ,
        CONSTRAINT uq_user_connected_addresses UNIQUE (user_id, chain, address)
    """,
}

INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_transfers_status ON transfers (status)",
    "CREATE INDEX IF NOT EXISTS ix_transfers_status_next_attempt ON transfers (status, next_attempt_at)",
    "CREATE INDEX IF NOT EXISTS ix_transfers_source_status ON transfers (from_custody_wallet_id, status)",
    "CREATE INDEX IF NOT EXISTS ix_transfers_tx_hash ON transfers (tx_hash)",
    "CREATE INDEX IF NOT EXISTS ix_transfers_invoice_id ON transfers (invoice_id)",
    "CREATE INDEX IF NOT EXISTS ix_transfers_user_id ON transfers (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_user_platform_wallets_user_id ON user_platform_wallets (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_user_connected_addresses_user_id ON user_connected_addresses (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_ledger_transactions_transfer_id ON ledger_transactions (transfer_id)",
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
    for name, values in ENUMS.items():
        _enum(name, values)
    inspector = sa.inspect(op.get_bind())
    for table, ddl in TABLES.items():
        if not inspector.has_table(table):
            op.execute(f"CREATE TABLE {table} ({ddl})")
    for statement in INDEXES:
        op.execute(statement)
    op.execute(
        "ALTER TABLE ledger_transactions DROP CONSTRAINT IF EXISTS fk_ledger_transactions_transfer_id"
    )
    op.execute(
        "UPDATE ledger_transactions SET transfer_id = NULL WHERE transfer_id IS NOT NULL "
        "AND transfer_id NOT IN (SELECT id FROM transfers)"
    )
    op.execute(
        "ALTER TABLE ledger_transactions ADD CONSTRAINT fk_ledger_transactions_transfer_id "
        "FOREIGN KEY (transfer_id) REFERENCES transfers(id) ON DELETE RESTRICT"
    )
    op.execute(f"ALTER TABLE sim_transfers ADD COLUMN IF NOT EXISTS fee_base {AMOUNT}")
    op.execute("ALTER TABLE sim_transfers ADD COLUMN IF NOT EXISTS fee_token VARCHAR(16)")


def downgrade() -> None:
    bind = op.get_bind()
    quoted = ", ".join(f"'{v}'" for v in NEW_NOTIFICATION_TYPES)
    op.execute(f"DELETE FROM notifications WHERE notification_type::text IN ({quoted})")
    op.execute("ALTER TYPE notification_type RENAME TO notification_type_old")
    kept = [
        row[0]
        # Read from the catalog: a cast to the renamed type would reuse a cached plan
        # in the next migration's identical query and point at a dropped type.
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

    op.execute("ALTER TABLE sim_transfers DROP COLUMN IF EXISTS fee_token")
    op.execute("ALTER TABLE sim_transfers DROP COLUMN IF EXISTS fee_base")
    op.execute(
        "ALTER TABLE ledger_transactions DROP CONSTRAINT IF EXISTS fk_ledger_transactions_transfer_id"
    )
    op.execute("UPDATE ledger_transactions SET transfer_id = NULL")
    op.execute("DROP INDEX IF EXISTS ix_ledger_transactions_transfer_id")
    for table in reversed(list(TABLES)):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    for name in ENUMS:
        op.execute(f"DROP TYPE IF EXISTS {name}")
