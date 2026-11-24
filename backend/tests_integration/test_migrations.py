"""Migrations run down to base and back up to head on real Postgres."""

from __future__ import annotations

from sqlalchemy import create_engine, inspect

from alembic import command
from app.core.config import settings
from tests_integration.conftest import alembic_config


def _tables() -> set[str]:
    engine = create_engine(settings.DATABASE_URL_SYNC)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_downgrade_to_base_and_upgrade_to_head() -> None:
    config = alembic_config()

    command.downgrade(config, "base")
    assert "agents" not in _tables()

    command.upgrade(config, "head")
    assert {"agents", "agent_embeddings", "deployment_meta"} <= _tables()
