"""Harden two-factor recovery: keep a password chosen from an emailed link until the code
is accepted, record when each sign-in key's device last signed in, mark sign-ins that
began with an emailed link, and keep every cancel link sent for a pending recovery working.

Revision ID: 0045
Revises: 0044
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("api_keys") as batch:
        batch.add_column(sa.Column("signed_in_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("two_factor_challenges") as batch:
        batch.add_column(sa.Column("from_email_link", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("pending_password_hash", sa.Text(), nullable=True))
    op.create_table(
        "two_factor_recovery_cancels",
        sa.Column("cancel_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("cancel_hash"),
    )
    op.create_index(
        "ix_two_factor_recovery_cancels_user_id", "two_factor_recovery_cancels", ["user_id"]
    )


def downgrade() -> None:
    op.drop_index(
        "ix_two_factor_recovery_cancels_user_id", table_name="two_factor_recovery_cancels"
    )
    op.drop_table("two_factor_recovery_cancels")
    with op.batch_alter_table("two_factor_challenges") as batch:
        batch.drop_column("pending_password_hash")
        batch.drop_column("from_email_link")
    with op.batch_alter_table("api_keys") as batch:
        batch.drop_column("signed_in_at")
