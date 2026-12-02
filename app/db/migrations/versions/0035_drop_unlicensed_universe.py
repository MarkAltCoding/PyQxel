"""Drop the shared universe's stocks when the refresh that built it used yfinance and
Nasdaq's feed, which PyQxel no longer uses; such a universe was never to be shown again.
The refresh runs are kept, so the screener's history stays readable.

Revision ID: 0035
Revises: 0034
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    licensed = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT licensed FROM screener_runs WHERE status = 'succeeded' "
                "AND stocks IS NOT NULL ORDER BY started_at DESC LIMIT 1"
            )
        )
        .scalar()
    )
    if not licensed:
        op.execute("DELETE FROM screener_stocks")


def downgrade() -> None:
    """The dropped stocks cannot be restored; the next licensed refresh rebuilds them."""
