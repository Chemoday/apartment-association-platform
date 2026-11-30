"""Private SQLAlchemy models of the translation. NEVER import them from another module.

docs/SCHEMA.md section 16. Rows are resident content like their sources: never logged.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.core.database import Base, uuid_pk


def _utc_now() -> datetime:
    return datetime.now(UTC)


class TranslationCacheRow(Base):
    __tablename__ = "trans_cache"
    __table_args__ = (
        UniqueConstraint(
            "entity_type",
            "entity_id",
            "target_locale",
            "content_sha256",
            "prompt_version",
            name="uq_trans_cache_key",
        ),
        CheckConstraint(
            "entity_type IN ('POST', 'COMMENT', 'ISSUE', 'POLL')",
            name="ck_trans_cache_entity_type",
        ),
        CheckConstraint("target_locale IN ('en', 'et', 'ru')", name="ck_trans_cache_target"),
        CheckConstraint(
            "source_locale IN ('en', 'et', 'ru', 'other')", name="ck_trans_cache_source"
        ),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="ck_trans_cache_sha256"),
        Index("ix_trans_cache_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    target_locale: Mapped[str] = mapped_column(String(2), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(16), nullable=False)
    source_locale: Mapped[str] = mapped_column(String(8), nullable=False)
    fields: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )

    def __repr__(self) -> str:  # never the fields: a repr can end up in a log
        return f"TranslationCacheRow(id={self.id!r}, entity_type={self.entity_type!r})"
