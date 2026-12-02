"""API keys for the external API (Phase 17)

- api_keys.permissions → scopes, mapped to the Phase 17 scopes
- api_keys: network_mode, spend_limit_per_job, spend_limit_per_day, allowed_chains,
  ip_allowlist
- transfers.api_key_id: the key that asked for a payment (its spend limits count it)

0001 builds tables from the current models, so every step checks first.

Revision ID: 0032_external_api_keys
Revises: 0031_owner_dashboard
Create Date: 2026-12-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0032_external_api_keys"
down_revision: str | None = "0031_owner_dashboard"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Old permission → new scope (the same table as LEGACY_PERMISSION_SCOPES)
MAPPING = {
    "search": "agents:read",
    "hire": "sessions:write",
    "read_history": "sessions:write",
    "pay": "payments:write",
    "check_balance": "wallets:read",
}
EMPTY = sa.text("'[]'::jsonb")


def _map_sql(source: str, mapping: dict[str, str]) -> str:
    """SQL turning a JSONB array of names in `source` into the mapped, de-duplicated array."""
    cases = " ".join(f"WHEN '{old}' THEN '{new}'" for old, new in mapping.items())
    return (
        f"COALESCE((SELECT jsonb_agg(DISTINCT CASE v {cases} ELSE v END) "
        f"FROM jsonb_array_elements_text({source}) AS v), '[]'::jsonb)"
    )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {c["name"] for c in inspector.get_columns("api_keys")}
    if "permissions" in columns and "scopes" not in columns:
        op.alter_column("api_keys", "permissions", new_column_name="scopes")
        op.execute(f"UPDATE api_keys SET scopes = {_map_sql('scopes', MAPPING)}")
    for name, column in (
        ("network_mode", sa.Column("network_mode", sa.String(16), nullable=True)),
        ("spend_limit_per_job", sa.Column("spend_limit_per_job", sa.Numeric(20, 6))),
        ("spend_limit_per_day", sa.Column("spend_limit_per_day", sa.Numeric(20, 6))),
        (
            "allowed_chains",
            sa.Column("allowed_chains", postgresql.JSONB(), nullable=False, server_default=EMPTY),
        ),
        (
            "ip_allowlist",
            sa.Column("ip_allowlist", postgresql.JSONB(), nullable=False, server_default=EMPTY),
        ),
    ):
        if name not in columns:
            op.add_column("api_keys", column)

    transfer_columns = {c["name"] for c in inspector.get_columns("transfers")}
    if "api_key_id" not in transfer_columns:
        op.add_column(
            "transfers",
            sa.Column(
                "api_key_id",
                sa.Uuid(),
                sa.ForeignKey("api_keys.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
        op.create_index("ix_transfers_api_key_id", "transfers", ["api_key_id"])


def downgrade() -> None:
    op.drop_index("ix_transfers_api_key_id", table_name="transfers")
    op.drop_column("transfers", "api_key_id")
    for name in (
        "ip_allowlist",
        "allowed_chains",
        "spend_limit_per_day",
        "spend_limit_per_job",
        "network_mode",
    ):
        op.drop_column("api_keys", name)
    back = {
        "agents:read": "search",
        "sessions:write": "hire",
        "payments:write": "pay",
        "wallets:read": "check_balance",
    }
    op.execute(f"UPDATE api_keys SET scopes = {_map_sql('scopes', back)}")
    op.alter_column("api_keys", "scopes", new_column_name="permissions")
