"""The orders behind Claude's Picks: checked when the picks are made, and replayed on daily
bars to say whether, when, and at what price each would have filled.

Daily bars hold the regular session's open, high, low, and close (9:30 a.m. to the 4 p.m.
official close), not the order prices came in. That is the session the orders are for:
Fidelity fills market, day, and fractional orders only then, and offers no overnight
session, so the trading Nasdaq and NYSE Arca add outside it from December 6, 2026 is left
out. The replay takes the conservative reading where a bar allows two:

- A buy limit fills on the first session whose low reaches the limit, at the limit, or at
  the open when the session opens below it (a gap down fills at the better price).
- A buy stop-limit is set off on the first session whose high reaches the stop; it then
  fills at the stop, or at the open when the session opens above the stop and still at or
  under the limit. Set off but above the limit, it waits as a limit order.
- A market order fills at the open of the session the holding begins, or, when the list
  was made during a session, at that session's close, the nearest price daily bars give.
- An order not filled by its last session is canceled. Its contingency then either keeps
  the money in cash or buys at the next session's open.
- An order with a deadline (``move_on``, from ``move_after``) is given up unfilled at that
  session's close, so its money moves at the next open, as at its cancellation.
- An order with an alternative (``instead``) switches to it at the open of the first
  session that opens at or above its ``switch_above`` before the order fills, or at the
  next session's open after the order is given up unfilled: the money is then measured in
  the alternative, bought at that open, in place of the contingency. An alternative of
  kind ``add_to_pick`` is another pick: the money is added to it at that open and guarded
  by that pick's stop-loss and profit target from the next session.
- Once bought, the stop-loss and profit target are watched as if placed with the fill (a
  bracket order). On the fill day only what the bar proves came after the fill counts:
  the whole day for a buy at the open; for a limit filled during the day (the open was
  above it), a low at the stop-loss or a close at or above the target; for a stop-limit
  filled during the day, only the close; nothing for a buy at the close. Every later
  session counts whole: one that reaches both sells at the stop-loss, unless it opened
  above the target, and a gap through either fills at the open.
- What a rebuild kept of a holding is watched by the new list's stop-loss and profit
  target from the list's first session, whole, as if bought at the last close before it
  (:func:`replay_kept`).

Prices are the provider's adjusted ones. Claude set the order's prices against the price
on the day the list was made, and later dividends lower the adjusted prices before them,
so the order's prices are scaled by the same factor before they are compared.
"""

import math
from dataclasses import dataclass, replace
from datetime import date, timedelta
from collections.abc import Collection, Mapping
from typing import Literal

import numpy as np
import numpy.typing as npt
import pandas as pd

from app.models.picks import Pick, PickAlternative, PickOrder, PickSell
from app.stats.schedule import is_trading_day

FAR_FROM_PRICE: float = 0.5
"""How far from the latest price, as a share of it, an order's price may be before it is
taken as a slip and the order made a market order: a limit at half or 1.5 times the
price."""

SWITCH_GAP: float = 0.01
"""How far above the limit, as a share of it, an alternative's ``switch_above`` may sit.
The limit is the most the pick is worth paying while it is still among the best picks,
and ``switch_above`` the price at which the alternative becomes the better buy, so the
two name one price: the switch just above the limit, with room for rounding. A switch
further above is inconsistent and dropped, as one at or below the limit is."""

LONG_HORIZON_WEEKS: float = 13.0
"""Holding periods longer than this, about three months, buy at market by default: a limit
buy there without an alternative falls back to buying at market (``if_unfilled``
``buy_at_market``) rather than leaving the money in cash, since a few cents on the entry
matter little against a long hold and idle cash a lot."""


def sessions_after(day: date, count: int) -> date:
    """The ``count``-th NYSE session from ``day``, counting ``day`` itself as the first
    when it is one."""
    current = day
    while not is_trading_day(current):
        current += timedelta(days=1)
    seen = 1
    while seen < count:
        current += timedelta(days=1)
        if is_trading_day(current):
            seen += 1
    return current


def _sane(value: float | None, price: float | None) -> float | None:
    """``value`` rounded to the cent when it is a positive price near ``price``; else
    ``None``."""
    if value is None or not math.isfinite(value) or value <= 0:
        return None
    if price is not None and not (
        price * (1 - FAR_FROM_PRICE) <= value <= price * (1 + FAR_FROM_PRICE)
    ):
        return None
    return round(value, 2) if value >= 1 else round(value, 4)


