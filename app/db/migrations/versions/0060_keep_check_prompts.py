"""Keep what each Claude check's prompt was made from, so an answer written outside the app
is saved with it whatever the browser still holds. A new table only: no existing data
changes, and released apps, which send the context back themselves, read nothing from it.

Revision ID: 0060
Revises: 0059
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0060"
down_revision: str | None = "0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "picks_check_prompts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("picks_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("context", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["picks_id"], ["claude_picks.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("picks_check_prompts") as batch:
        batch.create_index("ix_picks_check_prompts_picks_day", ["picks_id", "day"])
        batch.create_index("ix_picks_check_prompts_user_id", ["user_id"])


def downgrade() -> None:
    op.drop_table("picks_check_prompts")
