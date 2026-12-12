"""Keep the note a Claude check writes for the next list of picks, when the person marks
it as their last check before that list.

Revision ID: 0050
Revises: 0049
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0050"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("picks_checks") as batch:
        batch.add_column(sa.Column("next_picks_note", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("picks_checks") as batch:
        batch.drop_column("next_picks_note")
