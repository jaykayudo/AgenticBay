"""ledger, invoices with items, network fees, chain deposits, indexer cursors (Phase 7)

- new: ledger_accounts, ledger_transactions, ledger_entries (+ triggers: entries
  sum to zero per transaction, deferred; every entry's account has the
  transaction's chain and token; an invoice's transactions use its chain and token)
- invoices rebuilt (A1: old rows are not kept): chain, token, base-unit amounts,
  no unique job_id; plus invoice_items and invoice_deposit_targets
- new: network_fees, network_fee_history, chain_deposits, simulated_deposit_details,
  indexer_cursors
- agent_actions gain pricing and accepted_payment (capabilities v2)
- FKs: escrow_wallets.locked_invoice_id and disputes.invoice_id → invoices
- wallet_transactions dropped (its backfill into the ledger is a no-op under A1)
- notification types INVOICE_PARTIALLY_PAID, INVOICE_EXPIRED

0001 builds tables from the current models, so every step checks first.

Revision ID: 0022_ledger_invoices_deposits
Revises: 0021_chain_core
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022_ledger_invoices_deposits"
down_revision: str | None = "0021_chain_core"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_NOTIFICATION_TYPES = ("INVOICE_PARTIALLY_PAID", "INVOICE_EXPIRED")

ENUMS = {
    "invoice_status": (
        "PENDING",
        "PARTIALLY_PAID",
        "PAID",
        "EXPIRED",
        "CANCELLED",
        "RELEASING",
        "DISBURSED",
        "REFUNDING",
        "REFUND_HELD",
        "REFUND_UNCLAIMED",
        "REFUNDED",
    ),
    "invoice_item_kind": ("SERVICE_FEE", "PRINCIPAL"),
    "release_policy": ("ON_ACCEPTANCE", "ON_DEPOSIT"),
    "refund_address_source": ("PLATFORM_WALLET", "CONNECTED", "CONFIRMED"),
    "payer_kind": ("PLATFORM_WALLET", "CONNECTED", "MANUAL"),
    "ledger_account_kind": ("CUSTODIAL", "EXTERNAL", "NETWORK"),
    "ledger_tx_status": ("PENDING", "SUBMITTED", "CONFIRMED", "FAILED", "REVERSED"),
    "ledger_direction": ("INBOUND", "OUTBOUND", "INTERNAL"),
    "ledger_tx_type": (
        "INVOICE_PAYMENT",
        "UNMATCHED_DEPOSIT",
        "DEPOSIT",
        "WITHDRAWAL",
        "GAS",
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
        "ADJUSTMENT",
    ),
    "deposit_source": ("WEBHOOK", "STREAM", "SWEEP", "SIMULATED"),
    "deposit_confirmation": ("SEEN", "FINAL"),
    "deposit_match_status": ("UNMATCHED", "MATCHED", "LATE", "EXCESS", "ORPHAN", "TOPUP"),
}

AMOUNT = "NUMERIC(78, 0)"

TABLES = {
    "invoices": f"""
        id UUID PRIMARY KEY,
        job_id UUID NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        agent_id UUID NOT NULL REFERENCES agents(id) ON DELETE RESTRICT,
        chain chain NOT NULL,
        token VARCHAR(16) NOT NULL,
        status invoice_status NOT NULL,
        action VARCHAR(100),
        description TEXT,
        breakdown JSONB,
        total_base {AMOUNT} NOT NULL,
        received_base {AMOUNT} NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL,
        detected_at TIMESTAMPTZ,
        paid_at TIMESTAMPTZ,
        expired_at TIMESTAMPTZ,
        cancelled_at TIMESTAMPTZ,
        replaced_by_id UUID REFERENCES invoices(id) ON DELETE SET NULL,
        refund_address VARCHAR(128),
        refund_address_source refund_address_source,
        payer_kind payer_kind,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    """,
    "invoice_items": f"""
        id UUID PRIMARY KEY,
        invoice_id UUID NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
        kind invoice_item_kind NOT NULL,
        amount_base {AMOUNT} NOT NULL,
        fee_rate_bps INTEGER NOT NULL,
        platform_fee_base {AMOUNT} NOT NULL,
        network_fee_base {AMOUNT} NOT NULL,
        release_policy release_policy NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    """,
    "invoice_deposit_targets": """
        id UUID PRIMARY KEY,
        invoice_id UUID NOT NULL UNIQUE REFERENCES invoices(id) ON DELETE CASCADE,
        escrow_wallet_id UUID NOT NULL REFERENCES escrow_wallets(id) ON DELETE RESTRICT,
        address VARCHAR(128) NOT NULL,
        to_ref VARCHAR(64),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    """,
    "network_fees": f"""
        id UUID PRIMARY KEY,
        chain chain NOT NULL,
        token VARCHAR(16) NOT NULL,
        amount_base {AMOUNT} NOT NULL,
        is_active BOOLEAN NOT NULL DEFAULT true,
        updated_by UUID REFERENCES admin_users(id) ON DELETE SET NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_network_fees_chain_token UNIQUE (chain, token)
    """,
    "network_fee_history": f"""
        id UUID PRIMARY KEY,
        network_fee_id UUID NOT NULL REFERENCES network_fees(id) ON DELETE CASCADE,
        old_amount_base {AMOUNT},
        new_amount_base {AMOUNT},
        changed_by UUID REFERENCES admin_users(id) ON DELETE SET NULL,
        changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        reason TEXT
    """,
    "chain_deposits": f"""
        id UUID PRIMARY KEY,
        chain chain NOT NULL,
        token VARCHAR(16) NOT NULL,
        tx_hash VARCHAR(200) NOT NULL,
        event_index INTEGER NOT NULL DEFAULT 0,
        to_address VARCHAR(128) NOT NULL,
        to_ref VARCHAR(64),
        from_address VARCHAR(128) NOT NULL,
        amount_base {AMOUNT} NOT NULL,
        block_time TIMESTAMPTZ NOT NULL,
        observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        source deposit_source NOT NULL,
        confirmation deposit_confirmation NOT NULL,
        invoice_id UUID REFERENCES invoices(id) ON DELETE RESTRICT,
        custody_wallet_id UUID REFERENCES custody_wallets(id) ON DELETE RESTRICT,
        match_status deposit_match_status NOT NULL,
        matched_at TIMESTAMPTZ,
        resolved_at TIMESTAMPTZ,
        resolved_by UUID REFERENCES admin_users(id) ON DELETE SET NULL,
        resolution_note TEXT,
        CONSTRAINT uq_chain_deposits_event UNIQUE (chain, tx_hash, event_index)
    """,
    "simulated_deposit_details": """
        deposit_id UUID PRIMARY KEY REFERENCES chain_deposits(id) ON DELETE CASCADE,
        sim_transfer_id UUID,
        created_by UUID,
        scenario VARCHAR(64)
    """,
    "indexer_cursors": """
        indexer VARCHAR(64) NOT NULL,
        stream_key VARCHAR(200) NOT NULL,
        cursor TEXT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (indexer, stream_key)
    """,
    "ledger_accounts": f"""
        id UUID PRIMARY KEY,
        chain chain NOT NULL,
        token VARCHAR(16) NOT NULL,
        address VARCHAR(128) NOT NULL,
        sub_ref VARCHAR(80) NOT NULL DEFAULT '',
        kind ledger_account_kind NOT NULL,
        custody_wallet_id UUID REFERENCES custody_wallets(id) ON DELETE RESTRICT,
        user_id UUID REFERENCES users(id) ON DELETE SET NULL,
        agent_id UUID REFERENCES agents(id) ON DELETE SET NULL,
        invoice_id UUID REFERENCES invoices(id) ON DELETE RESTRICT,
        balance_base {AMOUNT} NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_ledger_accounts_key UNIQUE (chain, token, address, sub_ref)
    """,
    "ledger_transactions": """
        id UUID PRIMARY KEY,
        type ledger_tx_type NOT NULL,
        chain chain NOT NULL,
        token VARCHAR(16) NOT NULL,
        status ledger_tx_status NOT NULL,
        direction_hint ledger_direction NOT NULL,
        invoice_id UUID REFERENCES invoices(id) ON DELETE RESTRICT,
        job_id UUID REFERENCES jobs(id) ON DELETE SET NULL,
        transfer_id UUID,
        deposit_id UUID REFERENCES chain_deposits(id) ON DELETE RESTRICT,
        idempotency_key VARCHAR(200) NOT NULL UNIQUE,
        provider_ref VARCHAR(200),
        tx_hash VARCHAR(200),
        event_index INTEGER,
        explorer_url VARCHAR(500),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        confirmed_at TIMESTAMPTZ,
        metadata JSONB NOT NULL DEFAULT '{}'::jsonb
    """,
    "ledger_entries": f"""
        id UUID PRIMARY KEY,
        transaction_id UUID NOT NULL REFERENCES ledger_transactions(id) ON DELETE RESTRICT,
        account_id UUID NOT NULL REFERENCES ledger_accounts(id) ON DELETE RESTRICT,
        amount_base {AMOUNT} NOT NULL
    """,
}

INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_invoices_job_id ON invoices (job_id)",
    "CREATE INDEX IF NOT EXISTS ix_invoices_session_id ON invoices (session_id)",
    "CREATE INDEX IF NOT EXISTS ix_invoices_user_id ON invoices (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_invoices_agent_id ON invoices (agent_id)",
    "CREATE INDEX IF NOT EXISTS ix_invoices_status ON invoices (status)",
    "CREATE INDEX IF NOT EXISTS ix_invoices_status_expires_at ON invoices (status, expires_at)",
    "CREATE INDEX IF NOT EXISTS ix_invoice_items_invoice_id ON invoice_items (invoice_id)",
    "CREATE INDEX IF NOT EXISTS ix_invoice_deposit_targets_escrow_wallet_id "
    "ON invoice_deposit_targets (escrow_wallet_id)",
    "CREATE INDEX IF NOT EXISTS ix_invoice_deposit_targets_address "
    "ON invoice_deposit_targets (address, to_ref)",
    "CREATE INDEX IF NOT EXISTS ix_network_fee_history_network_fee_id "
    "ON network_fee_history (network_fee_id)",
    "CREATE INDEX IF NOT EXISTS ix_chain_deposits_target ON chain_deposits (chain, to_address, to_ref)",
    "CREATE INDEX IF NOT EXISTS ix_chain_deposits_match ON chain_deposits (match_status, confirmation)",
    "CREATE INDEX IF NOT EXISTS ix_chain_deposits_invoice_id ON chain_deposits (invoice_id)",
    "CREATE INDEX IF NOT EXISTS ix_ledger_accounts_invoice_id ON ledger_accounts (invoice_id)",
    "CREATE INDEX IF NOT EXISTS ix_ledger_transactions_type ON ledger_transactions (type)",
    "CREATE INDEX IF NOT EXISTS ix_ledger_transactions_status ON ledger_transactions (status)",
    "CREATE INDEX IF NOT EXISTS ix_ledger_transactions_invoice_id ON ledger_transactions (invoice_id)",
    "CREATE INDEX IF NOT EXISTS ix_ledger_transactions_deposit_id ON ledger_transactions (deposit_id)",
    "CREATE INDEX IF NOT EXISTS ix_ledger_transactions_tx_hash ON ledger_transactions (tx_hash)",
    "CREATE INDEX IF NOT EXISTS ix_ledger_entries_transaction_id ON ledger_entries (transaction_id)",
    "CREATE INDEX IF NOT EXISTS ix_ledger_entries_account_id ON ledger_entries (account_id)",
]

TRIGGERS = [
    # Entries of one transaction sum to zero, checked at commit (deferred).
    """
    CREATE OR REPLACE FUNCTION ledger_check_balanced() RETURNS trigger AS $$
    DECLARE
        tx UUID;
        total NUMERIC;
    BEGIN
        IF TG_OP = 'DELETE' THEN tx := OLD.transaction_id; ELSE tx := NEW.transaction_id; END IF;
        SELECT COALESCE(SUM(amount_base), 0) INTO total
          FROM ledger_entries WHERE transaction_id = tx;
        IF total <> 0 THEN
            RAISE EXCEPTION 'ledger transaction % is unbalanced (entries sum to %)', tx, total;
        END IF;
        RETURN NULL;
    END $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS ledger_entries_balanced ON ledger_entries",
    """
    CREATE CONSTRAINT TRIGGER ledger_entries_balanced
        AFTER INSERT OR UPDATE OR DELETE ON ledger_entries
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION ledger_check_balanced()
    """,
    # Every entry's account is on the transaction's chain and token.
    """
    CREATE OR REPLACE FUNCTION ledger_check_entry_chain() RETURNS trigger AS $$
    DECLARE
        a_chain TEXT; a_token TEXT; t_chain TEXT; t_token TEXT;
    BEGIN
        SELECT chain::text, token INTO a_chain, a_token
          FROM ledger_accounts WHERE id = NEW.account_id;
        SELECT chain::text, token INTO t_chain, t_token
          FROM ledger_transactions WHERE id = NEW.transaction_id;
        IF a_chain IS DISTINCT FROM t_chain OR a_token IS DISTINCT FROM t_token THEN
            RAISE EXCEPTION 'ledger entry on %/% in a %/% transaction',
                a_chain, a_token, t_chain, t_token;
        END IF;
        RETURN NEW;
    END $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS ledger_entries_same_chain ON ledger_entries",
    """
    CREATE TRIGGER ledger_entries_same_chain
        BEFORE INSERT OR UPDATE ON ledger_entries
        FOR EACH ROW EXECUTE FUNCTION ledger_check_entry_chain()
    """,
    # A transaction about an invoice uses the invoice's chain and token.
    """
    CREATE OR REPLACE FUNCTION ledger_check_invoice_chain() RETURNS trigger AS $$
    DECLARE
        i_chain TEXT; i_token TEXT;
    BEGIN
        IF NEW.invoice_id IS NULL THEN RETURN NEW; END IF;
        SELECT chain::text, token INTO i_chain, i_token FROM invoices WHERE id = NEW.invoice_id;
        IF i_chain IS DISTINCT FROM NEW.chain::text OR i_token IS DISTINCT FROM NEW.token THEN
            RAISE EXCEPTION 'ledger transaction on %/% for an invoice on %/%',
                NEW.chain, NEW.token, i_chain, i_token;
        END IF;
        RETURN NEW;
    END $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS ledger_transactions_invoice_chain ON ledger_transactions",
    """
    CREATE TRIGGER ledger_transactions_invoice_chain
        BEFORE INSERT OR UPDATE ON ledger_transactions
        FOR EACH ROW EXECUTE FUNCTION ledger_check_invoice_chain()
    """,
]

