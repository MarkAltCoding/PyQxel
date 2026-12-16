"""A list of Claude's Picks' outcome, kept once its holding period is over.

Measuring stops at the period's end, so an ended list's performance never changes again.
It is then stored small, in ``claude_picks.outcome``, beside the list's full record, and a
record over years reads that alone instead of every list whole. Each way of measuring a
list (its benchmark, its scope, and whether its Claude checks adjust it) is kept apart,
under :func:`variant_key`, with the trading days' gains the record chains.

Freezing must never happen early: a list is frozen only when its period is over, every
pick and sale is priced, the benchmark's prices already reach past the period's last
session (so that session's close is final), and the Treasury bill returns its ratios are
measured against were found. Until then it is measured afresh each time. Nothing here
reads the database or fetches prices.
"""

import math
from dataclasses import dataclass
from datetime import date
from typing import Any

import pandas as pd
from pydantic import ValidationError

from app.models.picks import PicksBenchmark, PicksPerformance, PicksResponse, PicksScope

OUTCOME_VERSION: int = 1
"""The way outcomes are measured and stored; one kept under another version is measured
again, so a change to how lists are measured reaches the lists already frozen."""


ABSENT: dict[str, Any] = {"version": OUTCOME_VERSION, "absent": True}
"""What is kept for a list measured with nothing to measure: a twin it has none of, since
none of its candidates has a score to rank by. Final from the start, since the list's
candidates never change."""


def is_absent(stored: object) -> bool:
    """Whether ``stored`` is :data:`ABSENT` under the current version."""
    return (
        isinstance(stored, dict)
        and stored.get("version") == OUTCOME_VERSION
        and stored.get("absent") is True
    )


def variant_key(benchmark: PicksBenchmark, scope: PicksScope, include_checks: bool) -> str:
    """The name one way of measuring a list is kept under in its outcome."""
    return f"{benchmark}|{scope}|{'checks' if include_checks else 'plan'}"


@dataclass(frozen=True)
class Outcome:
    """A list measured one way: its performance, as the performance routes answer it, and
    each trading day's gain since its start (columns ``picks`` and ``benchmark``), which a
    record runs side by side with other lists'."""

    performance: PicksPerformance
    gains: pd.DataFrame
    horizon_weeks: float | None = None
    """The list's holding period in weeks, for a record's turnover over a year."""


def _number(value: object) -> float | None:
    if value is None:
        return None
    number = float(value)  # type: ignore[arg-type]
    return number if math.isfinite(number) else None


def frozen(outcome: Outcome) -> dict[str, Any]:
    """``outcome`` as stored: its performance and its daily gains as columns of plain
    numbers, missing ones as null."""
    gains = outcome.gains
    days = [pd.Timestamp(day).date().isoformat() for day in gains.index]
    return {
        "version": OUTCOME_VERSION,
        "performance": outcome.performance.model_dump(mode="json"),
        "horizon_weeks": outcome.horizon_weeks,
        "days": days,
        "picks": [_number(v) for v in gains["picks"]] if "picks" in gains else [],
        "benchmark": [_number(v) for v in gains["benchmark"]] if "benchmark" in gains else [],
    }


def thawed(stored: object) -> Outcome | None:
    """The outcome ``stored`` holds, or ``None`` when it holds none, was kept under another
    :data:`OUTCOME_VERSION`, or cannot be read (then the list is measured again)."""
    if not isinstance(stored, dict) or stored.get("version") != OUTCOME_VERSION:
        return None
    try:
        performance = PicksPerformance.model_validate(stored["performance"])
        days = pd.to_datetime(list(stored.get("days") or []))
        columns: dict[str, list[float]] = {}
        for name in ("picks", "benchmark"):
            values = list(stored.get(name) or [])
            if values:
                if len(values) != len(days):
                    return None
                columns[name] = [math.nan if v is None else float(v) for v in values]
        gains = pd.DataFrame(columns, index=days, dtype=float)
        weeks = stored.get("horizon_weeks")
        return Outcome(performance, gains, None if weeks is None else float(weeks))
    except KeyError, TypeError, ValueError, ValidationError:
        return None


def _priced_through(closes: pd.DataFrame, symbol: str, last: date) -> bool:
    """Whether ``closes`` has a price for ``symbol`` on or before ``last``."""
    if symbol not in closes:
        return False
    known = closes[symbol].dropna()
    return not known[known.index <= pd.Timestamp(last)].empty


def ready_to_freeze(
    picks: PicksResponse,
    outcome: Outcome,
    closes: pd.DataFrame,
    cash_known: bool,
) -> bool:
    """Whether ``outcome``, measured from ``closes``, is final and may be kept for good:
    the period is over, measured to its last close (not to the next open), its return and
    the benchmark's are known, no pick, check buy, or sale went unpriced, the benchmark's
    ``closes`` already reach a session after the period's end, and ``cash_known`` (the
    Treasury bill returns the ratios use were found)."""
    performance = outcome.performance
    if not performance.ended or performance.through_next_open or not cash_known:
        return False
    if performance.total_return is None or performance.benchmark_return is None:
        return False
    # A check's buy given no money has no gain, and never will.
    if any(p.status == "unpriced" or (p.gain is None and p.weight > 0) for p in performance.picks):
        return False
    last = performance.ends_on
    benchmark = performance.benchmark
    if benchmark not in closes:
        return False
    after = closes[benchmark].dropna()
    if after[after.index > pd.Timestamp(last)].empty:
        return False
    return all(_priced_through(closes, sell.symbol.upper(), last) for sell in picks.report.sells)
