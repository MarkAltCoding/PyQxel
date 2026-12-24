"""Count the commands each refresh in progress has sent the shared cache, which its cost
includes. A new column with a default only: no existing data changes, and released apps
read nothing from it.

Revision ID: 0059
Revises: 0058
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0059"
down_revision: str | None = "0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("user_screener_run_progress") as batch:
        batch.add_column(
            sa.Column("cache_commands", sa.Integer(), nullable=False, server_default="0")
        )


def downgrade() -> None:
    with op.batch_alter_table("user_screener_run_progress") as batch:
        batch.drop_column("cache_commands")
