"""Add the screener's quality and steadiness figures: five years' average EPS and the P/E
on it, how much earnings swing, ROIC, net debt to EBITDA, and the Piotroski F-score.

Every column is nullable, filled by the next refresh of each universe.

Revision ID: 0040
Revises: 0039
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES: tuple[str, ...] = ("screener_stocks", "user_screener_stocks")
COLUMNS: tuple[str, ...] = (
    "eps_5y_avg",
    "pe_5y_avg",
    "earnings_variability",
    "roic",
    "net_debt_to_ebitda",
    "piotroski_f_score",
)


def upgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            for column in COLUMNS:
                batch.add_column(sa.Column(column, sa.Float(), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            for column in COLUMNS:
                batch.drop_column(column)
