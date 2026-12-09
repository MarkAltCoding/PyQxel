"""Tests for the state a Claude check on a run starts from: the run's plan and every
earlier Claude check followed, with the money a check's sale frees held as cash."""

from datetime import date, datetime, timezone
from uuid import uuid4

import pandas as pd
import pytest

from app.models.checks import CheckAdvice, PicksCheck
from app.stats.check_state import check_state
from tests.test_picks import PICKS, REPORT, screener  # noqa: F401
from tests.test_picks_performance import CLOSES, _picks

BARS = {
    symbol: pd.DataFrame(
        {"Open": CLOSES[symbol] - 1, "High": CLOSES[symbol] + 1, "Low": CLOSES[symbol] - 2}
    ).assign(Close=CLOSES[symbol])
    for symbol in CLOSES.columns
}


def _check(day: date, kind: str, *advice: CheckAdvice, made: int = 0) -> PicksCheck:
    return PicksCheck(
        id=uuid4(),
        picks_id=uuid4(),
        created_at=datetime(2026, 11, 17 + made, 22, tzinfo=timezone.utc),
        market_day=day,
        kind=kind,  # type: ignore[arg-type]
        advice=list(advice),
    )


def test_with_no_checks_the_state_is_the_plan_as_scored() -> None:
    picks = _picks(datetime(2026, 11, 17, 15, tzinfo=timezone.utc))

    state = check_state(picks, CLOSES, "SPY", date(2026, 11, 19), BARS, [])

    shares = {h.symbol: h.share for h in state.holdings}
    assert shares["BIG"] > shares["CHEAP"] > 0
    assert state.earlier == [] and state.as_of == date(2026, 11, 19)
    assert state.days_left > 300


def test_a_sell_frees_cash_at_the_next_open_and_automatic_checks_change_nothing() -> None:
    picks = _picks(datetime(2026, 11, 17, 15, tzinfo=timezone.utc))
    sell = CheckAdvice(symbol="CHEAP", action="sell", reason="Its thesis broke.")
    checks = [
        _check(date(2026, 11, 17), "claude", sell),
        _check(date(2026, 11, 18), "automatic", made=1),
    ]

    state = check_state(picks, CLOSES, "SPY", date(2026, 11, 19), BARS, checks)
    plain = check_state(picks, CLOSES, "SPY", date(2026, 11, 19), BARS, checks[1:])

    cheap = next(h for h in state.holdings if h.symbol == "CHEAP")
    assert cheap.status == "check_sold" and cheap.share == 0
    assert state.earlier[0].sold_on == date(2026, 11, 18)
    assert state.earlier[0].price == pytest.approx(44.0), "the 18th's open"
    assert state.cash > plain.cash
    # Sold at 44 rather than held to 40: the run did better.
    assert state.total_return is not None and plain.total_return is not None
    assert state.total_return > plain.total_return - 1e-9


def test_a_trim_keeps_part_and_a_sale_not_yet_open_is_pending() -> None:
    picks = _picks(datetime(2026, 11, 17, 15, tzinfo=timezone.utc))
    trim = CheckAdvice(symbol="BIG", action="trim", reason="Too large.", target_weight=0.2)
    late = CheckAdvice(symbol="STEADY", action="sell", reason="Dull.")
    checks = [
        _check(date(2026, 11, 17), "claude", trim),
        _check(date(2026, 11, 19), "claude", late),
    ]

    state = check_state(picks, CLOSES, "SPY", date(2026, 11, 19), BARS, checks)

    big = next(h for h in state.holdings if h.symbol == "BIG")
    assert big.status == "held" and 0 < big.share < 0.5
    steady = next(h for h in state.holdings if h.symbol == "STEADY")
    assert steady.status == "held", "the 20th's open has not come"
    assert [e.sold_on for e in state.earlier] == [date(2026, 11, 18), None]
