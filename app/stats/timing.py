"""About how long each stage of an AI report takes, before anything is measured.

A report runs in stages, one after another: Claude's first pass over the whole screener
(when chosen), gathering the data (whose time the wait sets), web search (when chosen),
and Claude's writing. Gathering's time is worked out from the requests it sends; the
stages Claude runs are estimated here from what the models usually take. Each estimate
is then corrected by what recent runs of the same stage took
(:func:`app.db.timings.timing_factor`), so the times the app shows follow the real ones.
"""

import math
import statistics
from collections.abc import Sequence
from typing import Literal

ReportKind = Literal["report", "picks", "review"]
"""The AI reports whose times are shown: a stock report, a list of picks, and a review."""

WRITING_SECONDS: dict[ReportKind, int] = {"report": 75, "picks": 210, "review": 180}
"""About how long Claude takes to think through and write each kind at medium effort on
the main model, from when its data is ready: a list of picks or a review weighs many more
securities and writes more than a stock report does."""

WHOLE_SCREENER_FACTOR: float = 1.3
"""How much longer the writing takes when the whole screener's shortlist is weighed too."""

EFFORT_FACTORS: dict[str, float] = {
    "low": 0.6,
    "medium": 1.0,
    "high": 1.5,
    "xhigh": 2.0,
    "max": 2.6,
}
"""How much longer an effort setting makes Claude think than medium does."""

WEB_SEARCH_SECONDS: int = 75
"""About how long the web search takes: several searches, then a short briefing."""

FACTOR_RANGE: tuple[float, float] = (0.33, 4.0)
"""The least and most a measured correction may scale an estimate by, so one odd run (a
slow network, an outage) cannot swing the times shown."""

MIN_SAMPLES: int = 3
"""Runs of a stage measured before their correction is used."""


def writing_seconds(kind: ReportKind, effort: str, whole_screener: bool = False) -> int:
    """About how long Claude takes to write ``kind`` at ``effort``, before correction."""
    seconds = WRITING_SECONDS[kind] * EFFORT_FACTORS.get(effort, 1.0)
    if whole_screener:
        seconds *= WHOLE_SCREENER_FACTOR
    return round(seconds)


def correction(ratios: Sequence[float]) -> float:
    """The factor to scale an estimate by, from recent runs' ratios of time taken to time
    estimated: their median, within :data:`FACTOR_RANGE`; 1 until :data:`MIN_SAMPLES` runs
    are known."""
    usable = [ratio for ratio in ratios if ratio > 0 and math.isfinite(ratio)]
    if len(usable) < MIN_SAMPLES:
        return 1.0
    low, high = FACTOR_RANGE
    return min(max(statistics.median(usable), low), high)
