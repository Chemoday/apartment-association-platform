"""The apartments of a maintenance notice are canonical UUID strings (issue #201).

docs/SCHEMA.md section 11: ck_maint_tasks_notice_target now also requires every element of an
APARTMENT_LIST notice target to be a canonical (lowercase) UUID string, as the target checks of
posts and polls always did. The service reads the list with uuid.UUID, so one bad element would
break every read of the task. The service has always written str(uuid), so every existing row
passes; the downgrade only relaxes the check again.

Revision ID: 039
Revises: 038
Create Date: 2026-11-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "039"
down_revision: str | None = "038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The texts of the model, written out: migrations never change.
_OLD_NOTICE = (
    "notice_target_scope IS NULL"
    " OR (notice_target_scope IN ('ALL_BUILDING', 'ALL_OBJECTS')"
    " AND notice_target_entrance IS NULL"
    " AND notice_target_apartment_ids IS NULL AND notice_target_kinds IS NULL)"
    " OR (notice_target_scope = 'ENTRANCE' AND notice_target_entrance IS NOT NULL"
    " AND notice_target_apartment_ids IS NULL AND notice_target_kinds IS NULL)"
    " OR (notice_target_scope = 'KINDS' AND notice_target_entrance IS NULL"
    " AND notice_target_apartment_ids IS NULL AND notice_target_kinds IS NOT NULL"
    " AND jsonb_typeof(notice_target_kinds) = 'array' AND notice_target_kinds <> '[]'::jsonb"
    " AND NOT jsonb_path_exists(notice_target_kinds,"
    """ '$[*] ? (!(@.type() == "string" && (@ == "APARTMENT" || @ == "PARKING" """
    """|| @ == "GARAGE")))'))"""
    " OR (notice_target_scope = 'APARTMENT_LIST' AND notice_target_entrance IS NULL"
    " AND notice_target_kinds IS NULL"
    " AND notice_target_apartment_ids IS NOT NULL"
    " AND jsonb_typeof(notice_target_apartment_ids) = 'array'"
    " AND notice_target_apartment_ids <> '[]'::jsonb)"
)
_NEW_NOTICE = (
    _OLD_NOTICE[:-1] + " AND NOT jsonb_path_exists(notice_target_apartment_ids,"
    ' \'$[*] ? (!(@.type() == "string"'
    ' && @ like_regex "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"))\'))'
)


def _replace(condition: str) -> None:
    op.drop_constraint("ck_maint_tasks_notice_target", "maint_tasks", type_="check")
    op.create_check_constraint("ck_maint_tasks_notice_target", "maint_tasks", condition)


def upgrade() -> None:
    _replace(_NEW_NOTICE)


def downgrade() -> None:
    _replace(_OLD_NOTICE)
