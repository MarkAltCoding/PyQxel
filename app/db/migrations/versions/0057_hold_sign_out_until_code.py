"""Keep the choice to sign out everywhere, made with a new password from an emailed link,
with its sign-in until a two-factor code is accepted. A new nullable column only: no
existing data changes, and released apps read nothing from it.

Revision ID: 0057
Revises: 0056
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0057"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("two_factor_challenges") as batch:
        batch.add_column(sa.Column("pending_sign_out", sa.Boolean(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("two_factor_challenges") as batch:
        batch.drop_column("pending_sign_out")
