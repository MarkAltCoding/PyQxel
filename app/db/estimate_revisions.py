"""Analysts' forward earnings estimates over time: a weekly snapshot of each stock's
forward EPS, kept so the screener can show how the estimate has moved over one and three
months. Rising estimates have tended to predict returns over the following months.

Snapshots are shared by every universe: one row per symbol and week, the latest refresh
in a week replacing an earlier one's value. They are written from the figures a refresh
already holds, so they cost no request to any provider.
"""

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tables import ForwardEpsSnapshotRecord
from app.models.screener import ScreenedStock

REVISION_WEEKS: dict[str, tuple[int, int]] = {
    "forward_eps_change_1m": (4, 5),
    "forward_eps_change_3m": (13, 14),
}
"""Each change's field, with how many weeks back it compares to and how many weekly
snapshots the stock needs before it is shown: the estimate four weeks ago with five
snapshots, and thirteen weeks ago with fourteen."""

CHUNK: int = 500
"""Symbols per statement, since databases limit how many values one statement holds."""


def week_of(day: date) -> date:
    """The Monday of ``day``'s week, which names the week's snapshot."""
    return day - timedelta(days=day.weekday())


def _upsert(dialect: str, rows: list[dict[str, Any]]) -> Any:
    """An insert of ``rows`` that replaces the value of a symbol's snapshot already there
    for the week."""
    from sqlalchemy.dialects import postgresql, sqlite

    insert = postgresql.insert if dialect == "postgresql" else sqlite.insert
    statement: Any = insert(ForwardEpsSnapshotRecord).values(rows)
    return statement.on_conflict_do_update(
        index_elements=["symbol", "week"],
        set_={"forward_eps": statement.excluded.forward_eps},
    )


async def with_estimate_revisions(
    session: AsyncSession, stocks: Sequence[ScreenedStock], today: date
) -> list[ScreenedStock]:
    """Record this week's forward EPS of each of ``stocks`` that has one, and return the
    stocks with their one- and three-month changes in it filled where enough weekly
    snapshots exist (:data:`REVISION_WEEKS`), as a fraction: 0.05 is an estimate up 5%.

    Only the two past weeks' values and a count are read back for each symbol, so the
    read stays small however long the history grows.
    """
    week = week_of(today)
    dialect = session.get_bind().dialect.name
    held = [stock for stock in stocks if stock.forward_eps is not None]
    for first in range(0, len(held), CHUNK):
        rows = [
            {"symbol": stock.symbol, "week": week, "forward_eps": stock.forward_eps}
            for stock in held[first : first + CHUNK]
        ]
        await session.execute(_upsert(dialect, rows))
    await session.commit()

    table = ForwardEpsSnapshotRecord
    oldest = week - timedelta(weeks=max(back for back, _ in REVISION_WEEKS.values()))
    bases: dict[str, dict[str, float | None]] = {}
    counts: dict[str, int] = {}
    symbols = [stock.symbol for stock in held]
    for first in range(0, len(symbols), CHUNK):
        columns = [
            func.max(table.forward_eps)
            .filter(table.week == week - timedelta(weeks=back))
            .label(field)
            for field, (back, _) in REVISION_WEEKS.items()
        ]
        result = await session.execute(
            select(table.symbol, func.count().label("snapshots"), *columns)
            .where(table.symbol.in_(symbols[first : first + CHUNK]))
            .where(table.week >= oldest, table.week <= week)
            .group_by(table.symbol)
        )
        for row in result.mappings():
            counts[row["symbol"]] = row["snapshots"]
            bases[row["symbol"]] = {field: row[field] for field in REVISION_WEEKS}

    out: list[ScreenedStock] = []
    for stock in stocks:
        changes: dict[str, float] = {}
        now = stock.forward_eps
        for field, (_, needed) in REVISION_WEEKS.items():
            base = bases.get(stock.symbol, {}).get(field)
            if now is not None and base and base > 0 and counts.get(stock.symbol, 0) >= needed:
                changes[field] = now / base - 1
        out.append(stock.model_copy(update=changes) if changes else stock)
    return out
