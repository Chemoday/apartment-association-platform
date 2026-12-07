"""The counters per UTC month of the statistics stats/1.

docs/SCHEMA.md section 6: core_usage_months counts what leaves no row (e-mails, chat
messages). Counts only, no personal data.

Revision ID: 044
Revises: 043
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "044"
down_revision: str | None = "043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "core_usage_months",
        sa.Column("counter", sa.String(length=32), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("value", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "counter IN ('EMAIL_SENT', 'EMAIL_FAILED', 'CHAT_MESSAGES')",
            name="ck_core_usage_months_counter",
        ),
        sa.CheckConstraint("EXTRACT(DAY FROM month) = 1", name="ck_core_usage_months_first_day"),
        sa.CheckConstraint("value >= 0", name="ck_core_usage_months_value"),
        sa.PrimaryKeyConstraint("counter", "month"),
    )


def downgrade() -> None:
    op.drop_table("core_usage_months")
