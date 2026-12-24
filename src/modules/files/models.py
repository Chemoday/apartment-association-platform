"""Tables of the file storage (docs/SCHEMA.md section 12); private to this module."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.core.database import Base, varchar_enum
from src.modules.files.schemas import FilePurpose


class StoredFile(Base):
    __tablename__ = "core_files"
    __table_args__ = (
        CheckConstraint("(deleted_at IS NULL) = (purge_after IS NULL)", name="ck_core_files_purge"),
        CheckConstraint("size_bytes > 0", name="ck_core_files_size_positive"),
        CheckConstraint("width > 0 AND height > 0", name="ck_core_files_dimensions_positive"),
        Index("ix_core_files_owner", "purpose", "owner_ref"),
        Index("ix_core_files_building", "building_id"),
        Index("ix_core_files_creator_time", "created_by_user_id", "created_at"),
        Index(
            "uq_core_files_idempotency",
            "created_by_user_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index(
            "ix_core_files_expiring",
            "delete_after",
            postgresql_where=text("deleted_at IS NULL AND delete_after IS NOT NULL"),
        ),
        Index(
            "ix_core_files_purge",
            "purge_after",
            postgresql_where=text("purge_after IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    building_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("property_buildings.id", ondelete="CASCADE"), nullable=False
    )
    purpose: Mapped[FilePurpose] = mapped_column(
        varchar_enum(FilePurpose, "ck_core_files_purpose"), nullable=False
    )
    owner_ref: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("core_users.id", ondelete="SET NULL"), nullable=True
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    delete_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class FileAlert(Base):
    __tablename__ = "core_file_alerts"
    __table_args__ = (
        CheckConstraint("threshold IN (70, 90)", name="ck_core_file_alerts_threshold"),
    )

    building_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("property_buildings.id", ondelete="CASCADE"),
        primary_key=True,
    )
    threshold: Mapped[int] = mapped_column(Integer, primary_key=True)
    reached_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FileUploadFailure(Base):
    """A failed upload of a person (backend task 018): a body too slow, cut off or too large, or a
    photo that could not be re-encoded. Counted against FAILED_UPLOADS_PER_DAY; no file, no name."""

    __tablename__ = "core_file_upload_failures"
    __table_args__ = (Index("ix_core_file_upload_failures_user_created", "user_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("core_users.id", ondelete="CASCADE"), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
