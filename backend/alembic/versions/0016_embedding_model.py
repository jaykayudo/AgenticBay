"""agent_embeddings records the model and dimension of each vector (D-28)

Vectors from different models can't be compared, so search filters on the
current EMBEDDING_MODEL and `app.cli reindex-embeddings` re-embeds rows made
with any other model. The `embedding` column is an untyped `vector`, so a new
dimension needs no column change.

Every vector stored before this migration was made by voyage-3 (it was hard-coded
in VectorSearch), so the backfill names that model regardless of current settings.

Revision ID: 0016_embedding_model
Revises: 0015_llm_usage
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0016_embedding_model"
down_revision: str | None = "0015_llm_usage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE agent_embeddings ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(100)")
    op.execute("ALTER TABLE agent_embeddings ADD COLUMN IF NOT EXISTS dimension INTEGER")
    op.execute(
        "UPDATE agent_embeddings SET embedding_model = 'voyage-3', "
        "dimension = vector_dims(embedding) "
        "WHERE embedding IS NOT NULL AND embedding_model IS NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_embeddings_embedding_model "
        "ON agent_embeddings (embedding_model)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_agent_embeddings_embedding_model")
    op.execute("ALTER TABLE agent_embeddings DROP COLUMN IF EXISTS dimension")
    op.execute("ALTER TABLE agent_embeddings DROP COLUMN IF EXISTS embedding_model")
