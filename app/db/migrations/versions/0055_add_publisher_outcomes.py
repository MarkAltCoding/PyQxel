"""Count, by publisher's host and month, the articles Claude outside the app read and
could not read, across every account, so a site that nearly always fails is left out of
new article batches. A new table only: no existing data changes, and released apps read
nothing from it.

Revision ID: 0055
Revises: 0054
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "publisher_outcomes",
        sa.Column("host", sa.String(length=253), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("read", sa.Integer(), nullable=False),
        sa.Column("failed", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("host", "month"),
    )


def downgrade() -> None:
    op.drop_table("publisher_outcomes")
