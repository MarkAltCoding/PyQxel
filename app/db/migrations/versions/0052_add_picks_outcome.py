"""Keep each list of Claude's Picks' measured outcome once its holding period is over, so
a record over years reads that alone instead of every list whole. A nullable column
only, filled as lists are measured, so existing lists read as before.

Revision ID: 0052
Revises: 0051
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("claude_picks") as batch:
        batch.add_column(sa.Column("outcome", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("claude_picks") as batch:
        batch.drop_column("outcome")
