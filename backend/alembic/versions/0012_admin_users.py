"""admin_users, recovery codes, refresh tokens and the audit log (D-30, D-60)

At most two superadmins: superadmin_slot is UNIQUE, must be 1 or 2, and is set
exactly when role = 'SUPERADMIN'. A third superadmin can't be inserted.

Revision ID: 0012_admin_users
Revises: 0011_password_provider
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012_admin_users"
down_revision: str | None = "0011_password_provider"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _ts(name: str, *, nullable: bool = True, default: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default else None,
    )


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    # 0001 builds tables from the current models, so the tables may already exist.
    if not inspector.has_table("admin_users"):
        role = postgresql.ENUM("SUPERADMIN", "OPS", "FINANCE", name="admin_role", create_type=False)
        role.create(op.get_bind(), checkfirst=True)
        op.create_table(
            "admin_users",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("email", sa.String(255), nullable=False, unique=True),
            sa.Column("password_hash", sa.String(255), nullable=False),
            sa.Column("totp_secret_encrypted", sa.Text(), nullable=True),
            _ts("totp_enabled_at"),
            sa.Column("role", role, nullable=False),
            sa.Column("superadmin_slot", sa.SmallInteger(), nullable=True, unique=True),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            _ts("deleted_at"),
            _ts("last_login_at"),
            sa.Column("failed_attempts", sa.Integer(), nullable=False),
            _ts("locked_until"),
            _ts("created_at", nullable=False, default=True),
            _ts("updated_at", nullable=False, default=True),
            sa.CheckConstraint(
                "superadmin_slot IN (1, 2)", name="ck_admin_users_superadmin_slot_range"
            ),
            sa.CheckConstraint(
                "(role = 'SUPERADMIN') = (superadmin_slot IS NOT NULL)",
                name="ck_admin_users_superadmin_has_slot",
            ),
        )
        op.create_index("ix_admin_users_email", "admin_users", ["email"])
    if not inspector.has_table("admin_recovery_codes"):
        op.create_table(
            "admin_recovery_codes",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "admin_id",
                sa.Uuid(),
                sa.ForeignKey("admin_users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("code_hash", sa.String(128), nullable=False),
            _ts("used_at"),
            _ts("created_at", nullable=False, default=True),
        )
        op.create_index("ix_admin_recovery_codes_admin_id", "admin_recovery_codes", ["admin_id"])
    if not inspector.has_table("admin_refresh_tokens"):
        op.create_table(
            "admin_refresh_tokens",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "admin_id",
                sa.Uuid(),
                sa.ForeignKey("admin_users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("token_hash", sa.String(128), nullable=False, unique=True),
            _ts("expires_at", nullable=False),
            _ts("revoked_at"),
            sa.Column("ip_address", sa.String(45), nullable=True),
            sa.Column("user_agent", sa.Text(), nullable=True),
            _ts("created_at", nullable=False, default=True),
        )
        op.create_index("ix_admin_refresh_tokens_admin_id", "admin_refresh_tokens", ["admin_id"])
    if not inspector.has_table("admin_audit_log"):
        op.create_table(
            "admin_audit_log",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "admin_id",
                sa.Uuid(),
                sa.ForeignKey("admin_users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("via", sa.String(8), nullable=False),
            sa.Column("action", sa.String(100), nullable=False),
            sa.Column("target_type", sa.String(50), nullable=False),
            sa.Column("target_id", sa.String(100), nullable=True),
            sa.Column("before", postgresql.JSONB(), nullable=True),
            sa.Column("after", postgresql.JSONB(), nullable=True),
            sa.Column("ip", sa.String(45), nullable=True),
            _ts("created_at", nullable=False, default=True),
        )
        op.create_index(
            "ix_admin_audit_log_admin_id_created_at", "admin_audit_log", ["admin_id", "created_at"]
        )
        op.create_index(
            "ix_admin_audit_log_target", "admin_audit_log", ["target_type", "target_id"]
        )


def downgrade() -> None:
    op.drop_table("admin_audit_log")
    op.drop_table("admin_refresh_tokens")
    op.drop_table("admin_recovery_codes")
    op.drop_table("admin_users")
    op.execute("DROP TYPE IF EXISTS admin_role")
