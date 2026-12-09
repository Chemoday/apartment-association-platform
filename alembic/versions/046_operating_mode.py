"""The operating mode: read-only and the maintenance notice (backend task 003).

docs/SCHEMA.md section 6: core_operating_mode holds at most one row, written by the operator
commands of `python -m src.core.operating`; no row means neither. A backup leaves its data out,
so a restored installation starts writable and without a notice. No personal data.

Revision ID: 046
Revises: 045
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "046"
down_revision: str | None = "045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "core_operating_mode",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("read_only", sa.Boolean(), nullable=False),
        sa.Column("read_only_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("maintenance_starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("maintenance_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_core_operating_mode_single_row"),
        sa.CheckConstraint(
            "(maintenance_starts_at IS NULL) = (maintenance_ends_at IS NULL)",
            name="ck_core_operating_mode_maintenance_pair",
        ),
        sa.CheckConstraint(
            "(read_only_since IS NULL) = NOT read_only",
            name="ck_core_operating_mode_read_only_since",
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("core_operating_mode")
