"""Add automatic top-ups to billing accounts: a saved card, and when and how much to buy.

They replace usage subscriptions for new payers. Every new column is nullable or has a
default, so existing accounts read as before, with automatic top-ups off.

Revision ID: 0037
Revises: 0036
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("billing_accounts") as batch:
        batch.add_column(sa.Column("payment_method_id", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("card_label", sa.String(length=64), nullable=True))
        batch.add_column(
            sa.Column("auto_top_up", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch.add_column(sa.Column("auto_top_up_below_micros", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("auto_top_up_cents", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("auto_top_up_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("auto_top_up_pending", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("auto_top_up_error", sa.String(length=255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("billing_accounts") as batch:
        for column in (
            "auto_top_up_error",
            "auto_top_up_pending",
            "auto_top_up_at",
            "auto_top_up_cents",
            "auto_top_up_below_micros",
            "auto_top_up",
            "card_label",
            "payment_method_id",
        ):
            batch.drop_column(column)
