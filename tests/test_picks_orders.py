"""Tests for the orders behind Claude's Picks: how they are settled when the picks are made,
and whether, when, and at what price daily bars say each would have filled."""

from datetime import date, datetime, timezone

import pandas as pd
import pytest

from app.models.picks import Pick, PickAlternative, PickOrder
from app.stats.picks_orders import (
    bought_at_open,
    replay,
    sessions_after,
    settle_order,
    settle_orders,
)
from app.stats.picks_performance import track
from tests.test_picks_performance import CLOSES, _picks

DAYS = pd.to_datetime(["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20"])


def _bars(
    opens: list[float], highs: list[float], lows: list[float], closes: list[float]
) -> pd.DataFrame:
    return pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes}, index=DAYS[: len(opens)]
    )


def _limit(price: float, **changes: object) -> PickOrder:
    fields: dict[str, object] = {
        "order_type": "limit",
        "limit_price": price,
        "time_in_force": "gtc",
        "good_for_days": 3,
        "if_unfilled": "skip",
        "cancel_after": date(2026, 11, 18),
    }
    fields.update(changes)
    return PickOrder.model_validate(fields)


def test_a_limit_fills_only_when_the_low_reaches_it_at_the_limit() -> None:
    bars = _bars([100, 99, 98, 97], [101, 100, 99, 99], [99, 98.5, 96, 95], [100, 99, 97, 98])

    played = replay(_limit(97.0), bars, date(2026, 11, 16), date(2026, 11, 19))

    assert played is not None and played.status == "held"
    assert played.filled_on == date(2026, 11, 18) and played.fill_price == 97.0
    assert list(played.value) == pytest.approx([1.0, 1.0, 1.0, 98 / 97])


def test_a_gap_below_the_limit_fills_at_the_open() -> None:
    bars = _bars([100, 95], [101, 96], [99, 94], [100, 95])

    played = replay(_limit(97.0), bars, date(2026, 11, 16), date(2026, 11, 17))

    assert played is not None and played.fill_price == 95.0


def test_an_order_that_never_fills_leaves_the_money_in_cash() -> None:
    bars = _bars([100, 101, 102, 103], [101, 102, 103, 104], [99.5, 100, 101, 102], [100] * 4)

    played = replay(_limit(97.0), bars, date(2026, 11, 16), date(2026, 11, 19))

    assert played is not None and played.status == "not_filled" and played.filled_on is None
    assert set(played.value) == {1.0}
    assert "stayed in cash" in (played.note or "")


def test_an_order_still_open_is_waiting() -> None:
    bars = _bars([100, 101], [101, 102], [99.5, 100], [100, 101])

    played = replay(_limit(97.0), bars, date(2026, 11, 16), date(2026, 11, 17))

    assert played is not None and played.status == "waiting"


def test_an_order_whose_last_session_has_closed_is_no_longer_open() -> None:
    """With bars through the order's last day, its last close has passed: it is not "open
    until the close" any more. A market fallback waits for the next open; a skip is done."""
    bars = _bars([100, 101, 102], [101, 102, 103], [99.5, 100, 101], [100, 101, 102])

    fallback = replay(
        _limit(97.0, if_unfilled="buy_at_market"), bars, date(2026, 11, 16), date(2026, 11, 18)
    )
    skipped = replay(_limit(97.0), bars, date(2026, 11, 16), date(2026, 11, 18))

    assert fallback is not None and fallback.status == "waiting"
    assert "at market at the next open" in (fallback.note or "")
    assert "unfilled so far" not in (fallback.note or "")
    assert skipped is not None and skipped.status == "not_filled"
    assert "stayed in cash" in (skipped.note or "")


def test_the_contingency_buys_at_the_next_open_after_the_order_is_canceled() -> None:
    bars = _bars([100, 101, 102, 103], [101, 102, 103, 105], [99.5, 100, 101, 102], [100] * 4)

    played = replay(
        _limit(97.0, if_unfilled="buy_at_market"), bars, date(2026, 11, 16), date(2026, 11, 19)
    )

    assert played is not None and played.status == "held"
    assert played.filled_on == date(2026, 11, 19) and played.fill_price == 103.0


def _instead(switch_above: float | None = 105.0, symbol: str = "ALT") -> PickAlternative:
    return PickAlternative(
        symbol=symbol, name="Alt Inc.", reason="Nearly as good.", switch_above=switch_above
    )


