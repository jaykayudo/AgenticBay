"""chain core: managed keys, custody layer, platform and escrow wallets, payout
addresses, simulated chain state (Phase 6)

- new: managed_keys; custody_wallets + circle_/stellar_/simulated_custody_wallets;
  platform_wallets; agent_payout_addresses + payout_readiness_checks;
  sim_balances, sim_transfers
- escrow_wallets is rebuilt on the custody layer (A1: old Circle rows are not
  migrated; bootstrap new pools with `app.cli wallets bootstrap-escrow`)
- dropped: users.circle_wallet_id/wallet_address, agents.circle_wallet_id/wallet_address

Amounts are NUMERIC(78,0) base units (D-07). 0001 builds tables from the current
models, so every step checks first.

Revision ID: 0021_chain_core
Revises: 0020_review_authoring
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021_chain_core"
down_revision: str | None = "0020_review_authoring"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ENUMS = {
    "chain": ("ARC", "SOLANA", "STELLAR"),
    "provider_kind": ("CIRCLE", "STELLAR_LOCAL", "SIMULATED"),
    "key_algorithm": ("ED25519", "SECP256K1"),
    "custody_wallet_status": ("ACTIVE", "FROZEN", "RETIRED"),
    "platform_wallet_purpose": ("FEES", "GAS"),
    "readiness_status": ("READY", "NOT_READY"),
    "transfer_state": ("PENDING", "CONFIRMED", "FAILED"),
    "escrow_kind": ("POOLED_ADDRESS", "SHARED_ACCOUNT"),
}
ESCROW_STATUSES = ("AVAILABLE", "LOCKED", "COOLDOWN", "MAINTENANCE", "RETIRED")

TABLES = {
    "managed_keys": """
        id UUID PRIMARY KEY,
        purpose VARCHAR(64) NOT NULL,
        algorithm key_algorithm NOT NULL,
        public_key TEXT NOT NULL,
        encrypted_secret TEXT NOT NULL,
        key_version INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        rotated_at TIMESTAMPTZ
    """,
    "custody_wallets": """
        id UUID PRIMARY KEY,
        chain chain NOT NULL,
        provider provider_kind NOT NULL,
        address VARCHAR(128) NOT NULL,
        label VARCHAR(120) NOT NULL DEFAULT '',
        status custody_wallet_status NOT NULL DEFAULT 'ACTIVE',
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_custody_wallets_chain_address UNIQUE (chain, address)
    """,
    "circle_custody_wallets": """
        custody_wallet_id UUID PRIMARY KEY REFERENCES custody_wallets(id) ON DELETE CASCADE,
        circle_wallet_id VARCHAR(255) NOT NULL UNIQUE,
        circle_wallet_set_id VARCHAR(255) NOT NULL
    """,
    "stellar_custody_wallets": """
        custody_wallet_id UUID PRIMARY KEY REFERENCES custody_wallets(id) ON DELETE CASCADE,
        key_ref UUID NOT NULL REFERENCES managed_keys(id),
        trustlines JSONB NOT NULL DEFAULT '{}'::jsonb
    """,
    "simulated_custody_wallets": """
        custody_wallet_id UUID PRIMARY KEY REFERENCES custody_wallets(id) ON DELETE CASCADE,
        key_ref UUID NOT NULL REFERENCES managed_keys(id)
    """,
    "escrow_wallets": """
        id UUID PRIMARY KEY,
        custody_wallet_id UUID NOT NULL UNIQUE REFERENCES custody_wallets(id),
        escrow_kind escrow_kind NOT NULL,
        status escrow_wallet_status NOT NULL DEFAULT 'AVAILABLE',
        locked_invoice_id UUID,
        locked_at TIMESTAMPTZ,
        cooldown_until TIMESTAMPTZ,
        times_used INTEGER NOT NULL DEFAULT 0,
        next_muxed_id BIGINT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    """,
    "platform_wallets": """
        id UUID PRIMARY KEY,
        custody_wallet_id UUID NOT NULL UNIQUE REFERENCES custody_wallets(id),
        purpose platform_wallet_purpose NOT NULL,
        chain chain NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_platform_wallets_purpose_chain UNIQUE (purpose, chain)
    """,
    "agent_payout_addresses": """
        id UUID PRIMARY KEY,
        agent_id UUID NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
        chain chain NOT NULL,
        token VARCHAR(16) NOT NULL,
        address VARCHAR(128) NOT NULL,
        readiness_status readiness_status NOT NULL DEFAULT 'NOT_READY',
        readiness_checked_at TIMESTAMPTZ,
        readiness_detail TEXT NOT NULL DEFAULT '',
        generated_in_browser BOOLEAN NOT NULL DEFAULT false,
        created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        replaced_at TIMESTAMPTZ
    """,
    "payout_readiness_checks": """
        id UUID PRIMARY KEY,
        payout_address_id UUID NOT NULL REFERENCES agent_payout_addresses(id) ON DELETE CASCADE,
        status readiness_status NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        checked_at TIMESTAMPTZ NOT NULL DEFAULT now()
    """,
    "sim_balances": """
        chain chain NOT NULL,
        address VARCHAR(128) NOT NULL,
        token VARCHAR(16) NOT NULL,
        balance_base NUMERIC(78, 0) NOT NULL DEFAULT 0,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (chain, address, token)
    """,
    "sim_transfers": """
        id UUID PRIMARY KEY,
        chain chain NOT NULL,
        from_address VARCHAR(128) NOT NULL,
        to_address VARCHAR(128) NOT NULL,
        to_ref VARCHAR(64) NOT NULL DEFAULT '',
        token VARCHAR(16) NOT NULL,
        amount_base NUMERIC(78, 0) NOT NULL,
        status transfer_state NOT NULL DEFAULT 'PENDING',
        tx_hash VARCHAR(128) NOT NULL UNIQUE,
        external BOOLEAN NOT NULL DEFAULT false,
        idempotency_key VARCHAR(200) UNIQUE,
        signature TEXT,
        failure_reason TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        confirmed_at TIMESTAMPTZ
    """,
}
INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_escrow_wallets_status ON escrow_wallets (status)",
    "CREATE INDEX IF NOT EXISTS ix_escrow_wallets_locked_invoice_id ON escrow_wallets (locked_invoice_id)",
    "CREATE INDEX IF NOT EXISTS ix_agent_payout_addresses_agent_id ON agent_payout_addresses (agent_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_payout_addresses_active "
    "ON agent_payout_addresses (agent_id, chain, token) WHERE replaced_at IS NULL",
    "CREATE INDEX IF NOT EXISTS ix_payout_readiness_checks_payout_address_id "
    "ON payout_readiness_checks (payout_address_id)",
    "CREATE INDEX IF NOT EXISTS ix_sim_transfers_to_address ON sim_transfers (to_address)",
    "CREATE INDEX IF NOT EXISTS ix_sim_transfers_status_created ON sim_transfers (status, created_at)",
]


def _enum(name: str, values: Sequence[str]) -> None:
    labels = ", ".join(f"'{v}'" for v in values)
    op.execute(
        f"DO $$ BEGIN CREATE TYPE {name} AS ENUM ({labels}); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    op.execute("ALTER TYPE notification_type ADD VALUE IF NOT EXISTS 'AGENT_ACTION_REQUIRED'")
    for name, values in ENUMS.items():
        _enum(name, values)

    # The old Circle escrow table goes (A1); invoices lose their link to it.
    op.execute("ALTER TABLE invoices DROP CONSTRAINT IF EXISTS invoices_escrow_wallet_id_fkey")
    op.execute("ALTER TABLE invoices DROP CONSTRAINT IF EXISTS fk_invoices_escrow_wallet_id")
    if "circle_wallet_id" in _columns("escrow_wallets"):
        op.execute("UPDATE invoices SET escrow_wallet_id = NULL")
        op.execute("DROP TABLE escrow_wallets")
        op.execute("DROP TYPE IF EXISTS escrow_wallet_status")
    _enum("escrow_wallet_status", ESCROW_STATUSES)

    inspector = sa.inspect(op.get_bind())
    for table, ddl in TABLES.items():
        if not inspector.has_table(table):
            op.execute(f"CREATE TABLE {table} ({ddl})")
    for statement in INDEXES:
        op.execute(statement)
    if "escrow_wallet_id" in _columns("invoices"):  # not on a fresh database (0001, Phase 7)
        op.execute(
            "ALTER TABLE invoices ADD CONSTRAINT fk_invoices_escrow_wallet_id "
            "FOREIGN KEY (escrow_wallet_id) REFERENCES escrow_wallets(id) ON DELETE SET NULL"
        )

    for table in ("users", "agents"):
        op.execute(f"DROP INDEX IF EXISTS ix_{table}_wallet_address")
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS wallet_address")
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS circle_wallet_id")


def downgrade() -> None:
    bind = op.get_bind()
    op.execute("DELETE FROM notifications WHERE notification_type::text = 'AGENT_ACTION_REQUIRED'")
    op.execute("ALTER TYPE notification_type RENAME TO notification_type_old")
    values = [
        row[0]
        for row in bind.execute(
            sa.text(
                "SELECT unnest(enum_range(NULL::notification_type_old))::text "
                "EXCEPT SELECT 'AGENT_ACTION_REQUIRED'"
            )
        ).all()
    ]
    labels = ", ".join(f"'{v}'" for v in sorted(values))
    op.execute(f"CREATE TYPE notification_type AS ENUM ({labels})")
    op.execute(
        "ALTER TABLE notifications ALTER COLUMN notification_type TYPE notification_type "
        "USING notification_type::text::notification_type"
    )
    op.execute("DROP TYPE notification_type_old")

    for table in ("users", "agents"):
        op.execute(f"ALTER TABLE {table} ADD COLUMN circle_wallet_id VARCHAR(255)")
        op.execute(f"ALTER TABLE {table} ADD COLUMN wallet_address VARCHAR(255)")
        op.execute(f"CREATE UNIQUE INDEX ix_{table}_wallet_address ON {table} (wallet_address)")

    op.execute("ALTER TABLE invoices DROP CONSTRAINT IF EXISTS fk_invoices_escrow_wallet_id")
    op.execute("UPDATE invoices SET escrow_wallet_id = NULL")
    for table in reversed(list(TABLES)):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP TYPE IF EXISTS escrow_wallet_status")
    for name in ENUMS:
        op.execute(f"DROP TYPE IF EXISTS {name}")

    op.execute("CREATE TYPE escrow_wallet_status AS ENUM ('AVAILABLE', 'LOCKED', 'MAINTENANCE')")
    op.execute(
        """
        CREATE TABLE escrow_wallets (
            id UUID PRIMARY KEY,
            circle_wallet_id VARCHAR(255) NOT NULL UNIQUE,
            circle_wallet_set_id VARCHAR(255),
            wallet_address VARCHAR(255) NOT NULL UNIQUE,
            blockchain VARCHAR(50) NOT NULL,
            status escrow_wallet_status NOT NULL,
            locked_invoice_id UUID,
            current_balance NUMERIC(18, 6) NOT NULL,
            last_balance_check_at TIMESTAMPTZ,
            total_lifetime_volume NUMERIC(18, 6) NOT NULL,
            times_used INTEGER NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX ix_escrow_wallets_status ON escrow_wallets (status)")
    op.execute(
        "CREATE INDEX ix_escrow_wallets_locked_invoice_id ON escrow_wallets (locked_invoice_id)"
    )
    op.execute(
        "ALTER TABLE invoices ADD CONSTRAINT invoices_escrow_wallet_id_fkey "
        "FOREIGN KEY (escrow_wallet_id) REFERENCES escrow_wallets(id) ON DELETE SET NULL"
    )
