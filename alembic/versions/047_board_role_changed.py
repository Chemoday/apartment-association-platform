"""A change of a board role is told to the whole board (backend task 017, security review RT-04).

BOARD_ROLE_CHANGED joins the event_type checks of notifications; its subject is the building, a
subject type that exists already.

Revision ID: 047
Revises: 046
Create Date: 2026-12-13
"""

from collections.abc import Sequence

from alembic import op

revision: str = "047"
down_revision: str | None = "046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_EVENTS = (
    "'EMERGENCY_PUBLISHED', 'EMERGENCY_RESOLVED', 'READING_DEADLINE', 'PERIOD_REVIEW', "
    "'APARTMENT_MESSAGE', 'APARTMENT_MESSAGE_TO_BOARD', 'POLL_OPENED', "
    "'ISSUE_REPORTED', 'ISSUE_URGENT', 'ISSUE_STATUS_CHANGED', "
    "'MAINTENANCE_DUE', 'NOTICE_PUBLISHED', 'STORAGE_ALMOST_FULL', 'ENERGY_CERTIFICATE_EXPIRING', "
    "'JOIN_REQUEST_SUBMITTED'"
)
EVENTS_BEFORE = f"({_EVENTS})"
EVENTS_AFTER = f"({_EVENTS}, 'BOARD_ROLE_CHANGED')"
EVENT_CHECKS = (
    ("notif_preferences", "ck_notif_preferences_event_type"),
    ("notif_deliveries", "ck_notif_deliveries_event_type"),
)


def _replace(events: str) -> None:
    for table, name in EVENT_CHECKS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, f"event_type IN {events}")


def upgrade() -> None:
    _replace(EVENTS_AFTER)


def downgrade() -> None:
    # The old checks cannot hold the new value: its rows go first.
    op.execute("DELETE FROM notif_deliveries WHERE event_type = 'BOARD_ROLE_CHANGED'")
    op.execute("DELETE FROM notif_preferences WHERE event_type = 'BOARD_ROLE_CHANGED'")
    _replace(EVENTS_BEFORE)
