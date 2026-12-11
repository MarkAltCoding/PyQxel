"""Tests for the state a Claude check on a run starts from (the run's plan and every
earlier Claude check followed) and for the run's performance adjusted by its checks,
which follow the same rules day by day."""

from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4

import pandas as pd
import pytest

from app.models.checks import CheckAdvice, CheckBuy, PicksCheck
from app.models.picks import PickOrder
from app.stats.check_state import check_state, with_checks
from app.stats.picks_performance import track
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


def _buy(symbol: str, weight: float, limit: float | None = None) -> CheckBuy:
    order = (
        PickOrder(order_type="market", time_in_force="day", if_unfilled="skip")
        if limit is None
        else PickOrder(
            order_type="limit", limit_price=limit, time_in_force="gtc", if_unfilled="skip"
        )
    )
    return CheckBuy(symbol=symbol, kind="candidate", weight=weight, reason="Cheap.", order=order)


def test_a_sales_money_buys_what_the_check_suggested_as_a_list_buys() -> None:
    picks = _picks(datetime(2026, 11, 17, 15, tzinfo=timezone.utc))
    sell = CheckAdvice(symbol="CHEAP", action="sell", reason="Its thesis broke.")
    check = _check(date(2026, 11, 17), "claude", sell).model_copy(
        update={"buys": [_buy("SPY", 0.2), _buy("STEADY", 0.05, limit=1.0)]}
    )

    state = check_state(picks, CLOSES, "SPY", date(2026, 11, 19), BARS, [check])
    plain = check_state(
        picks, CLOSES, "SPY", date(2026, 11, 19), BARS, [check.model_copy(update={"buys": []})]
    )

    bought = [h for h in state.holdings if h.source == "check_buy"]
    spy = next(h for h in bought if h.symbol == "SPY")
    assert spy.status == "held" and spy.filled_on == date(2026, 11, 18) and spy.share > 0
    assert spy.bought_after == date(2026, 11, 17)
    missed = next(h for h in bought if h.symbol == "STEADY")
    assert missed.share == 0 and missed.status != "held", "a limit far below never fills"
    assert state.cash < plain.cash, "the filled buy took cash; the missed one gave it back"


def test_a_buy_waits_while_its_session_has_not_come() -> None:
    picks = _picks(datetime(2026, 11, 17, 15, tzinfo=timezone.utc))
    check = _check(date(2026, 11, 19), "claude").model_copy(update={"buys": [_buy("SPY", 0.05)]})

    state = check_state(picks, CLOSES, "SPY", date(2026, 11, 19), BARS, [check])

    spy = next(h for h in state.holdings if h.source == "check_buy")
    assert spy.status == "waiting" and spy.share == 0


def _run_with_checks() -> tuple[Any, list[PicksCheck]]:
    """A run checked twice: the first check sells CHEAP and puts the money in a market buy
    of SPY that fills and a limit buy of STEADY that misses; the second trims BIG and
    holds what that frees as cash."""
    picks = _picks(datetime(2026, 11, 17, 15, tzinfo=timezone.utc))
    sell = CheckAdvice(symbol="CHEAP", action="sell", reason="Its thesis broke.")
    trim = CheckAdvice(symbol="BIG", action="trim", reason="Too large.", target_weight=0.2)
    first = _check(date(2026, 11, 17), "claude", sell).model_copy(
        update={"buys": [_buy("SPY", 0.15), _buy("STEADY", 0.05, limit=1.0)]}
    )
    second = _check(date(2026, 11, 18), "claude", trim, made=1)
    return picks, [first, _check(date(2026, 11, 18), "automatic", made=1), second]


def test_unticked_the_performance_is_the_plan_alone() -> None:
    picks, checks = _run_with_checks()

    plain = track(picks, CLOSES, "SPY", date(2026, 11, 19), BARS)
    none, _ = with_checks(picks, CLOSES, "SPY", date(2026, 11, 19), BARS, [])
    automatic, _ = with_checks(picks, CLOSES, "SPY", date(2026, 11, 19), BARS, checks[1:2])

    assert all(p.source == "pick" and p.status != "check_sold" for p in plain.picks)
    assert plain.check_marks == [] and not plain.include_checks
    for adjusted in (none, automatic):
        assert adjusted.total_return == plain.total_return
        assert adjusted.series == plain.series and adjusted.check_marks == []