# The pre-Phase-7 shapes, for downgrade.
OLD_INVOICES = """
    id UUID PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    job_id UUID NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    payer_user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    service_agent_id UUID NOT NULL REFERENCES agents(id) ON DELETE RESTRICT,
    escrow_wallet_id UUID,
    amount NUMERIC(18, 6) NOT NULL,
    marketplace_fee NUMERIC(18, 6) NOT NULL,
    agent_payout NUMERIC(18, 6) NOT NULL,
    currency VARCHAR(10) NOT NULL,
    description TEXT,
    status invoice_status NOT NULL,
    payer_wallet_address VARCHAR(255),
    payee_wallet_address VARCHAR(255),
    marketplace_wallet_address VARCHAR(255),
    expires_at TIMESTAMPTZ,
    paid_at TIMESTAMPTZ,
    disbursed_at TIMESTAMPTZ,
    refunded_at TIMESTAMPTZ,
    payment_transaction_id VARCHAR(255),
    payment_tx_hash VARCHAR(255),
    payment_tx_url VARCHAR(500),
    agent_disbursement_tx_id VARCHAR(255),
    agent_disbursement_tx_hash VARCHAR(255),
    fee_disbursement_tx_id VARCHAR(255),
    fee_disbursement_tx_hash VARCHAR(255),
    refund_tx_id VARCHAR(255),
    refund_tx_hash VARCHAR(255),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
"""
OLD_INVOICE_STATUSES = (
    "PENDING",
    "PAYMENT_CHECKING",
    "PENDING_RELEASE",
    "DISBURSING",
    "DISBURSED",
    "REFUNDED",
    "EXPIRED",
    "FAILED",
)
OLD_WALLET_TRANSACTIONS = """
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    transaction_type transaction_type NOT NULL,
    amount NUMERIC(18, 6) NOT NULL,
    currency VARCHAR(10) NOT NULL,
    status transaction_status NOT NULL,
    circle_transfer_id VARCHAR(255),
    onchain_tx_hash VARCHAR(255),
    from_address VARCHAR(255),
    to_address VARCHAR(255),
    description TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
"""


