"""Add screener_index_members: the S&P 500's and Nasdaq-100's companies, stored by the
screener refresh so a screen needs no live SEC request.

Revision ID: 0034
Revises: 0033
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "screener_index_members",
        sa.Column("index_name", sa.String(length=16), nullable=False),
        sa.Column("cik", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("classes", sa.Integer(), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.PrimaryKeyConstraint("index_name", "cik"),
    )


def downgrade() -> None:
    op.drop_table("screener_index_members")