def test_a_gap_up_past_the_switch_buys_the_alternative_at_that_open() -> None:
    bars = _bars(
        [100, 106, 107, 108], [101, 107, 108, 109], [99.5, 105, 106, 107], [100, 106, 107, 108]
    )
    other = _bars([50, 51, 52, 53], [51, 52, 53, 54], [49, 50, 51, 52], [50, 52, 54, 55])

    played = replay(
        _limit(98.0, instead=_instead()),
        bars,
        date(2026, 11, 16),
        date(2026, 11, 19),
        alternative=other,
    )

    assert played is not None and played.status == "held" and played.switched_to == "ALT"
    assert played.filled_on == date(2026, 11, 17) and played.fill_price == 51.0
    assert list(played.value) == pytest.approx([1.0, 52 / 51, 54 / 51, 55 / 51])
    assert "opened at $106.00" in (played.note or "")


def test_an_unfilled_order_with_an_alternative_buys_it_at_the_next_open() -> None:
    # The pick drifts up without reaching the switch, so the order ends unfilled.
    bars = _bars([100, 101, 102, 103], [101, 102, 103, 104], [99.5, 100, 101, 102], [100] * 4)
    other = _bars([50, 51, 52, 53], [51, 52, 53, 54], [49, 50, 51, 52], [50, 52, 54, 56])

    played = replay(
        _limit(97.0, instead=_instead()),
        bars,
        date(2026, 11, 16),
        date(2026, 11, 19),
        alternative=other,
    )

    assert played is not None and played.switched_to == "ALT"
    assert played.filled_on == date(2026, 11, 19) and played.fill_price == 53.0


def test_an_order_that_fills_before_the_switch_never_buys_the_alternative() -> None:
    bars = _bars([100, 106], [101, 107], [97, 105], [100, 106])
    other = _bars([50, 51], [51, 52], [49, 50], [50, 52])

    played = replay(
        _limit(98.0, instead=_instead()),
        bars,
        date(2026, 11, 16),
        date(2026, 11, 17),
        alternative=other,
    )

    assert played is not None and played.switched_to is None and played.fill_price == 98.0


def _pick(symbol: str, order: PickOrder) -> Pick:
    return Pick.model_validate(
        {
            "symbol": symbol,
            "name": symbol,
            "kind": "stock",
            "conviction": "medium",
            "weight": 0.5,
            "thesis": "t",
            "risk": "r",
            "entry": "e",
            "exit": "x",
            "order": order,
        }
    )


def test_settling_keeps_only_an_alternative_that_can_be_bought() -> None:
    first, last = date(2026, 11, 16), date(2026, 11, 20)
    prices = {"A": 100.0, "B": 50.0, "ALT": 20.0, "OWN": 30.0}
    picks = [
        # A sane alternative; its switch just above the price and limit is kept.
        _pick("A", _limit(101.0, if_unfilled="buy_at_market", instead=_instead(101.01, "alt"))),
        # Another pick's alternative already, so dropped.
        _pick("B", _limit(49.0, instead=_instead(52.0, "ALT"))),
    ]

    a, b = settle_orders(picks, prices, first, last, held=["OWN"])

    assert a.order is not None and a.order.instead is not None
    assert (a.order.instead.symbol, a.order.instead.switch_above) == ("ALT", 101.01)
    assert a.order.if_unfilled == "skip"
    assert b.order is not None and b.order.instead is None

    # A held security, a pick, an unknown ticker, and a market order get none; a switch
    # under the price is dropped, leaving the switch at cancellation.
    for symbol in ("OWN", "B", "ZZZ"):
        settled = settle_order(
            _limit(98.0, instead=_instead(104.0, symbol)), 100.0, first, last, {"ALT"}
        )
        assert settled.instead is None
    market = PickOrder(
        order_type="market", time_in_force="day", if_unfilled="skip", instead=_instead()
    )
    assert settle_order(market, 100.0, first, last, {"ALT"}).instead is None
    low = settle_order(_limit(98.0, instead=_instead(99.0)), 100.0, first, last, {"ALT"})
    assert low.instead is not None and low.instead.switch_above is None


