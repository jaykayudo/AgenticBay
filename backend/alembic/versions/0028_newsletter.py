"""newsletter subscribers (Phase 13, FE-01, D-69)

Double opt-in list, separate from user accounts. Tokens are stored as SHA-256
hashes only. 0001 builds tables from the current models, so this checks first.

Revision ID: 0028_newsletter
Revises: 0027_user_names
Create Date: 2026-11-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028_newsletter"
down_revision: str | None = "0027_user_names"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "DO $$ BEGIN CREATE TYPE newsletter_status AS ENUM "
        "('PENDING', 'CONFIRMED', 'UNSUBSCRIBED'); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    if sa.inspect(op.get_bind()).has_table("newsletter_subscribers"):
        return
    op.execute(
        """
        CREATE TABLE newsletter_subscribers (
            id UUID PRIMARY KEY,
            email VARCHAR(255) NOT NULL UNIQUE,
            status newsletter_status NOT NULL DEFAULT 'PENDING',
            confirm_token_hash VARCHAR(64) UNIQUE,
            unsubscribe_token_hash VARCHAR(64) NOT NULL UNIQUE,
            source VARCHAR(32) NOT NULL DEFAULT 'home',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            confirmed_at TIMESTAMPTZ,
            unsubscribed_at TIMESTAMPTZ
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS newsletter_subscribers")
    op.execute("DROP TYPE IF EXISTS newsletter_status")
