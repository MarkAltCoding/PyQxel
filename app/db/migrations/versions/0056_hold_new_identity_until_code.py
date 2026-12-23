"""Keep a GitHub or Google identity that is new to an account with two-factor sign-in on
waiting with its sign-in, linked only once a code is accepted. A new nullable column
only: no existing data changes, and released apps read nothing from it.

Revision ID: 0056
Revises: 0055
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0056"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("two_factor_challenges") as batch:
        batch.add_column(
            sa.Column("pending_identity_subject", sa.String(length=255), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("two_factor_challenges") as batch:
        batch.drop_column("pending_identity_subject")
