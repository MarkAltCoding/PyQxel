"""Add the progress of nightly refreshes run in one-minute bursts, and the Finnhub metrics
their bursts stage for the finishing stage.

Revision ID: 0046
Revises: 0045
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_screener_run_progress",
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("stage", sa.String(length=16), nullable=False),
        sa.Column("remaining", sa.JSON(), nullable=False),
        sa.Column("retries", sa.JSON(), nullable=True),
        sa.Column("ceiling", sa.Integer(), nullable=True),
        sa.Column("plan", sa.JSON(), nullable=True),
        sa.Column("snapshot", sa.JSON(), nullable=True),
        sa.Column("snapshot_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("usage", sa.JSON(), nullable=True),
        sa.Column("key_ids", sa.JSON(), nullable=True),
        sa.Column("bursts", sa.Integer(), nullable=False),
        sa.Column("burst_seconds", sa.Float(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_burst_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.String(length=36), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["user_screener_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("run_id"),
    )
    with op.batch_alter_table("user_screener_run_progress") as batch:
        batch.create_index("ix_user_screener_run_progress_user_id", ["user_id"])
    op.create_table(
        "user_screener_staged_metrics",
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["user_screener_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("run_id", "symbol"),
    )
    with op.batch_alter_table("user_screener_staged_metrics") as batch:
        batch.create_index("ix_user_screener_staged_metrics_user_id", ["user_id"])


def downgrade() -> None:
    with op.batch_alter_table("user_screener_staged_metrics") as batch:
        batch.drop_index("ix_user_screener_staged_metrics_user_id")
    op.drop_table("user_screener_staged_metrics")
    with op.batch_alter_table("user_screener_run_progress") as batch:
        batch.drop_index("ix_user_screener_run_progress_user_id")
    op.drop_table("user_screener_run_progress")