def settle_alternative(
    instead: PickAlternative | None,
    order_type: str,
    price: float | None,
    limit: float | None,
    choices: Collection[str],
    picks: Collection[str] = (),
) -> PickAlternative | None:
    """A pick's alternative made usable: kept only for a limit or stop-limit order and
    only when it names one of ``choices`` (candidates that are neither picks nor held),
    or, for kind ``add_to_pick``, one of ``picks`` (the other picks); its ``switch_above``
    kept only when it is a sane price above both the pick's ``price`` and its ``limit``
    and no more than :data:`SWITCH_GAP` above the limit, else ``None`` (the switch then
    waits for the order to be given up unfilled)."""
    if instead is None or order_type == "market":
        return None
    symbol = instead.symbol.strip().upper()
    if symbol not in (picks if instead.kind == "add_to_pick" else choices):
        return None
    switch = _sane(instead.switch_above, price)
    floor = max(value for value in (price, limit, 0.0) if value is not None)
    if switch is not None and switch <= floor:
        switch = None
    if switch is not None and limit is not None and switch > limit * (1 + SWITCH_GAP) + 0.005:
        switch = None
    return instead.model_copy(update={"symbol": symbol, "switch_above": switch})


def _estimate(value: float | None) -> float | None:
    """A return Claude estimated, kept when it is a finite decimal between a total loss
    and a tenfold gain."""
    if value is None or not math.isfinite(value) or not -1 <= value <= 10:
        return None
    return round(value, 4)


def settle_order(
    order: PickOrder | None,
    price: float | None,
    first_session: date,
    last_session: date,
    choices: Collection[str] = (),
    picks: Collection[str] = (),
    horizon_weeks: float | None = None,
) -> PickOrder:
    """``order`` made consistent and dated: a limit without a usable price becomes a
    market order, a stop-limit without a stop a limit, a stop-loss above the purchase or a
    target below it is dropped, a good-'til-canceled order is kept open no longer than the
    holding period, and ``cancel_after`` names its last session, brought forward to its
    deadline (``move_on``, from ``move_after``) when it has one. A pick given no order
    gets a market order, the simplest to follow. ``price`` is the latest price Claude saw.
    An alternative to buy instead is kept as :func:`settle_alternative` allows, from
    ``choices`` (or ``picks``, to add to another pick), and then takes the place of
    ``if_unfilled``. Over a holding period of more than :data:`LONG_HORIZON_WEEKS`, a limit
    with no alternative buys at market if it never fills.
    """
    if order is None:
        order = PickOrder(order_type="market", time_in_force="day", if_unfilled="skip")
    limit = _sane(order.limit_price, price)
    stop = _sane(order.stop_price, price)
    kind = order.order_type
    if kind == "stop_limit" and stop is None:
        kind = "limit"
    if kind in ("limit", "stop_limit") and limit is None:
        kind, stop = "market", None
    if kind == "stop_limit" and stop is not None and limit is not None and limit < stop:
        limit = stop
    if kind != "stop_limit":
        stop = None
    if kind == "market":
        limit = None
    # What the shares are expected to cost, for checking the exits against.
    paid = limit if limit is not None else price
    stop_loss = _sane(order.stop_loss, price)
    take_profit = _sane(order.take_profit, price)
    if stop_loss is not None and paid is not None and stop_loss >= paid:
        stop_loss = None
    if take_profit is not None and paid is not None and take_profit <= paid:
        take_profit = None
    good_for = None
    tif: Literal["day", "gtc"]
    if kind == "market" or order.time_in_force == "day":
        tif = "day"
        cancel_after = first_session
    else:
        tif = "gtc"
        good_for = max(1, order.good_for_days or 10)
        cancel_after = min(sessions_after(first_session, good_for), last_session)
    # A deadline gives the order up early, so it is canceled then too.
    move_after = order.move_after if kind != "market" else None
    move_on = None
    if move_after:
        move_on = min(sessions_after(first_session, move_after), cancel_after)
        cancel_after = move_on
    instead = settle_alternative(order.instead, kind, price, limit, choices, picks)
    if_unfilled = order.if_unfilled
    if kind == "market" or instead is not None:
        if_unfilled = "skip"
    elif horizon_weeks is not None and horizon_weeks > LONG_HORIZON_WEEKS:
        if_unfilled = "buy_at_market"
    return PickOrder(
        order_type=kind,
        limit_price=limit,
        stop_price=stop,
        time_in_force=tif,
        good_for_days=good_for,
        if_unfilled=if_unfilled,
        instead=instead,
        move_after=move_after,
        move_on=move_on,
        stop_loss=stop_loss,
        take_profit=take_profit,
        cancel_after=cancel_after,
        return_at_limit=_estimate(order.return_at_limit),
        upside_at_limit=_estimate(order.upside_at_limit),
        downside_at_limit=_estimate(order.downside_at_limit),
        limit_check=(order.limit_check or "").strip() or None,
    )


