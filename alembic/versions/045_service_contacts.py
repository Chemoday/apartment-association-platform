"""The service contacts of a building (backend task 007).

docs/SCHEMA.md section 2, property_service_contacts: the contacts of the services residents
call, kept by the chairman and readable without signing in. No personal data of residents.

Revision ID: 045
Revises: 044
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "045"
down_revision: str | None = "044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = (
    "EMERGENCY_DISPATCH",
    "ELEVATOR",
    "PLUMBER",
    "ELECTRICIAN",
    "HEATING",
    "LOCKSMITH",
    "MANAGEMENT",
    "OTHER",
)


def upgrade() -> None:
    op.create_table(
        "property_service_contacts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("building_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("details", sa.String(length=500), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint(
            "kind IN (" + ", ".join(f"'{kind}'" for kind in KINDS) + ")",
            name="ck_property_service_contacts_kind",
        ),
        sa.CheckConstraint(
            "phone IS NOT NULL OR details IS NOT NULL",
            name="ck_property_service_contacts_phone_or_details",
        ),
        sa.CheckConstraint(
            "kind <> 'EMERGENCY_DISPATCH' OR phone IS NOT NULL",
            name="ck_property_service_contacts_emergency_phone",
        ),
        sa.CheckConstraint(
            "position BETWEEN 0 AND 999", name="ck_property_service_contacts_position"
        ),
        sa.ForeignKeyConstraint(["building_id"], ["property_buildings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["core_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_property_service_contacts_building_position",
        "property_service_contacts",
        ["building_id", "position"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_property_service_contacts_building_position", table_name="property_service_contacts"
    )
    op.drop_table("property_service_contacts")