def test_a_stop_loss_sells_on_a_later_session_and_a_gap_down_sells_at_the_open() -> None:
    order = _limit(100.0, stop_loss=95.0)
    bars = _bars([100, 99, 90, 92], [101, 100, 91, 95], [99, 96, 89, 91], [100, 98, 90, 93])

    played = replay(order, bars, date(2026, 11, 16), date(2026, 11, 19))

    assert played is not None and played.status == "sold" and played.sold_by == "stop_loss"
    assert played.sold_on == date(2026, 11, 18) and played.exit_price == 90.0
    assert list(played.value)[-2:] == pytest.approx([0.9, 0.9])


def test_a_session_reaching_both_exits_sells_at_the_stop_loss() -> None:
    order = _limit(100.0, stop_loss=95.0, take_profit=110.0)
    bars = _bars([100, 100], [101, 111], [99, 94], [100, 100])

    played = replay(order, bars, date(2026, 11, 16), date(2026, 11, 17))

    assert played is not None and played.sold_by == "stop_loss" and played.exit_price == 95.0


def test_a_stop_limit_buys_once_the_price_reaches_the_stop() -> None:
    order = _limit(106.0, order_type="stop_limit", stop_price=105.0)
    bars = _bars([100, 103, 104], [102, 104, 107], [99, 102, 103], [101, 103, 106])

    played = replay(order, bars, date(2026, 11, 16), date(2026, 11, 18))

    assert played is not None and played.filled_on == date(2026, 11, 18)
    assert played.fill_price == 105.0


MARKET_BUY = {
    "order_type": "market",
    "time_in_force": "day",
    "if_unfilled": "skip",
    "cancel_after": date(2026, 11, 16),
}


def test_a_buy_at_the_open_is_watched_the_whole_day() -> None:
    order = PickOrder.model_validate({**MARKET_BUY, "stop_loss": 95.0, "take_profit": 110.0})
    first = date(2026, 11, 16)

    # The stop-loss is reached the day of the buy.
    stopped = replay(order, _bars([100, 97], [101, 98], [94, 96], [96, 97]), first, first)
    # Both levels: the stop-loss, unless it opened above the target.
    both = replay(order, _bars([100], [111], [94], [100]), first, first)
    gapped = replay(order, _bars([112], [113], [94], [100]), first, first)
    # Bought at the close, during the session, nothing that day came after it.
    at_close = replay(
        order, _bars([100, 97], [101, 98], [94, 96], [96, 97]), first, date(2026, 11, 17), 1.0, True
    )

    assert stopped is not None and stopped.status == "sold" and stopped.sold_on == first
    assert stopped.exit_price == 95.0 and list(stopped.value) == pytest.approx([0.95])
    assert both is not None and both.sold_by == "stop_loss" and both.exit_price == 95.0
    assert gapped is not None and gapped.sold_by == "take_profit" and gapped.exit_price == 112.0
    assert at_close is not None and at_close.status == "held" and at_close.fill_price == 96.0
    assert list(at_close.value) == pytest.approx([1.0, 97 / 96])


def test_a_limit_filled_at_the_open_on_a_gap_is_watched_the_whole_day() -> None:
    order = _limit(101.0, stop_loss=95.0, take_profit=110.0)

    played = replay(order, _bars([100], [111], [99], [104]), date(2026, 11, 16), date(2026, 11, 16))

    assert played is not None and played.fill_price == 100.0
    assert played.sold_by == "take_profit" and played.exit_price == 110.0


def test_a_limit_filled_during_the_day_counts_only_what_came_after_the_fill() -> None:
    order = _limit(100.0, stop_loss=95.0, take_profit=110.0)
    first = date(2026, 11, 16)

    def played(high: float, low: float, close: float) -> tuple[str | None, float | None]:
        found = replay(order, _bars([102], [high], [low], [close]), first, first)
        assert found is not None and found.fill_price == 100.0
        return found.sold_by, found.exit_price

    # The price fell through the limit to the stop-loss: the stop came after the fill.
    assert played(103, 94, 96) == ("stop_loss", 95.0)
    # A close above the target: it rose there after the fill.
    assert played(112, 99, 111) == ("take_profit", 110.0)
    # A high above the target but a close below it may have come before the fill.
    assert played(112, 99, 105) == (None, None)
    # Both: the stop-loss.
    assert played(112, 94, 111) == ("stop_loss", 95.0)


