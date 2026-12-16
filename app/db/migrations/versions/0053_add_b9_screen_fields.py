"""Add three screener figures from the price history the refresh already reads: the
5-day return, the price's nearness to its 52-week high, and the largest one-day gain of
the last month. Nullable columns only, filled by each universe's next refresh, so
existing rows read as before and no data changes.

Revision ID: 0053
Revises: 0052
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES: tuple[str, ...] = ("screener_stocks", "user_screener_stocks")
COLUMNS: tuple[str, ...] = ("return_1w", "high_52w_ratio", "max_daily_return_1m")


def upgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            for column in COLUMNS:
                batch.add_column(sa.Column(column, sa.Float(), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            for column in reversed(COLUMNS):
                batch.drop_column(column)
