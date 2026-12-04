"""Add sent_emails, which counts the emails of the last day against the mail provider's
limit, and api_keys.app_version, the native app version that last used each sign-in.

Revision ID: 0044
Revises: 0043
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sent_emails",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sent_emails_sent_at", "sent_emails", ["sent_at"])
    with op.batch_alter_table("api_keys") as batch:
        batch.add_column(sa.Column("app_version", sa.String(length=20), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("api_keys") as batch:
        batch.drop_column("app_version")
    op.drop_index("ix_sent_emails_sent_at", table_name="sent_emails")
    op.drop_table("sent_emails")