def test_a_stop_limit_filled_during_the_day_counts_only_the_close() -> None:
    order = _limit(
        106.0, order_type="stop_limit", stop_price=105.0, stop_loss=100.0, take_profit=108.0
    )
    first = date(2026, 11, 16)

    def played(high: float, low: float, close: float) -> tuple[str | None, float | None]:
        found = replay(order, _bars([103], [high], [low], [close]), first, first)
        assert found is not None and found.fill_price == 105.0
        return found.sold_by, found.exit_price

    # The morning's low may have come before the stop set the order off.
    assert played(107, 95, 106) == (None, None)
    assert played(107, 95, 99) == ("stop_loss", 100.0)
    assert played(109, 102, 108.5) == ("take_profit", 108.0)


def test_money_bought_at_the_next_open_or_in_the_alternative_is_watched_that_day() -> None:
    unfilled = _limit(97.0, if_unfilled="buy_at_market", stop_loss=95.0)
    bars = _bars([100, 101, 102, 100], [101, 102, 103, 101], [99.5, 100, 101, 94], [100] * 4)

    bought = replay(unfilled, bars, date(2026, 11, 16), date(2026, 11, 19))

    assert bought is not None and bought.filled_on == date(2026, 11, 19)
    assert bought.sold_by == "stop_loss" and bought.sold_on == date(2026, 11, 19)
    assert bought.exit_price == 95.0

    # The alternative bought at the open of the switch sells that day at its stop-loss.
    pick = _bars([100, 106], [101, 107], [99.5, 105], [100, 106])
    other = _bars([50, 51], [51, 52], [49, 45], [50, 47])
    switched = replay(
        _limit(98.0, instead=_instead()),
        pick,
        date(2026, 11, 16),
        date(2026, 11, 17),
        alternative=other,
        alternative_exits=(46.0, None),
    )

    assert switched is not None and switched.switched_to == "ALT"
    assert switched.sold_on == date(2026, 11, 17) and switched.exit_price == 46.0


def test_money_from_a_late_sale_is_watched_from_the_open_it_buys_at() -> None:
    bars = _bars([100, 100, 98], [101, 101, 99], [99, 94, 97], [100, 97, 98])

    curve = bought_at_open(bars, bars.index, date(2026, 11, 17), (95.0, None))
    unguarded = bought_at_open(bars, bars.index, date(2026, 11, 17))

    assert curve is not None and list(curve) == pytest.approx([1.0, 0.95, 0.95])
    assert unguarded is not None and list(unguarded) == pytest.approx([1.0, 0.97, 0.98])


def test_settling_turns_slips_into_something_a_broker_takes() -> None:
    first, last = date(2026, 11, 16), date(2026, 12, 31)

    far = settle_order(_limit(20.0), 100.0, first, last)
    assert far.order_type == "market" and far.limit_price is None and far.if_unfilled == "skip"

    wrong_exits = settle_order(_limit(98.0, stop_loss=99.0, take_profit=97.0), 100.0, first, last)
    assert wrong_exits.stop_loss is None and wrong_exits.take_profit is None

    gtc = settle_order(_limit(98.0, good_for_days=5), 100.0, first, last)
    assert gtc.cancel_after == sessions_after(first, 5) == date(2026, 11, 20)

    day = settle_order(_limit(98.0, time_in_force="day"), 100.0, first, last)
    assert day.cancel_after == first and day.good_for_days is None

    assert settle_order(None, 100.0, first, last).order_type == "market"


def test_a_pick_whose_order_never_filled_counts_as_cash_in_the_lists_return() -> None:
    picks = _picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc))
    report = picks.report.model_copy(
        update={
            "picks": [
                (
                    pick.model_copy(update={"order": _limit(50.0, cancel_after=date(2026, 11, 18))})
                    if pick.symbol == "BIG"
                    else pick
                )
                for pick in picks.report.picks
            ]
        }
    )
    picks = picks.model_copy(update={"report": report})
    big = CLOSES["BIG"]
    bars = {"BIG": pd.DataFrame({"Open": big, "High": big, "Low": big, "Close": big})}

    result = track(picks, CLOSES, "SPY", date(2026, 11, 19), bars)

    found = {p.symbol: p for p in result.picks}
    assert found["BIG"].status == "not_filled" and found["BIG"].gain == 0
    assert "BIG was not bought" in (result.notice or "")


