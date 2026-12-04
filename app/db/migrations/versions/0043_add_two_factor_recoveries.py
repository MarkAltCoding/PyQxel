"""Add two_factor_recoveries: requests to turn two-factor sign-in off by an emailed link,
which works a day after it is asked for.

Revision ID: 0043
Revises: 0042
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "two_factor_recoveries",
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("cancel_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("token_hash"),
        sa.UniqueConstraint("cancel_hash"),
    )
    op.create_index("ix_two_factor_recoveries_user_id", "two_factor_recoveries", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_two_factor_recoveries_user_id", table_name="two_factor_recoveries")
    op.drop_table("two_factor_recoveries")