def settle_orders(
    picks: list[Pick],
    prices: Mapping[str, float],
    first_session: date,
    last_session: date,
    held: Collection[str] = (),
    horizon_weeks: float | None = None,
) -> list[Pick]:
    """Every pick with its order settled by :func:`settle_order`, an alternative to buy
    instead chosen from the priced candidates (``prices``) that are neither picks nor
    ``held``, nor already another pick's alternative, or, to add to, from the other
    picks."""
    symbols = [pick.symbol.upper() for pick in picks]
    taken = set(symbols) | {symbol.upper() for symbol in held}
    settled: list[Pick] = []
    for pick, symbol in zip(picks, symbols, strict=True):
        choices = {candidate.upper() for candidate in prices} - taken
        others = [other for other in symbols if other != symbol]
        order = settle_order(
            pick.order,
            prices.get(pick.symbol),
            first_session,
            last_session,
            choices,
            others,
            horizon_weeks,
        )
        if order.instead is not None and order.instead.kind == "candidate":
            taken.add(order.instead.symbol)
        settled.append(pick.model_copy(update={"order": order}))
    return settled


def settle_sell(
    sell: PickSell, price: float | None, first_session: date, last_session: date
) -> PickSell:
    """A sell order made consistent and dated, as :func:`settle_order` does a buy: a limit
    without a usable price becomes a market order, a market order lasts the day, and a
    good-'til-canceled one is kept open no longer than its sessions or the period."""
    limit = _sane(sell.limit_price, price)
    kind = sell.order_type if limit is not None else "market"
    good_for = None
    if kind == "market" or sell.time_in_force == "day":
        tif: Literal["day", "gtc"] = "day"
        cancel_after = first_session
    else:
        tif = "gtc"
        good_for = max(1, sell.good_for_days or 5)
        cancel_after = min(sessions_after(first_session, good_for), last_session)
    return sell.model_copy(
        update={
            "order_type": kind,
            "limit_price": limit if kind == "limit" else None,
            "time_in_force": tif,
            "good_for_days": good_for,
            "cancel_after": cancel_after,
        }
    )


@dataclass(frozen=True)
class Replay:
    """What one pick's orders would have done over its holding period."""

    status: str
    """``held``, ``waiting``, ``not_filled``, or ``sold``, as in
    :class:`~app.models.picks.PickPerformance`."""
    value: pd.Series
    """The money given to the pick on each session, as a multiple of what it started as:
    1 while it waits in cash."""
    filled_on: date | None = None
    fill_price: float | None = None
    sold_on: date | None = None
    sold_by: str | None = None
    exit_price: float | None = None
    note: str | None = None
    switched_to: str | None = None
    """The alternative bought in the pick's place, when it ran away from its order."""
    added_to_pick: bool = False
    """Whether ``switched_to`` is another pick the money was added to."""


Prices = npt.NDArray[np.float64]
"""One column of daily bars, as numbers."""


def _money(value: float) -> str:
    return f"${value:,.2f}"


Fill = Literal["open", "limit", "stop_limit", "close"]
"""How a buy filled, which says what its fill day's bar proves happened after it: ``open``,
at the open (the whole day came after); ``limit``, during the day by a limit the open was
above; ``stop_limit``, during the day by a stop-limit; ``close``, at the close."""


@dataclass(frozen=True)
class _Held:
    """Money held from a fill until the end, or until an exit sold it."""

    values: list[float]
    sold_at: int | None = None
    exit_price: float | None = None
    sold_by: str | None = None


