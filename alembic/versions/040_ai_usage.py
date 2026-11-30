"""The usage of the AI provider by capability (epic E15 task T1).

docs/SCHEMA.md section 15: ai_usage_months counts the units and calls of the installation per
capability and UTC month, ai_user_usage those of each user per UTC hour (deleted after 2
days), for the quotas that AiGate charges before a call. Counts only, no text.

Revision ID: 040
Revises: 039
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "040"
down_revision: str | None = "039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CAPABILITY = "capability IN ('TRANSLATION')"


def upgrade() -> None:
    op.create_table(
        "ai_usage_months",
        sa.Column("capability", sa.String(32), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("units", sa.BigInteger(), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.CheckConstraint(_CAPABILITY, name="ck_ai_usage_months_capability"),
        sa.CheckConstraint("EXTRACT(DAY FROM month) = 1", name="ck_ai_usage_months_first_day"),
        sa.CheckConstraint("units >= 0 AND calls >= 0", name="ck_ai_usage_months_counts"),
        sa.PrimaryKeyConstraint("capability", "month"),
    )
    op.create_table(
        "ai_user_usage",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("capability", sa.String(32), nullable=False),
        sa.Column("hour", sa.DateTime(timezone=True), nullable=False),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.CheckConstraint(_CAPABILITY, name="ck_ai_user_usage_capability"),
        sa.CheckConstraint(
            "EXTRACT(MINUTE FROM hour AT TIME ZONE 'UTC') = 0 AND EXTRACT(SECOND FROM hour) = 0",
            name="ck_ai_user_usage_whole_hour",
        ),
        sa.CheckConstraint("units >= 0 AND calls >= 0", name="ck_ai_user_usage_counts"),
        sa.ForeignKeyConstraint(["user_id"], ["core_users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "capability", "hour"),
    )


def downgrade() -> None:
    op.drop_table("ai_user_usage")
    op.drop_table("ai_usage_months")