def test_a_pick_that_ran_away_is_measured_in_its_alternative() -> None:
    picks = _picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc))
    order = _limit(50.0, cancel_after=date(2026, 11, 18), instead=_instead(None, "STEADY"))
    report = picks.report.model_copy(
        update={
            "picks": [
                pick.model_copy(update={"order": order}) if pick.symbol == "BIG" else pick
                for pick in picks.report.picks
                if pick.symbol != "STEADY"
            ]
        }
    )
    picks = picks.model_copy(update={"report": report})
    big, steady = CLOSES["BIG"], CLOSES["STEADY"]
    bars = {
        "BIG": pd.DataFrame({"Open": big, "High": big, "Low": big, "Close": big}),
        "STEADY": pd.DataFrame({"Open": steady, "High": steady, "Low": steady, "Close": steady}),
    }

    result = track(picks, CLOSES, "SPY", date(2026, 11, 19), bars)

    found = {p.symbol: p for p in result.picks}
    # BIG's order never filled; STEADY was bought at the next open, Nov 19, at 11.
    assert found["BIG"].switched_to == "STEADY" and found["BIG"].status == "held"
    assert found["BIG"].filled_on == date(2026, 11, 19) and found["BIG"].start_price == 11.0
    assert found["BIG"].gain == 0


def test_the_limit_and_the_switch_must_name_one_price() -> None:
    """The switch is where the alternative becomes the better buy, so it sits just above
    the limit: one at or below the limit, or further above it, is dropped."""
    first, last = date(2026, 11, 16), date(2026, 11, 20)

    def switch(limit: float, above: float) -> float | None:
        settled = settle_order(_limit(limit, instead=_instead(above)), 100.0, first, last, {"ALT"})
        assert settled.instead is not None, "the alternative itself is kept"
        return settled.instead.switch_above

    assert switch(101.5, 101.51) == 101.51
    assert switch(101.5, 102.5) == 102.5, "within 1% of the limit"
    assert switch(101.5, 103.0) is None, "more than 1% above the limit"
    assert switch(101.5, 101.5) is None, "at the limit"
    assert switch(98.0, 104.0) is None, "a dip-buying limit and a switch far above it disagree"


def test_a_deadline_gives_up_the_order_and_moves_the_money_at_the_next_open() -> None:
    first, last = date(2026, 11, 16), date(2026, 11, 20)
    order = settle_order(
        _limit(97.0, good_for_days=4, move_after=2, instead=_instead(None)),
        100.0,
        first,
        last,
        {"ALT"},
    )
    assert order.move_after == 2 and order.move_on == date(2026, 11, 17)
    assert order.cancel_after == date(2026, 11, 17), "the order is canceled when it is given up"
    # A deadline past the order's own life changes nothing, and a market order has none.
    late = settle_order(_limit(97.0, good_for_days=2, move_after=5), 100.0, first, last)
    assert late.move_on == late.cancel_after == date(2026, 11, 17)
    market = PickOrder(order_type="market", time_in_force="day", if_unfilled="skip", move_after=2)
    assert settle_order(market, 100.0, first, last).move_on is None

    bars = _bars([100, 101, 102, 103], [101, 102, 103, 104], [99.5, 100, 101, 102], [100] * 4)
    other = _bars([50, 51, 52, 53], [51, 52, 53, 54], [49, 50, 51, 52], [50, 52, 54, 56])
    # A stored order with only move_on set still gives up then, before its cancel_after.
    stored = _limit(97.0, cancel_after=date(2026, 11, 19), move_on=date(2026, 11, 17))
    played = replay(
        stored.model_copy(update={"instead": _instead(None)}),
        bars,
        first,
        date(2026, 11, 19),
        alternative=other,
    )

    assert played is not None and played.switched_to == "ALT"
    assert played.filled_on == date(2026, 11, 18) and played.fill_price == 52.0
    assert "given up unfilled after Nov 17" in (played.note or "")
    assert "lowest it traded while the order was open was $99.50" in (played.note or "")


