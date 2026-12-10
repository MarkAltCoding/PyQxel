"""Let a background run make the picks prompt for Claude outside the app, gathering all
the data as a list made in the background does: what kind of run it is, and the prompt.

Revision ID: 0049
Revises: 0048
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("background_picks") as batch:
        batch.add_column(sa.Column("kind", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("prompt", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("background_picks") as batch:
        batch.drop_column("prompt")
        batch.drop_column("kind")