def _enum(name: str, values: Sequence[str]) -> None:
    labels = ", ".join(f"'{v}'" for v in values)
    op.execute(
        f"DO $$ BEGIN CREATE TYPE {name} AS ENUM ({labels}); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return set()
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    for value in NEW_NOTIFICATION_TYPES:
        op.execute(f"ALTER TYPE notification_type ADD VALUE IF NOT EXISTS '{value}'")

    # The old invoices table goes (A1); constraints pointing at it go with it.
    if "amount" in _columns("invoices"):
        op.execute("DROP TABLE invoices CASCADE")
        op.execute("DROP TYPE IF EXISTS invoice_status")
    for name, values in ENUMS.items():
        _enum(name, values)

    inspector = sa.inspect(op.get_bind())
    for table, ddl in TABLES.items():
        if not inspector.has_table(table):
            op.execute(f"CREATE TABLE {table} ({ddl})")
    for statement in INDEXES:
        op.execute(statement)

    op.execute("ALTER TABLE sim_transfers ADD COLUMN IF NOT EXISTS created_by UUID")
    op.execute("ALTER TABLE sim_transfers ADD COLUMN IF NOT EXISTS scenario VARCHAR(64)")
    op.execute("ALTER TABLE agent_actions ADD COLUMN IF NOT EXISTS pricing JSONB")
    op.execute(
        "ALTER TABLE agent_actions ADD COLUMN IF NOT EXISTS accepted_payment JSONB "
        "NOT NULL DEFAULT '[]'::jsonb"
    )

    for table, column, name in (
        ("escrow_wallets", "locked_invoice_id", "fk_escrow_wallets_locked_invoice_id"),
        ("disputes", "invoice_id", "fk_disputes_invoice_id"),
    ):
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
        op.execute(
            f"UPDATE {table} SET {column} = NULL WHERE {column} IS NOT NULL "
            f"AND {column} NOT IN (SELECT id FROM invoices)"
        )
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({column}) "
            "REFERENCES invoices(id) ON DELETE SET NULL"
        )

    for statement in TRIGGERS:
        op.execute(statement)

    # wallet_transactions: nothing to backfill under A1 (no money moved through it).
    op.execute("DROP TABLE IF EXISTS wallet_transactions")
    op.execute("DROP TYPE IF EXISTS transaction_type")
    op.execute("DROP TYPE IF EXISTS transaction_status")


