"""Add the screener's forward P/E and forward EPS, from Finnhub's basic financials, which
each user's nightly refresh already fetches.

Both columns are nullable, filled by the next refresh of each universe; a universe built
without Finnhub keeps them empty.

Revision ID: 0042
Revises: 0041
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES: tuple[str, ...] = ("screener_stocks", "user_screener_stocks")
COLUMNS: tuple[str, ...] = ("forward_pe", "forward_eps")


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