def _day_exit(
    open_: float,
    high: float,
    low: float,
    stop_loss: float | None,
    target: float | None,
) -> tuple[float, str] | None:
    """The exit a whole session held from its open would set off, and its price: a gap
    through either level fills at the open, and a session reaching both sells at the
    stop-loss unless it opened at or above the target."""
    if target is not None and open_ >= target:
        return open_, "take_profit"
    if stop_loss is not None and low <= stop_loss:
        return min(open_, stop_loss), "stop_loss"
    if target is not None and high >= target:
        return target, "take_profit"
    return None


def _fill_day_exit(
    fill: Fill,
    open_: float,
    high: float,
    low: float,
    close: float,
    stop_loss: float | None,
    target: float | None,
) -> tuple[float, str] | None:
    """The exit the fill day's bar proves came after the fill, with the exits placed with
    it (a bracket order), and its price. Bought at the open, the whole day counts. A limit
    filled during the day was reached on the way down from an open above it, so a low at
    the stop-loss came after the fill, and a close at or above the target shows the target
    was too; a high above the target with a close below it could have come first, so it is
    not counted. A stop-limit filled during the day may have seen the morning's low before
    it, so only the close counts. Bought at the close, nothing came after it."""
    if fill == "open":
        return _day_exit(open_, high, low, stop_loss, target)
    if fill == "close":
        return None
    reached = low if fill == "limit" else close
    if stop_loss is not None and reached <= stop_loss:
        return stop_loss, "stop_loss"
    if target is not None and close >= target:
        return target, "take_profit"
    return None


def _hold(
    opens: Prices,
    highs: Prices,
    lows: Prices,
    closes: Prices,
    fill_at: int,
    price: float,
    stop_loss: float | None,
    target: float | None,
    fill: Fill = "open",
) -> _Held:
    """The money bought at ``price`` on session ``fill_at``, as a multiple of what it
    cost on each session from then on, watched by ``stop_loss`` and ``target``: on the fill
    day as far as its bar shows what came after a fill made as ``fill`` says
    (:func:`_fill_day_exit`), and every later session whole (:func:`_day_exit`)."""
    remaining = len(closes) - fill_at
    first = _fill_day_exit(
        fill,
        opens[fill_at],
        highs[fill_at],
        lows[fill_at],
        closes[fill_at],
        stop_loss,
        target,
    )
    if first is not None:
        return _Held([first[0] / price] * remaining, fill_at, first[0], first[1])
    values = [closes[fill_at] / price]
    for i in range(fill_at + 1, len(closes)):
        found = _day_exit(opens[i], highs[i], lows[i], stop_loss, target)
        if found is not None:
            values.extend([found[0] / price] * (len(closes) - i))
            return _Held(values, i, found[0], found[1])
        values.append(closes[i] / price)
    return _Held(values)


def _columns(frame: pd.DataFrame) -> tuple[Prices, Prices, Prices, Prices]:
    """``frame``'s opens, highs, lows, and closes as numbers, a missing one the close."""
    closes = frame["Close"].to_numpy(dtype=float)
    opens = frame["Open"].fillna(frame["Close"]).to_numpy(dtype=float)
    highs = frame["High"].fillna(frame["Close"]).to_numpy(dtype=float)
    lows = frame["Low"].fillna(frame["Close"]).to_numpy(dtype=float)
    return opens, highs, lows, closes


def _exit_note(held: _Held, days: list[date], scale: float) -> str:
    """What an exit did, in a sentence, or nothing when none sold."""
    if held.sold_at is None or held.exit_price is None:
        return ""
    name = "stop-loss" if held.sold_by == "stop_loss" else "profit target"
    return f" Its {name} sold it {days[held.sold_at]:%b %-d} at {_money(held.exit_price / scale)}."