def test_an_alternative_can_add_the_money_to_another_pick() -> None:
    first, last = date(2026, 11, 16), date(2026, 11, 20)
    prices = {"A": 100.0, "B": 50.0, "ALT": 20.0}
    add = PickAlternative(symbol="b", name="B Inc.", reason="Best home.", kind="add_to_pick")
    picks = [
        _pick("A", _limit(101.0, instead=add.model_copy(update={"switch_above": 101.01}))),
        _pick("B", PickOrder(order_type="market", time_in_force="day", if_unfilled="skip")),
        # A pick cannot add to itself, and a candidate kind cannot name a pick.
        _pick("C", _limit(30.0, instead=add.model_copy(update={"symbol": "C"}))),
        _pick("D", _limit(30.0, instead=_instead(None, "B"))),
    ]
    a, _, c, d = settle_orders(picks, prices | {"C": 30.0, "D": 30.0}, first, last)

    assert a.order is not None and a.order.instead is not None
    assert (a.order.instead.symbol, a.order.instead.kind) == ("B", "add_to_pick")
    assert c.order is not None and c.order.instead is None
    assert d.order is not None and d.order.instead is None

    # The money added to the other pick is guarded by that pick's own stop-loss.
    bars = _bars([102, 106, 107, 108], [103, 107, 108, 109], [101.5, 105, 106, 107], [102] * 4)
    other = _bars([50, 51, 52, 44], [51, 52, 53, 45], [49, 50, 51, 43], [50, 52, 51, 44])
    played = replay(
        a.order.model_copy(update={"cancel_after": date(2026, 11, 18)}),
        bars,
        first,
        date(2026, 11, 19),
        alternative=other,
        alternative_exits=(46.0, None),
    )

    assert played is not None and played.added_to_pick and played.switched_to == "B"
    assert played.status == "sold" and played.sold_by == "stop_loss"
    assert played.exit_price == 44.0, "it gapped through the stop, so sold at the open"
    assert "its money was added to B" in (played.note or "")


def test_a_long_hold_buys_at_market_when_a_limit_never_fills() -> None:
    first, last = date(2026, 11, 16), date(2027, 5, 14)
    long = settle_order(_limit(98.0), 100.0, first, last, horizon_weeks=26)
    short = settle_order(_limit(98.0), 100.0, first, last, horizon_weeks=1)
    switching = settle_order(
        _limit(101.0, instead=_instead(101.01)), 100.0, first, last, {"ALT"}, horizon_weeks=26
    )

    assert long.if_unfilled == "buy_at_market"
    assert short.if_unfilled == "skip", "a short hold keeps Claude's choice"
    assert switching.if_unfilled == "skip", "the alternative takes the contingency's place"


def test_the_check_behind_a_limit_is_kept_when_sane() -> None:
    first, last = date(2026, 11, 16), date(2026, 11, 20)
    order = settle_order(
        _limit(
            101.5,
            return_at_limit=0.03,
            upside_at_limit=0.07,
            downside_at_limit=float("nan"),
            limit_check="  At $101.50 it still leads.  ",
        ),
        100.0,
        first,
        last,
    )

    assert order.return_at_limit == 0.03 and order.upside_at_limit == 0.07
    assert order.downside_at_limit is None, "not a number"
    assert order.limit_check == "At $101.50 it still leads."


def _ohlc(frame: pd.DataFrame) -> dict[str, pd.DataFrame]:
    return {
        symbol: pd.DataFrame(
            {
                "Open": frame[symbol],
                "High": frame[symbol],
                "Low": frame[symbol],
                "Close": frame[symbol],
            }
        )
        for symbol in frame.columns
    }


def test_the_orders_cost_against_market_buys_and_the_cash_they_left_idle() -> None:
    picks = _picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc))
    report = picks.report.model_copy(
        update={
            "picks": [
                (
                    pick.model_copy(update={"order": _limit(50.0, cancel_after=date(2026, 11, 18))})
                    if pick.symbol == "BIG"
                    else pick
                )
                for pick in picks.report.picks
            ]
        }
    )
    picks = picks.model_copy(update={"report": report})

    result = track(picks, CLOSES, "SPY", date(2026, 11, 19), _ohlc(CLOSES))

    # BIG never filled; bought at market at the 17th's open (110), it would be at 130.
    # Its half of the money is 0.5 of the 0.9 priced.
    assert result.order_cost == pytest.approx(0.5 / 0.9 * (1 - 130 / 110), abs=1e-6)
    assert result.idle_money == pytest.approx(0.5 / 0.9, abs=1e-6)
    assert result.idle_sessions == 3
    assert result.order_review is not None
    assert result.order_review.startswith("- BIG, limit $50.00: The buy order did not fill")
    assert "$110.00, 120.0% above the limit" in result.order_review

    # A list with no orders has nothing to compare.
    plain = track(
        _picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc)), CLOSES, "SPY", date(2026, 11, 19)
    )
    assert plain.order_cost is None and plain.idle_money is None and plain.order_review is None
