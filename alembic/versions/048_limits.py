"""Limits against abuse by a signed-in account (backend task 018, security review DOS-05 to 08).

- comm_posts and comm_comments: (author_user_id, created_at), for the per-author windows;
- notif_deliveries: (user_id, created_at) of the external channels, for the one external notice
  per person and apartment (or thread of the board) in 15 minutes;
- core_file_upload_failures: the failed uploads of a person (no file, no name: user, time, why);
- gov_poll_results: the results of a closed poll, computed once.

Revision ID: 048
Revises: 047
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "048"
down_revision: str | None = "047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_comm_posts_author_created", "comm_posts", ["author_user_id", "created_at"])
    op.create_index(
        "ix_comm_comments_author_created", "comm_comments", ["author_user_id", "created_at"]
    )
    op.create_index(
        "ix_notif_deliveries_external_recent",
        "notif_deliveries",
        ["user_id", "created_at"],
        postgresql_where=sa.text("channel <> 'in_app'"),
    )
    op.create_table(
        "core_file_upload_failures",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("core_users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_core_file_upload_failures_user_created",
        "core_file_upload_failures",
        ["user_id", "created_at"],
    )
    op.create_table(
        "gov_poll_results",
        sa.Column(
            "poll_id",
            UUID(as_uuid=True),
            sa.ForeignKey("gov_polls.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("results", JSONB, nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("gov_poll_results")
    op.drop_index("ix_core_file_upload_failures_user_created", "core_file_upload_failures")
    op.drop_table("core_file_upload_failures")
    op.drop_index("ix_notif_deliveries_external_recent", "notif_deliveries")
    op.drop_index("ix_comm_comments_author_created", "comm_comments")
    op.drop_index("ix_comm_posts_author_created", "comm_posts")