def _drop_notification_types(values: Sequence[str]) -> None:
    bind = op.get_bind()
    quoted = ", ".join(f"'{v}'" for v in values)
    op.execute(f"DELETE FROM notifications WHERE notification_type::text IN ({quoted})")
    op.execute("ALTER TYPE notification_type RENAME TO notification_type_old")
    kept = [
        row[0]
        for row in bind.execute(
            sa.text("SELECT unnest(enum_range(NULL::notification_type_old))::text")
        ).all()
        if row[0] not in values
    ]
    labels = ", ".join(f"'{v}'" for v in sorted(kept))
    op.execute(f"CREATE TYPE notification_type AS ENUM ({labels})")
    op.execute(
        "ALTER TABLE notifications ALTER COLUMN notification_type TYPE notification_type "
        "USING notification_type::text::notification_type"
    )
    op.execute("DROP TYPE notification_type_old")


def downgrade() -> None:
    _drop_notification_types(NEW_NOTIFICATION_TYPES)

    op.execute("DROP TRIGGER IF EXISTS ledger_entries_balanced ON ledger_entries")
    op.execute("DROP TRIGGER IF EXISTS ledger_entries_same_chain ON ledger_entries")
    op.execute("DROP TRIGGER IF EXISTS ledger_transactions_invoice_chain ON ledger_transactions")
    for function in ("ledger_check_balanced", "ledger_check_entry_chain", "ledger_check_invoice_chain"):
        op.execute(f"DROP FUNCTION IF EXISTS {function}()")

    op.execute("ALTER TABLE escrow_wallets DROP CONSTRAINT IF EXISTS fk_escrow_wallets_locked_invoice_id")
    op.execute("ALTER TABLE disputes DROP CONSTRAINT IF EXISTS fk_disputes_invoice_id")
    op.execute("UPDATE escrow_wallets SET locked_invoice_id = NULL")
    op.execute("UPDATE disputes SET invoice_id = NULL")
    op.execute("ALTER TABLE sim_transfers DROP COLUMN IF EXISTS scenario")
    op.execute("ALTER TABLE sim_transfers DROP COLUMN IF EXISTS created_by")
    op.execute("ALTER TABLE agent_actions DROP COLUMN IF EXISTS accepted_payment")
    op.execute("ALTER TABLE agent_actions DROP COLUMN IF EXISTS pricing")

    for table in reversed(list(TABLES)):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
    for name in ENUMS:
        op.execute(f"DROP TYPE IF EXISTS {name}")

    _enum("invoice_status", OLD_INVOICE_STATUSES)
    op.execute(f"CREATE TABLE invoices ({OLD_INVOICES})")
    op.execute("CREATE INDEX ix_invoices_escrow_wallet_id ON invoices (escrow_wallet_id)")
    op.execute("CREATE UNIQUE INDEX ix_invoices_job_id ON invoices (job_id)")
    op.execute("CREATE INDEX ix_invoices_payer_user_id ON invoices (payer_user_id)")
    op.execute("CREATE INDEX ix_invoices_service_agent_id ON invoices (service_agent_id)")
    op.execute("CREATE INDEX ix_invoices_session_id ON invoices (session_id)")
    op.execute("CREATE INDEX ix_invoices_status ON invoices (status)")
    op.execute(
        "ALTER TABLE invoices ADD CONSTRAINT fk_invoices_escrow_wallet_id "
        "FOREIGN KEY (escrow_wallet_id) REFERENCES escrow_wallets(id) ON DELETE SET NULL"
    )

    _enum("transaction_type", ("DEPOSIT", "WITHDRAWAL", "JOB_PAYMENT", "FEE", "REFUND", "EARNING"))
    _enum("transaction_status", ("INITIATED", "PENDING", "CONFIRMED", "FAILED", "REFUNDED"))
    op.execute(f"CREATE TABLE wallet_transactions ({OLD_WALLET_TRANSACTIONS})")
    op.execute("CREATE INDEX ix_wallet_transactions_user_id ON wallet_transactions (user_id)")
    op.execute(
        "CREATE INDEX ix_wallet_transactions_circle_transfer_id "
        "ON wallet_transactions (circle_transfer_id)"
    )
    op.execute(
        "CREATE INDEX ix_wallet_transactions_onchain_tx_hash ON wallet_transactions (onchain_tx_hash)"
    )
