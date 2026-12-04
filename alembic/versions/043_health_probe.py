"""The write probe of /health/detail (epic E17 H4).

docs/SCHEMA.md section 6: core_health_probe holds one row, which the loop health-probe updates
every minute and commits, proving that the database accepts writes. No personal data.

Revision ID: 043
Revises: 042
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "043"
down_revision: str | None = "042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "core_health_probe",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_core_health_probe_single_row"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.execute("INSERT INTO core_health_probe (id, checked_at) VALUES (1, now())")


def downgrade() -> None:
    op.drop_table("core_health_probe")
