"""The cache of translations of user content (epic E15 task T2).

docs/SCHEMA.md section 16: trans_cache holds one translation per entity, target language,
version of the text and version of the instruction, shared by every reader of the entity.

Revision ID: 041
Revises: 040
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "041"
down_revision: str | None = "040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "trans_cache",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_type", sa.String(16), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("target_locale", sa.String(2), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("prompt_version", sa.String(16), nullable=False),
        sa.Column("source_locale", sa.String(8), nullable=False),
        sa.Column("fields", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "entity_type IN ('POST', 'COMMENT', 'ISSUE', 'POLL')",
            name="ck_trans_cache_entity_type",
        ),
        sa.CheckConstraint("target_locale IN ('en', 'et', 'ru')", name="ck_trans_cache_target"),
        sa.CheckConstraint(
            "source_locale IN ('en', 'et', 'ru', 'other')", name="ck_trans_cache_source"
        ),
        sa.CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="ck_trans_cache_sha256"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "entity_type",
            "entity_id",
            "target_locale",
            "content_sha256",
            "prompt_version",
            name="uq_trans_cache_key",
        ),
    )
    op.create_index("ix_trans_cache_created", "trans_cache", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_trans_cache_created", table_name="trans_cache")
    op.drop_table("trans_cache")
