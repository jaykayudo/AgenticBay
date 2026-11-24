"""platform_settings.updated_by and history.changed_by reference admin_users

Revision ID: 0014_settings_admin_fks
Revises: 0013_drop_user_role_admin
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0014_settings_admin_fks"
down_revision: str | None = "0013_drop_user_role_admin"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FKS = (
    ("platform_settings", "updated_by", "fk_platform_settings_updated_by_admin_users"),
    (
        "platform_setting_history",
        "changed_by",
        "fk_platform_setting_history_changed_by_admin_users",
    ),
)


def upgrade() -> None:
    for table, column, name in _FKS:
        # Values written before admin accounts existed can't point at one.
        op.execute(
            f"UPDATE {table} SET {column} = NULL WHERE {column} IS NOT NULL "
            f"AND {column} NOT IN (SELECT id FROM admin_users)"
        )
        # 0001 builds tables from the current models, which declare this same key.
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
        op.create_foreign_key(name, table, "admin_users", [column], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    for table, _, name in _FKS:
        op.drop_constraint(name, table, type_="foreignkey")
