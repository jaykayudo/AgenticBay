"""funded services (Phase 10)

- agents.tier (agent_tier enum, default LEVEL_1): funded services from LEVEL_2 (D-47)
- agent_actions.funding: the capabilities `funding` block, re-checked per invoice
- notification types PRINCIPAL_RELEASED and TIER_CHANGED

invoice_item_kind PRINCIPAL, release_policy ON_DEPOSIT and the PRINCIPAL_RELEASE
transfer and ledger types exist since 0022 and 0023. 0001 builds tables from the
current models, so every step checks first.

Revision ID: 0025_funded_services
Revises: 0024_payouts_refunds_approvals
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025_funded_services"
down_revision: str | None = "0024_payouts_refunds_approvals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_NOTIFICATION_TYPES = ("PRINCIPAL_RELEASED", "TIER_CHANGED")
TIERS = ("LEVEL_1", "LEVEL_2", "LEVEL_3", "LEVEL_4", "LEVEL_5")


def upgrade() -> None:
    for value in NEW_NOTIFICATION_TYPES:
        op.execute(f"ALTER TYPE notification_type ADD VALUE IF NOT EXISTS '{value}'")
    labels = ", ".join(f"'{t}'" for t in TIERS)
    op.execute(
        f"DO $$ BEGIN CREATE TYPE agent_tier AS ENUM ({labels}); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    for tier in TIERS:
        op.execute(f"ALTER TYPE agent_tier ADD VALUE IF NOT EXISTS '{tier}'")
    op.execute(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS tier agent_tier NOT NULL DEFAULT 'LEVEL_1'"
    )
    op.execute("ALTER TABLE agent_actions ADD COLUMN IF NOT EXISTS funding JSONB")


def downgrade() -> None:
    bind = op.get_bind()
    op.execute("ALTER TABLE agent_actions DROP COLUMN IF EXISTS funding")
    op.execute("ALTER TABLE agents DROP COLUMN IF EXISTS tier")
    op.execute("DROP TYPE IF EXISTS agent_tier")

    quoted = ", ".join(f"'{v}'" for v in NEW_NOTIFICATION_TYPES)
    op.execute(f"DELETE FROM notifications WHERE notification_type::text IN ({quoted})")
    op.execute("ALTER TYPE notification_type RENAME TO notification_type_old")
    kept = [
        row[0]
        # Read from the catalog (see 0023): a cast would reuse a cached plan.
        for row in bind.execute(
            sa.text(
                "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = 'notification_type_old' ORDER BY e.enumsortorder"
            )
        ).all()
        if row[0] not in NEW_NOTIFICATION_TYPES
    ]
    labels = ", ".join(f"'{v}'" for v in sorted(kept))
    op.execute(f"CREATE TYPE notification_type AS ENUM ({labels})")
    op.execute(
        "ALTER TABLE notifications ALTER COLUMN notification_type TYPE notification_type "
        "USING notification_type::text::notification_type"
    )
    op.execute("DROP TYPE notification_type_old")