def _switched(
    order: PickOrder,
    alternative: pd.DataFrame | None,
    index: pd.Index,
    day: date,
    why: str,
    exits: tuple[float | None, float | None] = (None, None),
) -> Replay | None:
    """The pick's money put in its alternative (``order.instead``) at the open of ``day``,
    from ``alternative``'s bars, as a curve on ``index`` (the pick's sessions): 1 before
    ``day``. ``exits`` are the stop-loss and profit target, in the alternative's bars'
    prices, that guard it from that open, the whole day counting: another pick's own, when
    the money is added to it. ``None`` when the alternative has no bar on or after ``day``."""
    assert order.instead is not None
    if alternative is None:
        return None
    last = pd.Timestamp(index[-1]) if len(index) else pd.Timestamp(day)
    after = alternative[
        (alternative.index >= pd.Timestamp(day)) & (alternative.index <= last)
    ].dropna(subset=["Close"])
    if after.empty:
        return None
    opens, highs, lows, closes = _columns(after)
    paid = float(opens[0])
    if paid <= 0:
        return None
    held = _hold(opens, highs, lows, closes, 0, paid, *exits, fill="open")
    curve = pd.Series(held.values, index=after.index)
    # On the pick's sessions: 1 before the switch, the alternative's last value after it.
    value = curve.reindex(index.union(curve.index)).ffill().reindex(index).fillna(1.0)
    symbol = order.instead.symbol
    added = order.instead.kind == "add_to_pick"
    days = [pd.Timestamp(stamp).date() for stamp in after.index]
    action = f"its money was added to {symbol}" if added else f"{symbol} was bought instead"
    return Replay(
        status="sold" if held.sold_at is not None else "held",
        value=value,
        filled_on=days[0],
        fill_price=paid,
        sold_on=None if held.sold_at is None else days[held.sold_at],
        sold_by=held.sold_by,
        exit_price=held.exit_price,
        note=f"{why}, so {action} at the open on {days[0]:%b %-d}, {_money(paid)}."
        + _exit_note(held, days, 1.0),
        switched_to=symbol,
        added_to_pick=added,
    )


def _miss(lows: Prices, last: int, limit: float | None, scale: float) -> str:
    """Why a buy limit never filled, in a clause: the lowest the price came while the
    order was open (its first ``last`` sessions), against the limit."""
    if limit is None or last <= 0:
        return ""
    lowest = min(lows[:last])
    return (
        f" The lowest it traded while the order was open was {_money(lowest / scale)}, "
        f"{(lowest / limit - 1) * 100:.1f}% above the limit of {_money(limit / scale)}."
    )


def given_up_on(order: PickOrder, first_session: date) -> date:
    """The last session ``order``, first placed for ``first_session``, stays open unfilled:
    its last session (``cancel_after``, else that first one), brought forward to its
    deadline (``move_on``) when it has one."""
    cancel_after = order.cancel_after or first_session
    if order.move_on is not None and order.order_type != "market":
        cancel_after = min(cancel_after, order.move_on)
    return cancel_after


