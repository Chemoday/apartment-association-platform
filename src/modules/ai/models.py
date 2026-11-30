"""Private SQLAlchemy models of the AI layer. NEVER import them from another module.

docs/SCHEMA.md section 15. Counts only: no text, no image, no answer of a provider.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.core.database import Base

# The capabilities written out: a new one changes this check in its own migration.
CAPABILITY_CHECK = "capability IN ('TRANSLATION')"


class AiUsageMonth(Base):
    """Units and calls of the installation per capability and UTC month."""

    __tablename__ = "ai_usage_months"
    __table_args__ = (
        CheckConstraint(CAPABILITY_CHECK, name="ck_ai_usage_months_capability"),
        CheckConstraint("EXTRACT(DAY FROM month) = 1", name="ck_ai_usage_months_first_day"),
        CheckConstraint("units >= 0 AND calls >= 0", name="ck_ai_usage_months_counts"),
    )

    capability: Mapped[str] = mapped_column(String(32), primary_key=True)
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    calls: Mapped[int] = mapped_column(Integer, nullable=False)


class AiUserUsage(Base):
    """Units and calls of one user per capability and UTC hour, for the limits (deleted after 2
    days by the charge of that user and by ai/janitor.py)."""

    __tablename__ = "ai_user_usage"
    __table_args__ = (
        CheckConstraint(CAPABILITY_CHECK, name="ck_ai_user_usage_capability"),
        CheckConstraint(
            "EXTRACT(MINUTE FROM hour AT TIME ZONE 'UTC') = 0 AND EXTRACT(SECOND FROM hour) = 0",
            name="ck_ai_user_usage_whole_hour",
        ),
        CheckConstraint("units >= 0 AND calls >= 0", name="ck_ai_user_usage_counts"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("core_users.id", ondelete="CASCADE"), primary_key=True
    )
    capability: Mapped[str] = mapped_column(String(32), primary_key=True)
    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    units: Mapped[int] = mapped_column(Integer, nullable=False)
    calls: Mapped[int] = mapped_column(Integer, nullable=False)
