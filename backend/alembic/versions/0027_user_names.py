"""user names and generated usernames (Phase 12, D-67)

- users.first_name, users.last_name (null until known)
- every user without a username gets one from their email's local part
  (lower-case [a-z0-9_], at most 24 characters, _2, _3, … on a clash)

0001 builds tables from the current models, so every step checks first.

Revision ID: 0027_user_names
Revises: 0026_real_chains
Create Date: 2026-11-28
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027_user_names"
down_revision: str | None = "0026_real_chains"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MAX = 24


def _base(email: str) -> str:
    # Mirrors app.auth.accounts.username_base (frozen here: migrations don't import app code)
    local = email.split("@", 1)[0].lower()
    cleaned = re.sub(r"[^a-z0-9_]", "", local.replace(".", "_").replace("-", "_"))
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if len(cleaned) < 3:
        cleaned = (cleaned + "user")[: max(3, len(cleaned) + 4)]
    return cleaned[:_MAX]


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS first_name VARCHAR(80)")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_name VARCHAR(80)")
    bind = op.get_bind()
    taken = {row[0] for row in bind.execute(sa.text("SELECT username FROM users")) if row[0]}
    missing = bind.execute(
        sa.text("SELECT id, email FROM users WHERE username IS NULL ORDER BY created_at")
    ).all()
    for user_id, email in missing:
        base, n = _base(email), 1
        candidate = base
        while candidate in taken:
            n += 1
            candidate = f"{base[: _MAX - len(str(n)) - 1]}_{n}"
        taken.add(candidate)
        bind.execute(
            sa.text("UPDATE users SET username = :u WHERE id = :id"), {"u": candidate, "id": user_id}
        )


def downgrade() -> None:
    # Generated usernames stay (they're valid either way); only the name columns go
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS last_name")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS first_name")