def replay(
    order: PickOrder,
    bars: pd.DataFrame,
    first_session: date,
    finish: date,
    scale: float = 1.0,
    during_session: bool = False,
    alternative: pd.DataFrame | None = None,
    alternative_exits: tuple[float | None, float | None] = (None, None),
) -> Replay | None:
    """Replay ``order`` on ``bars`` (``Open``, ``High``, ``Low``, ``Close``, indexed by
    date) from ``first_session`` to ``finish``, with its prices times ``scale``. The order
    is given up after its deadline (``move_on``) or its last session (``cancel_after``),
    whichever comes first. With an alternative (``order.instead``) and its bars in
    ``alternative``, a pick that opens at or above its ``switch_above`` before the order
    fills, or whose order is given up unfilled, has its money put in the alternative at
    that open, guarded by ``alternative_exits`` (a stop-loss and a profit target in the
    alternative's bars' prices: another pick's, when the money is added to it). ``None``
    when there are no bars in that time."""
    window = bars[
        (bars.index >= pd.Timestamp(first_session)) & (bars.index <= pd.Timestamp(finish))
    ].dropna(subset=["Close"])
    if window.empty:
        return None
    days = [pd.Timestamp(day).date() for day in window.index]
    opens, highs, lows, closes = _columns(window)
    limit = None if order.limit_price is None else order.limit_price * scale
    stop = None if order.stop_price is None else order.stop_price * scale
    cancel_after = given_up_on(order, first_session)
    instead = order.instead if order.order_type != "market" else None
    switch = (
        None if instead is None or instead.switch_above is None else instead.switch_above * scale
    )

    fill_at: int | None = None
    price: float | None = None
    fill: Fill = "open"
    triggered_at: int | None = None
    for i, day in enumerate(days):
        if day > cancel_after:
            break
        if switch is not None and opens[i] >= switch:
            switched = _switched(
                order,
                alternative,
                window.index,
                day,
                f"It opened at {_money(opens[i] / scale)} on {day:%b %-d}, at or above "
                f"{_money(switch / scale)}, before its order filled",
                alternative_exits,
            )
            if switched is not None:
                return switched
        if order.order_type == "market":
            fill_at, price = i, closes[i] if during_session else opens[i]
            fill = "close" if during_session else "open"
            break
        if order.order_type == "stop_limit" and triggered_at is None and stop is not None:
            if highs[i] < stop:
                continue
            triggered_at = i
            start = max(opens[i], stop)
            if limit is not None and start <= limit:
                fill_at, price = i, start
                fill = "open" if opens[i] >= stop else "stop_limit"
                break
        if limit is not None and lows[i] <= limit:
            fill_at, price = i, min(opens[i], limit)
            # Set off during the same day, the limit may have been reached before the stop.
            if opens[i] <= limit:
                fill = "open"
            elif triggered_at == i and stop is not None and opens[i] < stop:
                fill = "stop_limit"
            else:
                fill = "limit"
            break

    note: str | None = None
    if fill_at is None:
        after = next((i for i, day in enumerate(days) if day > cancel_after), None)
        missed = _miss(lows, len(days) if after is None else after, limit, scale)
        given_up = "was given up unfilled after" if order.move_on else "did not fill by"
        if after is None:
            # A day's bar exists only once its session has closed, so an order whose last
            # day is the latest bar has run out, though the next open has not come yet.
            open_still = days[-1] < cancel_after
            if open_still:
                note = (
                    f"The buy order is open until the close on {cancel_after:%b %-d}, "
                    "unfilled so far."
                )
                status = "waiting"
            elif instead is not None:
                note = (
                    f"The buy order {given_up} {cancel_after:%b %-d}; as planned, it moves to "
                    "its alternative at the next open." + missed
                )
                status = "waiting"
            elif order.if_unfilled != "skip":
                note = (
                    f"The buy order {given_up} {cancel_after:%b %-d}; as planned, it is bought "
                    "at market at the next open." + missed
                )
                status = "waiting"
            else:
                note = (
                    f"The buy order {given_up} {cancel_after:%b %-d}; as planned, the money "
                    "stayed in cash." + missed
                )
                status = "not_filled"
            return Replay(status=status, value=pd.Series(1.0, index=window.index), note=note)
        if instead is not None:
            switched = _switched(
                order,
                alternative,
                window.index,
                days[after],
                f"The buy order {given_up} {cancel_after:%b %-d}",
                alternative_exits,
            )
            if switched is not None:
                return replace(switched, note=(switched.note or "") + missed)
        if order.if_unfilled == "skip":
            return Replay(
                status="not_filled",
                value=pd.Series(1.0, index=window.index),
                note=f"The buy order {given_up} {cancel_after:%b %-d}; as planned, the "
                "money stayed in cash." + missed,
            )
        fill_at, price = after, opens[after]
        note = (
            f"The buy order {given_up} {cancel_after:%b %-d}, so, as planned, it was "
            f"bought at the next open, {_money(price / scale)}." + missed
        )
    assert price is not None and price > 0
    if note is None:
        note = f"Bought {days[fill_at]:%b %-d} at {_money(price / scale)}."

    stop_loss = None if order.stop_loss is None else order.stop_loss * scale
    target = None if order.take_profit is None else order.take_profit * scale
    held = _hold(opens, highs, lows, closes, fill_at, price, stop_loss, target, fill)
    return Replay(
        status="sold" if held.sold_at is not None else "held",
        value=pd.Series([1.0] * fill_at + held.values, index=window.index),
        filled_on=days[fill_at],
        fill_price=price,
        sold_on=None if held.sold_at is None else days[held.sold_at],
        sold_by=held.sold_by,
        exit_price=held.exit_price,
        note=note + _exit_note(held, days, scale),
    )


