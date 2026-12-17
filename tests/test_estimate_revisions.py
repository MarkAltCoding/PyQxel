"""The weekly record of each stock's forward EPS and the screener's 1- and 3-month changes
drawn from it: one shared row per symbol and week, and a change only once enough weekly
snapshots exist."""

import asyncio
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select

from app.db.estimate_revisions import week_of, with_estimate_revisions
from app.db.session import get_sessionmaker
from app.db.tables import ForwardEpsSnapshotRecord
from app.models.screener import ScreenedStock

MONDAY = date(2026, 12, 14)


def _stock(symbol: str, forward_eps: float | None) -> ScreenedStock:
    """A stock whose analysts expect ``forward_eps`` next year."""
    fields: dict[str, Any] = {
        "symbol": symbol,
        "name": f"{symbol} Inc.",
        "exchange": "NYSE",
        "market_cap_source": "provider",
        "price": 50.0,
        "market_cap": 1e9,
        "avg_dollar_volume": 1e7,
        "forward_eps": forward_eps,
    }
    return ScreenedStock(**fields)


def _refresh(stocks: list[ScreenedStock], day: date) -> list[ScreenedStock]:
    async def run() -> list[ScreenedStock]:
        async with get_sessionmaker()() as session:
            return await with_estimate_revisions(session, stocks, day)

    return asyncio.run(run())


def _snapshots() -> list[tuple[str, date, float]]:
    async def read() -> list[tuple[str, date, float]]:
        async with get_sessionmaker()() as session:
            rows = await session.execute(
                select(
                    ForwardEpsSnapshotRecord.symbol,
                    ForwardEpsSnapshotRecord.week,
                    ForwardEpsSnapshotRecord.forward_eps,
                ).order_by(ForwardEpsSnapshotRecord.symbol, ForwardEpsSnapshotRecord.week)
            )
            return [(row[0], row[1], row[2]) for row in rows]

    return asyncio.run(read())


def test_a_week_keeps_one_shared_row_per_symbol_the_latest_refresh_setting_it() -> None:
    assert week_of(date(2026, 12, 18)) == MONDAY
    _refresh([_stock("ALFA", 2.0), _stock("NONE", None)], MONDAY)
    # Another universe's refresh later the same week replaces the value.
    _refresh([_stock("ALFA", 2.1)], date(2026, 12, 17))

    assert _snapshots() == [("ALFA", MONDAY, 2.1)]


def test_changes_are_filled_only_once_5_and_14_weekly_snapshots_exist() -> None:
    # Weekly estimates rising by 1% a week for 13 weeks before this one.
    for back in range(13, 0, -1):
        _refresh([_stock("ALFA", 2.0 * 1.01 ** (13 - back))], MONDAY - timedelta(weeks=back))
    # BRAVO is new: only this week and four weeks ago.
    _refresh([_stock("BRAVO", 4.0)], MONDAY - timedelta(weeks=4))

    alfa, bravo, etf = _refresh(
        [_stock("ALFA", 2.0 * 1.01**13), _stock("BRAVO", 5.0), _stock("CHARLIE", None)],
        MONDAY + timedelta(days=2),
    )

    assert alfa.forward_eps_change_1m is not None and alfa.forward_eps_change_3m is not None
    assert abs(alfa.forward_eps_change_1m - (1.01**4 - 1)) < 1e-9
    assert abs(alfa.forward_eps_change_3m - (1.01**13 - 1)) < 1e-9
    # Two snapshots are too few for either change, though one was four weeks ago.
    assert bravo.forward_eps_change_1m is None and bravo.forward_eps_change_3m is None
    assert etf.forward_eps_change_1m is None and etf.forward_eps_change_3m is None


def test_a_stock_with_five_weeks_of_snapshots_gets_its_one_month_change_alone() -> None:
    for back in range(4, 0, -1):
        _refresh([_stock("ALFA", 2.0)], MONDAY - timedelta(weeks=back))

    (alfa,) = _refresh([_stock("ALFA", 2.2)], MONDAY)

    assert alfa.forward_eps_change_1m is not None
    assert abs(alfa.forward_eps_change_1m - 0.1) < 1e-9
    assert alfa.forward_eps_change_3m is None


def test_the_changes_reach_claude_in_the_app_and_outside_alike() -> None:
    from app.ai.picks import METRIC_COLUMNS
    from app.ai.prompts import PICKS_SYSTEM_PROMPT

    # The candidates' table is the same in the app's request and the exported prompt.
    for field in ("forward_eps_change_1m", "forward_eps_change_3m"):
        assert field in METRIC_COLUMNS and field in PICKS_SYSTEM_PROMPT
    assert "rising estimates have tended to predict returns" in PICKS_SYSTEM_PROMPT
