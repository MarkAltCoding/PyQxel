"""PyQxel's scorecard of a routine's recent lists, for the handoff to the next list.

Measured by the app from each list's kept outcome (against SPY, counting the whole
portfolio) and its kept trades (:mod:`app.stats.picks_taxes`): returns beyond the S&P 500
with a noise band, planned turnover, how often outcomes fell outside Claude's upside and
downside, and how the names sold did against those bought over the next four weeks. A
check on habits across many periods, never a verdict on one; the twin is left out, as it
is for the person's record, not for Claude.
"""

import math
import statistics
from collections.abc import Sequence

import pandas as pd

from app.models.picks import PicksPerformance, PicksScorecard
from app.stats.picks_taxes import ListTrades

SCORECARD_LISTS: int = 13
"""The most recent lists a scorecard counts: about a quarter of weekly lists."""

FOLLOW_SESSIONS: int = 20
"""Four weeks of trading sessions, over which the names sold and bought are compared."""

MIN_CORRELATED: int = 5
"""Picks needed before the correlation of expected and realized returns is given."""


def _mean(values: Sequence[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def follow_symbols(trades: ListTrades) -> tuple[list[str], list[str]]:
    """The names a list sold and those it newly bought (not held before it)."""
    sold = sorted({t.symbol for t in trades.trades if t.side == "sell"})
    held = set(trades.held)
    bought = sorted({t.symbol for t in trades.trades if t.side == "buy" and t.symbol not in held})
    return sold, bought


def _follow_return(closes: pd.DataFrame, symbol: str, start: pd.Timestamp) -> float | None:
    """``symbol``'s return over :data:`FOLLOW_SESSIONS` sessions from the close on
    ``start``, or ``None`` before they have passed or without prices."""
    if symbol not in closes.columns:
        return None
    series = closes[symbol].dropna()
    at = int(series.index.searchsorted(start))
    if at >= len(series) or series.index[at] != start or at + FOLLOW_SESSIONS >= len(series):
        return None
    first, last = float(series.iloc[at]), float(series.iloc[at + FOLLOW_SESSIONS])
    return last / first - 1 if first > 0 else None


def scorecard(
    lists: Sequence[tuple[PicksPerformance, ListTrades | None]],
    closes: pd.DataFrame | None = None,
) -> PicksScorecard:
    """The scorecard of ``lists`` (each one's performance against SPY and its trades,
    oldest first), those whose period is over; ``closes``, the daily closes of the names
    they sold and bought, gives the trades' follow-up."""
    ended = [(p, t) for p, t in lists if p.ended][-SCORECARD_LISTS:]
    excess = [p.excess_return for p, _ in ended if p.excess_return is not None]
    turnover = [p.turnover for p, _ in ended if p.turnover is not None]
    above = below = ranged = 0
    pairs: list[tuple[float, float]] = []
    sold_returns: list[float] = []
    bought_returns: list[float] = []
    follow_lists = 0
    for performance, trades in ended:
        if trades is None:
            continue
        realized = {
            row.symbol.upper(): row.gain
            for row in performance.picks
            if row.source == "pick" and row.status in ("held", "sold") and row.gain is not None
        }
        for expected in trades.ranges:
            gain = realized.get(expected.symbol)
            if gain is None:
                continue
            if expected.upside is not None and expected.downside is not None:
                ranged += 1
                above += gain > expected.upside
                below += gain < expected.downside
            if expected.expected is not None:
                pairs.append((expected.expected, gain))
        if closes is None or performance.start is None:
            continue
        start = pd.Timestamp(performance.start)
        sold, bought = follow_symbols(trades)
        found_sold = [r for s in sold if (r := _follow_return(closes, s, start)) is not None]
        found_bought = [r for s in bought if (r := _follow_return(closes, s, start)) is not None]
        if found_sold or found_bought:
            follow_lists += 1
            sold_returns += found_sold
            bought_returns += found_bought
    correlation = None
    if len(pairs) >= MIN_CORRELATED:
        try:
            value = statistics.correlation([a for a, _ in pairs], [b for _, b in pairs])
            correlation = round(value, 6) if math.isfinite(value) else None
        except statistics.StatisticsError:
            correlation = None
    return PicksScorecard(
        lists=len(ended),
        excess=_mean(excess),
        noise=(
            round(2 * statistics.stdev(excess) / math.sqrt(len(excess)), 6)
            if len(excess) >= 2
            else None
        ),
        turnover=_mean(turnover),
        ranged_picks=ranged,
        above_upside=round(above / ranged, 6) if ranged else None,
        below_downside=round(below / ranged, 6) if ranged else None,
        limit_correlation=correlation,
        follow_lists=follow_lists,
        sold_return=_mean(sold_returns),
        bought_return=_mean(bought_returns),
    )
