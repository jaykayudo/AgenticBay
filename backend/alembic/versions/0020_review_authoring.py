"""reviews: author_kind and editable_until (D-33)

Revision ID: 0020_review_authoring
Revises: 0019_disputes
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0020_review_authoring"
down_revision: str | None = "0019_disputes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "DO $$ BEGIN CREATE TYPE review_author_kind AS ENUM ('USER', 'USER_AGENT_ON_BEHALF'); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    op.execute(
        "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS author_kind review_author_kind "
        "NOT NULL DEFAULT 'USER'"
    )
    op.execute("ALTER TABLE reviews ADD COLUMN IF NOT EXISTS editable_until TIMESTAMPTZ")


def downgrade() -> None:
    op.execute("ALTER TABLE reviews DROP COLUMN IF EXISTS editable_until")
    op.execute("ALTER TABLE reviews DROP COLUMN IF EXISTS author_kind")
    op.execute("DROP TYPE IF EXISTS review_author_kind")
