"""PASSWORD auth provider and its password_hash column (D-29)

Revision ID: 0011_password_provider
Revises: 0010_push_subscriptions
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0011_password_provider"
down_revision: str | None = "0010_push_subscriptions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TYPE auth_provider_type ADD VALUE IF NOT EXISTS 'PASSWORD'")
    op.execute(
        "ALTER TABLE user_auth_providers ADD COLUMN IF NOT EXISTS password_hash VARCHAR(255)"
    )


def downgrade() -> None:
    op.execute("DELETE FROM user_auth_providers WHERE provider::text = 'PASSWORD'")
    op.execute("ALTER TABLE user_auth_providers DROP COLUMN IF EXISTS password_hash")
    op.execute("ALTER TYPE auth_provider_type RENAME TO auth_provider_type_old")
    op.execute("CREATE TYPE auth_provider_type AS ENUM ('GOOGLE', 'FACEBOOK', 'EMAIL')")
    op.execute(
        "ALTER TABLE user_auth_providers ALTER COLUMN provider TYPE auth_provider_type "
        "USING provider::text::auth_provider_type"
    )
    op.execute("DROP TYPE auth_provider_type_old")
