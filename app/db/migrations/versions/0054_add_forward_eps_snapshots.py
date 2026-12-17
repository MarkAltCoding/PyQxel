"""Keep a weekly snapshot of each stock's forward EPS, shared by every universe, and add
the screener's 1-month and 3-month changes of that estimate. A new table and nullable
columns only, filled by each universe's next refresh, so existing rows read as before
and no data changes.

Revision ID: 0054
Revises: 0053
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES: tuple[str, ...] = ("screener_stocks", "user_screener_stocks")
COLUMNS: tuple[str, ...] = ("forward_eps_change_1m", "forward_eps_change_3m")


def upgrade() -> None:
    op.create_table(
        "forward_eps_snapshots",
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("week", sa.Date(), nullable=False),
        sa.Column("forward_eps", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("symbol", "week"),
    )
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            for column in COLUMNS:
                batch.add_column(sa.Column(column, sa.Float(), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            for column in reversed(COLUMNS):
                batch.drop_column(column)
    op.drop_table("forward_eps_snapshots")
