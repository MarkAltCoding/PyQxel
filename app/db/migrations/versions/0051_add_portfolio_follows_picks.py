"""Let a saved portfolio keep in step with a list of Claude's Picks that rebuilt it: the
list it follows, the last trading day written, and the day its final state is reached.
Columns only, every one nullable, so existing portfolios read as before.

Revision ID: 0051
Revises: 0050
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("portfolios") as batch:
        batch.add_column(sa.Column("follows_picks_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("followed_on", sa.Date(), nullable=True))
        batch.add_column(sa.Column("follow_final_on", sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("portfolios") as batch:
        batch.drop_column("follow_final_on")
        batch.drop_column("followed_on")
        batch.drop_column("follows_picks_id")
