"""Ending owner access (epic E16): the membership log, end requests, corrections, the e-mails.

docs/SCHEMA.md sections 1, 2 and 7: core_users gains last_active_at and close_due_at;
property_membership_log is append-only (a trigger refuses UPDATE, DELETE and TRUNCATE, as for
meters_reading_logs); property_membership_end_requests allows one pending request per membership;
property_log_corrections waits for a second board member; auth_access_mails is the e-mail queue.
Nothing is backfilled: there are no installations to carry over.

Revision ID: 042
Revises: 041
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "042"
down_revision: str | None = "041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
TS = sa.DateTime(timezone=True)
RELATIONS = "('OWNER', 'TENANT', 'RESIDENT')"
ROLES = "('CHAIRMAN', 'BOARD', 'ACCOUNTANT', 'USER')"
REASONS = "('SALE', 'DEATH', 'REPRESENTATIVE_CHANGE', 'WRONG_PERSON', 'OTHER')"
ACTIONS = (
    "('OPENED', 'REOPENED', 'RAISED', 'ENDED', 'END_PROPOSED', 'END_CONFIRMED', 'END_REJECTED', "
    "'END_CANCELLED', 'ACCOUNT_CLOSED', 'RESTORED', 'CORRECTED', 'ROLE_CHANGED')"
)
REQUEST_STATUSES = "('PENDING', 'CONFIRMED', 'REJECTED', 'CANCELLED', 'SUPERSEDED', 'RESTORED')"


def upgrade() -> None:
    op.add_column("core_users", sa.Column("last_active_at", TS, nullable=True))
    op.add_column("core_users", sa.Column("close_due_at", TS, nullable=True))

    op.create_table(
        "property_membership_end_requests",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("building_id", UUID, sa.ForeignKey("property_buildings.id"), nullable=False),
        sa.Column("membership_id", UUID, sa.ForeignKey("property_memberships.id"), nullable=False),
        sa.Column("membership_started_at", TS, nullable=False),
        sa.Column("relation_type_at_proposal", sa.String(32), nullable=False),
        sa.Column("reason_code", sa.String(24), nullable=False),
        sa.Column("proposed_by", UUID, sa.ForeignKey("core_users.id"), nullable=False),
        sa.Column("proposed_by_is_party", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("proposed_at", TS, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("decided_by", UUID, sa.ForeignKey("core_users.id"), nullable=True),
        sa.Column("decided_at", TS, nullable=True),
        sa.CheckConstraint(
            f"relation_type_at_proposal IN {RELATIONS}",
            name="ck_property_membership_end_requests_relation",
        ),
        sa.CheckConstraint(
            f"reason_code IN {REASONS}", name="ck_property_membership_end_requests_reason"
        ),
        sa.CheckConstraint(
            f"status IN {REQUEST_STATUSES}", name="ck_property_membership_end_requests_status"
        ),
    )
    op.create_index(
        "ix_property_membership_end_requests_building_id",
        "property_membership_end_requests",
        ["building_id"],
    )
    op.create_index(
        "ix_property_membership_end_requests_membership_id",
        "property_membership_end_requests",
        ["membership_id"],
    )
    op.create_index(
        "uq_property_membership_end_requests_pending",
        "property_membership_end_requests",
        ["membership_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
    )

    op.create_table(
        "property_membership_log",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("building_id", UUID, sa.ForeignKey("property_buildings.id"), nullable=False),
        sa.Column("apartment_id", UUID, sa.ForeignKey("property_apartments.id"), nullable=True),
        sa.Column("membership_id", UUID, sa.ForeignKey("property_memberships.id"), nullable=True),
        sa.Column("subject_user_id", UUID, sa.ForeignKey("core_users.id"), nullable=False),
        sa.Column("relation_type", sa.String(32), nullable=True),
        sa.Column("building_role", sa.String(32), nullable=True),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("actor_user_id", UUID, sa.ForeignKey("core_users.id"), nullable=True),
        sa.Column("actor_is_party", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reason_code", sa.String(24), nullable=True),
        sa.Column(
            "end_request_id",
            UUID,
            sa.ForeignKey("property_membership_end_requests.id"),
            nullable=True,
        ),
        sa.Column(
            "corrects_log_id", UUID, sa.ForeignKey("property_membership_log.id"), nullable=True
        ),
        sa.Column("created_at", TS, nullable=False),
        sa.CheckConstraint(
            f"relation_type IN {RELATIONS}", name="ck_property_membership_log_relation_type"
        ),
        sa.CheckConstraint(
            f"building_role IN {ROLES}", name="ck_property_membership_log_building_role"
        ),
        sa.CheckConstraint(f"action IN {ACTIONS}", name="ck_property_membership_log_action"),
        sa.CheckConstraint(f"reason_code IN {REASONS}", name="ck_property_membership_log_reason"),
        # Only a role change has no object.
        sa.CheckConstraint(
            "(action = 'ROLE_CHANGED') = (membership_id IS NULL)",
            name="ck_property_membership_log_object",
        ),
    )
    for column in ("building_id", "apartment_id", "membership_id", "subject_user_id"):
        op.create_index(f"ix_property_membership_log_{column}", "property_membership_log", [column])
    op.create_index(
        "ix_property_membership_log_created_at", "property_membership_log", ["created_at"]
    )
    op.execute(
        """
        CREATE FUNCTION property_membership_log_reject_change() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'property_membership_log is append-only (% rejected)', TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER property_membership_log_append_only
        BEFORE UPDATE OR DELETE ON property_membership_log
        FOR EACH ROW EXECUTE FUNCTION property_membership_log_reject_change()
        """
    )
    op.execute(
        """
        CREATE TRIGGER property_membership_log_no_truncate
        BEFORE TRUNCATE ON property_membership_log
        FOR EACH STATEMENT EXECUTE FUNCTION property_membership_log_reject_change()
        """
    )

    op.create_table(
        "property_log_corrections",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("building_id", UUID, sa.ForeignKey("property_buildings.id"), nullable=False),
        sa.Column("log_id", UUID, sa.ForeignKey("property_membership_log.id"), nullable=False),
        sa.Column("reason_code", sa.String(24), nullable=False),
        sa.Column("proposed_by", UUID, sa.ForeignKey("core_users.id"), nullable=False),
        sa.Column("proposed_at", TS, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("decided_by", UUID, sa.ForeignKey("core_users.id"), nullable=True),
        sa.Column("decided_at", TS, nullable=True),
        sa.CheckConstraint(f"reason_code IN {REASONS}", name="ck_property_log_corrections_reason"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'CONFIRMED', 'REJECTED')",
            name="ck_property_log_corrections_status",
        ),
    )

    op.create_table(
        "auth_access_mails",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("building_id", UUID, sa.ForeignKey("property_buildings.id"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("user_id", UUID, sa.ForeignKey("core_users.id"), nullable=False),
        sa.Column("apartment_id", UUID, sa.ForeignKey("property_apartments.id"), nullable=False),
        sa.Column(
            "end_request_id",
            UUID,
            sa.ForeignKey("property_membership_end_requests.id"),
            nullable=True,
        ),
        sa.Column("close_due_at", TS, nullable=True),
        sa.Column("due_at", TS, nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sent_at", TS, nullable=True),
        sa.Column("outcome", sa.String(16), nullable=False, server_default="DUE"),
        sa.Column("created_at", TS, nullable=False),
        sa.CheckConstraint(
            "kind IN ('PROPOSED', 'ENDED', 'OWNER_ADDED')", name="ck_auth_access_mails_kind"
        ),
        sa.CheckConstraint(
            "outcome IN ('DUE', 'SENT', 'NO_ADDRESS')", name="ck_auth_access_mails_outcome"
        ),
    )
    op.create_index("ix_auth_access_mails_user_id", "auth_access_mails", ["user_id"])
    op.create_index("ix_auth_access_mails_due_at", "auth_access_mails", ["due_at"])
    op.create_index("ix_auth_access_mails_end_request_id", "auth_access_mails", ["end_request_id"])


def downgrade() -> None:
    op.drop_table("auth_access_mails")
    op.drop_table("property_log_corrections")
    op.execute("DROP TRIGGER property_membership_log_no_truncate ON property_membership_log")
    op.execute("DROP TRIGGER property_membership_log_append_only ON property_membership_log")
    op.execute("DROP FUNCTION property_membership_log_reject_change()")
    op.drop_table("property_membership_log")
    op.drop_table("property_membership_end_requests")
    op.drop_column("core_users", "close_due_at")
    op.drop_column("core_users", "last_active_at")
