"""drop UserRole.ADMIN: admins are admin_users now (D-30)

Users who had the ADMIN role become BUYER; re-create them as admin_users with
`uv run python -m app.cli admin create` (they enrol TOTP at first sign-in).

Revision ID: 0013_drop_user_role_admin
Revises: 0012_admin_users
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0013_drop_user_role_admin"
down_revision: str | None = "0012_admin_users"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLES = ("BUYER", "AGENT_OWNER", "BOTH")


def upgrade() -> None:
    op.execute("UPDATE users SET role = 'BUYER' WHERE role::text = 'ADMIN'")
    op.execute("ALTER TYPE user_role RENAME TO user_role_old")
    values = ", ".join(f"'{v}'" for v in _ROLES)
    op.execute(f"CREATE TYPE user_role AS ENUM ({values})")
    op.execute("ALTER TABLE users ALTER COLUMN role DROP DEFAULT")
    op.execute("ALTER TABLE users ALTER COLUMN role TYPE user_role USING role::text::user_role")
    op.execute("DROP TYPE user_role_old")


def downgrade() -> None:
    op.execute("ALTER TYPE user_role ADD VALUE IF NOT EXISTS 'ADMIN'")
