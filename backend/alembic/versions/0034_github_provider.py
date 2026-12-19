"""GITHUB auth provider

Revision ID: 0034_github_provider
Revises: 0033_arc_gas_units
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0034_github_provider"
down_revision: str | None = "0033_arc_gas_units"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TYPE auth_provider_type ADD VALUE IF NOT EXISTS 'GITHUB'")


def downgrade() -> None:
    op.execute("DELETE FROM user_auth_providers WHERE provider::text = 'GITHUB'")
    op.execute("ALTER TYPE auth_provider_type RENAME TO auth_provider_type_old")
    op.execute(
        "CREATE TYPE auth_provider_type AS ENUM ('GOOGLE', 'FACEBOOK', 'EMAIL', 'PASSWORD')"
    )
    op.execute(
        "ALTER TABLE user_auth_providers ALTER COLUMN provider TYPE auth_provider_type "
        "USING provider::text::auth_provider_type"
    )
    op.execute("DROP TYPE auth_provider_type_old")
