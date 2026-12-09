"""Add checks on lists of Claude's Picks: each run's automatic-check setting, each check,
and the market data keys stored for automatic checks alone.

Revision ID: 0047
Revises: 0046
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "picks_check_settings",
        sa.Column("picks_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("automatic", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.Column("checked_through", sa.Date(), nullable=True),
        sa.Column("priced_through", sa.Date(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_notice", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["picks_id"], ["claude_picks.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("picks_id"),
    )
    with op.batch_alter_table("picks_check_settings") as batch:
        batch.create_index("ix_picks_check_settings_user_id", ["user_id"])
    op.create_table(
        "picks_checks",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("picks_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("market_day", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=True),
        sa.Column("effort", sa.String(length=16), nullable=True),
        sa.Column("flags", sa.JSON(), nullable=False),
        sa.Column("advice", sa.JSON(), nullable=False),
        sa.Column("buys", sa.JSON(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("notice", sa.Text(), nullable=True),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("emailed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("app_version", sa.String(length=32), nullable=True),
        sa.ForeignKeyConstraint(["picks_id"], ["claude_picks.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("picks_checks") as batch:
        batch.create_index("ix_picks_checks_picks_created_at", ["picks_id", "created_at"])
        batch.create_index("ix_picks_checks_user_id", ["user_id"])
    op.create_table(
        "check_credentials",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("credentials", sa.Text(), nullable=False),
        sa.Column("providers", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("keys_updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )


def downgrade() -> None:
    op.drop_table("check_credentials")
    with op.batch_alter_table("picks_checks") as batch:
        batch.drop_index("ix_picks_checks_user_id")
        batch.drop_index("ix_picks_checks_picks_created_at")
    op.drop_table("picks_checks")
    with op.batch_alter_table("picks_check_settings") as batch:
        batch.drop_index("ix_picks_check_settings_user_id")
    op.drop_table("picks_check_settings")