def replay_kept(
    order: PickOrder,
    bars: pd.DataFrame,
    first_session: date,
    finish: date,
    base: float,
    scale: float = 1.0,
) -> Replay | None:
    """The part of a pick already held when its list was made, valued from ``base`` (the
    last close before the list, in ``bars``' prices) and watched by the list's stop-loss
    and profit target (``order``'s, times ``scale``) from ``first_session`` to ``finish``:
    as if bought at that close with the exits placed then, so the first session counts
    whole, a gap through either level filling at the open. ``value`` is a multiple of
    ``base`` on each session; ``None`` when there are no bars in that time."""
    window = bars[
        (bars.index >= pd.Timestamp(first_session)) & (bars.index <= pd.Timestamp(finish))
    ].dropna(subset=["Close"])
    if window.empty or base <= 0:
        return None
    days = [pd.Timestamp(day).date() for day in window.index]
    opens, highs, lows, closes = _columns(window)
    stop_loss = None if order.stop_loss is None else order.stop_loss * scale
    target = None if order.take_profit is None else order.take_profit * scale
    held = _hold(opens, highs, lows, closes, 0, base, stop_loss, target, "open")
    return Replay(
        status="sold" if held.sold_at is not None else "held",
        value=pd.Series(held.values, index=window.index),
        fill_price=base,
        sold_on=None if held.sold_at is None else days[held.sold_at],
        sold_by=held.sold_by,
        exit_price=held.exit_price,
        note=_exit_note(held, days, scale).strip() or None,
    )


def bought_at_open(
    bars: pd.DataFrame | None,
    index: pd.Index,
    day: date,
    exits: tuple[float | None, float | None] = (None, None),
) -> pd.Series | None:
    """Money put in a security at the open of the first session on or after ``day``, from
    its ``bars``, as a multiple of what it started as on ``index``: 1 before then. ``exits``
    are the stop-loss and profit target, in the bars' prices, watched from that open, the
    whole day counting. ``None`` without a bar on or after ``day``."""
    if bars is None:
        return None
    after = bars[bars.index >= pd.Timestamp(day)].dropna(subset=["Close"])
    if after.empty:
        return None
    opens, highs, lows, closes = _columns(after)
    paid = float(opens[0]) if math.isfinite(opens[0]) and opens[0] > 0 else float(closes[0])
    if paid <= 0:
        return None
    held = _hold(opens, highs, lows, closes, 0, paid, *exits, fill="open")
    curve = pd.Series(held.values, index=after.index)
    return curve.reindex(index.union(curve.index)).ffill().reindex(index).fillna(1.0)


def market_twin(order: PickOrder) -> PickOrder:
    """``order`` as a market buy at the first session, its exits kept: what the order's
    limits, switches, deadlines, and alternatives are measured against."""
    return order.model_copy(
        update={
            "order_type": "market",
            "limit_price": None,
            "stop_price": None,
            "time_in_force": "day",
            "good_for_days": None,
            "if_unfilled": "skip",
            "instead": None,
            "move_after": None,
            "move_on": None,
            "cancel_after": None,
        }
    )


def replay_sale(
    sell: PickSell,
    bars: pd.DataFrame,
    first_session: date,
    finish: date,
    scale: float = 1.0,
    during_session: bool = False,
) -> tuple[date, float] | None:
    """The session and price at which ``sell`` would have sold on ``bars`` (``Open``,
    ``High``, ``Low``, ``Close``, indexed by date) from ``first_session`` to ``finish``, its
    limit price times ``scale``; ``None`` when it had not sold by ``finish``.

    A market sell fills at the open of the first session, or at its close when the list
    was made during it, as a market buy does. A limit sell fills on the first session
    whose high reaches the limit, at the limit, or at the open when the session opens
    above it. One not filled by its last session is sold at market at the next open, as
    the app's steps say to do.
    """
    window = bars[
        (bars.index >= pd.Timestamp(first_session)) & (bars.index <= pd.Timestamp(finish))
    ].dropna(subset=["Close"])
    if window.empty:
        return None
    days = [pd.Timestamp(day).date() for day in window.index]
    opens = window["Open"].fillna(window["Close"]).to_numpy(dtype=float)
    highs = window["High"].fillna(window["Close"]).to_numpy(dtype=float)
    closes = window["Close"].to_numpy(dtype=float)
    if sell.order_type == "market" or sell.limit_price is None:
        return days[0], float(closes[0] if during_session else opens[0])
    limit = sell.limit_price * scale
    cancel_after = sell.cancel_after or first_session
    for i, day in enumerate(days):
        if day > cancel_after:
            return day, float(opens[i])
        if highs[i] >= limit:
            return day, float(max(opens[i], limit))
    return None