def test_ticked_the_plan_follows_every_checks_sales_and_buys() -> None:
    picks, checks = _run_with_checks()
    today = date(2026, 11, 19)

    plain = track(picks, CLOSES, "SPY", today, BARS)
    adjusted, gains = with_checks(picks, CLOSES, "SPY", today, BARS, checks)

    rows = {(p.source, p.symbol): p for p in adjusted.picks}
    cheap = rows[("pick", "CHEAP")]
    assert cheap.status == "check_sold" and cheap.sold_on == date(2026, 11, 18)
    # Sold at the 18th's open, 44, against 50 at the start, and held as cash after.
    assert cheap.gain == pytest.approx(44 / 50 - 1)
    big = rows[("pick", "BIG")]
    assert big.status == "held" and big.gain is not None
    assert (
        big.gain < (next(p.gain for p in plain.picks if p.symbol == "BIG") or 0.0) - 1e-9
    ), "part sold at the 19th's open, 129, below its close of 130"
    spy = rows[("check_buy", "SPY")]
    assert spy.status == "held" and spy.filled_on == date(2026, 11, 18)
    assert spy.start_price == pytest.approx(407.0) and spy.bought_after == date(2026, 11, 17)
    assert spy.gain == pytest.approx(412 / 407 - 1, abs=1e-6)
    steady = rows[("check_buy", "STEADY")]
    assert steady.status == "not_filled" and steady.gain == pytest.approx(0.0)
    assert [(m.symbol, m.action, m.date.day) for m in adjusted.check_marks] == [
        ("CHEAP", "sell", 18),
        ("SPY", "buy", 18),
        ("BIG", "trim", 19),
    ]
    # Every row's contribution adds up to the total, check buys included.
    assert sum(p.contribution or 0.0 for p in adjusted.picks) == pytest.approx(
        adjusted.total_return, abs=1e-5
    )
    assert adjusted.series[-1].picks == pytest.approx(adjusted.total_return, abs=1e-6)
    assert gains["picks"].iloc[0] == pytest.approx(0.0), "nothing changes before a check"
    assert adjusted.notice and "Adjusted by 2 Claude checks" in adjusted.notice


def test_the_adjusted_performance_and_the_state_agree_on_the_last_day() -> None:
    picks, checks = _run_with_checks()
    today = date(2026, 11, 19)

    adjusted, _ = with_checks(picks, CLOSES, "SPY", today, BARS, checks)
    state = check_state(picks, CLOSES, "SPY", today, BARS, checks)

    assert state.total_return == pytest.approx(adjusted.total_return, abs=1e-4)
    held = {(h.source, h.symbol): h.share for h in state.holdings if h.share > 0}
    assert set(held) == {("pick", "BIG"), ("pick", "STEADY"), ("check_buy", "SPY")}
    assert state.cash > 0, "the trim's money and what the missed buy gave back"
    assert sum(held.values()) + state.cash == pytest.approx(1.0, abs=1e-3)


def test_the_state_says_when_the_period_ends_and_each_picks_own_exit() -> None:
    """A check on the Thursday of a period that ends on Friday has one session left, and
    what the plan sells at the end goes at Monday's open, after the weekend's gap."""
    picks = _picks(datetime(2026, 11, 17, 15, tzinfo=timezone.utc))
    picks.context.holding_until = datetime(2026, 11, 20, 21, tzinfo=timezone.utc)
    kept = picks.report.picks[0].symbol
    picks.report.picks[0] = picks.report.picks[0].model_copy(
        update={"sell_at_end": False, "exit": "Hold until the March earnings report."}
    )

    state = check_state(picks, CLOSES, "SPY", date(2026, 11, 19), BARS, [])

    assert state.ends_on == date(2026, 11, 20)
    assert state.sessions_left == 1
    assert state.sold_at == date(2026, 11, 23)
    plans = {h.symbol: (h.sell_at_end, h.exit) for h in state.holdings}
    assert plans[kept] == (False, "Hold until the March earnings report.")
    assert all(sell for symbol, (sell, _) in plans.items() if symbol != kept)
