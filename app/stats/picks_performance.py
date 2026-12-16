"""How a stored list of Claude's Picks has done since it was made.

A list is measured in Claude's weights and held without rebalancing: each pick's money
grows with its own price, so the list's return is each pick's gain times its starting
weight. A pick with an order (:class:`~app.models.picks.PickOrder`) is bought only when
its order would have filled, at that price (:func:`app.stats.picks_orders.replay`); until
then, or if it never fills, its money waits in cash, earning nothing, and a stop-loss or
profit target that sells it leaves its money in cash after. A pick from before orders were
given is measured as bought at the last close before the list was made.

A list that rebuilds a portfolio starts with money already in its holdings, owned through
the time before any order could fill (a weekend's or a night's move). That money is
counted from the last close before the list, whether Claude kept the holding or sold it:
a pick's part that was already held is measured from that close, not bought again,
watched by the list's stop-loss and profit target from its first session
(:func:`app.stats.picks_orders.replay_kept`), and each sale adds its holding's move from
that close to the sale (:func:`app.stats.picks_orders.replay_sale`). Counting it for every
holding, not only those kept, means no choice of what to keep can gain from a move already
seen.

The benchmark's money goes in when the list's does: the share counted from the last close
from that close, the rest as a market order placed with the list's would have bought it
(the first session's open, or its close when the list was made during it). Measuring
stops when the holding period ends, so a list's record is frozen then and stays as it
was. Nothing here fetches prices.
"""

import math
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from collections.abc import Sequence
from typing import cast
from zoneinfo import ZoneInfo

import pandas as pd

from app.core.text import listed
from app.core.clock import market_day
from app.stats.picks_orders import (
    Replay,
    bought_at_open,
    market_twin,
    replay,
    replay_kept,
    replay_sale,
    sessions_after,
)
from app.stats.schedule import holding_window
from app.models.picks import (
    BENCHMARK_NAMES,
    ListOrderCost,
    PerformancePoint,
    PickPerformance,
    PicksBenchmark,
    PicksListStats,
    PicksPerformance,
    PicksRecord,
    PicksResponse,
    PicksScope,
    Pick,
    PickSell,
    RecordSkill,
    TwinRecord,
)
from app.stats.picks_stats import (
    blended_returns,
    daily_returns,
    half_spread,
    luck_verdict,
    mean_interval,
    newey_west_interval,
    risk_stats,
    sharpe_evidence,
    wilson,
)

MARKET_TIME = ZoneInfo("America/New_York")
"""Where US exchanges keep time."""

MARKET_CLOSE = time(16, 0)
"""When the regular session's closing auction sets the official close, which daily prices
hold (after-hours and overnight trading do not move it); a list made before then that day
could not have bought at that day's close."""

MAX_POINTS: int = 400
"""Most points the series is thinned to, keeping its last."""

REBUILD_TOLERANCE: float = 0.005
"""Least change in a holding's weight, half a percent of the portfolio, that a rebuild
places an order for, as the picks route settles sells and the app sizes buys."""


def _money(value: float) -> str:
    return f"${value:,.2f}"


def percent_text(share: float) -> str:
    """``share`` (a decimal) as a whole percent, or to one decimal below 10%."""
    return f"{share * 100:.0f}%" if share >= 0.095 else f"{share * 100:.1f}%"


def start_day(generated_at: datetime) -> date:
    """The last trading day whose close came before ``generated_at``: that day itself
    after the close, else the day before (an earlier trading day is found in the prices)."""
    local = generated_at.astimezone(MARKET_TIME)
    return local.date() if local.time() >= MARKET_CLOSE else local.date() - timedelta(days=1)


def ends_on(picks: PicksResponse) -> date:
    """The day the list's holding period ends: its last session's, when the list
    recorded it."""
    if picks.context.holding_until is not None:
        return market_day(picks.context.holding_until)
    return market_day(picks.generated_at + timedelta(weeks=picks.context.horizon_weeks))


def period_over(picks: PicksResponse, now: datetime) -> bool:
    """Whether the list's holding period has ended by ``now``: its last session closed."""
    local = now.astimezone(MARKET_TIME)
    last = ends_on(picks)
    return local.date() > last or (local.date() == last and local.time() >= MARKET_CLOSE)


def first_session(picks: PicksResponse) -> tuple[date, bool]:
    """The session the list's orders are first placed in, and whether the list was made
    during it (so a market order fills then, not at the open)."""
    begins = picks.context.holding_from
    if begins is None:
        begins = holding_window(picks.generated_at, 1)[0]
    during = begins <= picks.generated_at + timedelta(minutes=1)
    return market_day(begins), during


def _seen_prices(picks: PicksResponse) -> dict[str, float]:
    """The price of each security when the list was made, which its orders were set
    against."""
    prices = {c.symbol: c.price for c in picks.context.candidates if c.price}
    prices.update({s.symbol: s.price for s in picks.securities if s.price})
    return prices


def _finite(value: object) -> float | None:
    if value is None:
        return None
    number = float(value)  # type: ignore[arg-type]
    return number if math.isfinite(number) else None


def _start_index(series: pd.Series, start: date) -> pd.Timestamp | None:
    """The date of ``series``'s close the list is measured from: its last on or before
    ``start``, else (a security that began trading later) its first after it."""
    known = series.dropna()
    if known.empty:
        return None
    before = known[known.index <= pd.Timestamp(start)]
    found = before.index[-1] if not before.empty else known.index[0]
    stamp: pd.Timestamp = pd.Timestamp(found)
    return stamp


def track(
    picks: PicksResponse,
    closes: pd.DataFrame,
    benchmark: PicksBenchmark,
    today: date,
    bars: dict[str, pd.DataFrame] | None = None,
    cash: pd.Series | None = None,
    scope: PicksScope = "portfolio",
    through_next_open: bool = False,
) -> PicksPerformance:
    """How ``picks`` have done, from ``closes`` (adjusted closes, a column per symbol and
    the benchmark's, indexed by date) and ``bars`` (each symbol's adjusted ``Open``,
    ``High``, ``Low``, and ``Close``, indexed by date, which the picks' orders are replayed
    on), up to ``today`` or the end of the holding period (or its next open, with
    ``through_next_open``), with its risk measured against ``cash`` (each day's Treasury
    bill return), counting what ``scope`` says, as :func:`measure` does."""
    return measure(picks, closes, benchmark, today, bars, cash, scope, through_next_open)[0]


def _kept_weights(picks: PicksResponse) -> dict[str, float]:
    """Each pick's weight that a rebuild kept from what was already held, as a share of
    all the money: the smaller of the holding's share and the pick's, or the whole pick
    when it was within :data:`REBUILD_TOLERANCE` of what was held (the app then says to
    place no order). With a plan for each account, each account's holding is matched
    with the pick's share in that account. Empty unless the list rebuilt a portfolio."""
    context = picks.context
    total = context.portfolio_value or 0.0
    if not context.rebuild or total <= 0:
        return {}

    def kept(held: float, weight: float) -> float:
        if held <= 0 or weight <= 0:
            return 0.0
        return weight if weight - held <= REBUILD_TOLERANCE else min(held, weight)

    found: dict[str, float] = {}
    if context.per_account and any(pick.allocations for pick in picks.report.picks):
        held_in = {
            (account.portfolio, h.symbol.upper()): h.value / total
            for account in context.accounts
            for h in account.holdings
            if not h.money_market and h.value is not None
        }
        for pick in picks.report.picks:
            share = sum(
                kept(held_in.get((a.portfolio, pick.symbol.upper()), 0.0), a.weight)
                for a in pick.allocations
            )
            if share > 0:
                found[pick.symbol] = min(share, pick.weight)
        return found
    held = {
        h.symbol.upper(): h.value / total
        for h in context.holdings
        if not h.money_market and h.value is not None
    }
    for pick in picks.report.picks:
        share = kept(held.get(pick.symbol.upper(), 0.0), pick.weight)
        if share > 0:
            found[pick.symbol] = share
    return found


WEEKS_A_YEAR: int = 52
"""Weekly lists in a year, for turnover over a year."""


def _liquidity(picks: PicksResponse) -> dict[str, tuple[float | None, bool]]:
    """Each security's average dollars traded a day and whether it is a fund, from the
    list's candidates, holdings' figures, and picks' figures."""
    found: dict[str, tuple[float | None, bool]] = {}
    for stock in picks.securities:
        found[stock.symbol.upper()] = (stock.avg_dollar_volume, stock.asset_type == "etf")
    for facts in [*picks.context.holding_figures, *picks.context.candidates]:
        found[facts.symbol.upper()] = (facts.avg_dollar_volume, facts.asset_type == "etf")
    return found


def spread_cost(picks: PicksResponse) -> float | None:
    """The list's planned trades' estimated cost in bid-ask spreads, as a decimal of the
    money: each security's half-spread (:func:`app.stats.picks_stats.half_spread`) times
    the share of the money traded in it, how far its target is from its weight now in a
    rebuild, or all of each pick for new money. Money-market funds and cash trade free.
    ``None`` without picks."""
    if not picks.report.picks:
        return None
    context = picks.context
    total = context.portfolio_value or 0.0
    now: dict[str, float] = {}
    if context.rebuild and total > 0:
        for holding in context.holdings:
            if not holding.money_market and holding.weight is not None:
                symbol = holding.symbol.upper()
                now[symbol] = now.get(symbol, 0.0) + holding.weight
    target: dict[str, float] = {}
    for pick in picks.report.picks:
        symbol = pick.symbol.upper()
        target[symbol] = target.get(symbol, 0.0) + pick.weight
    funds = {p.symbol.upper() for p in picks.report.picks if p.kind == "etf"}
    known = _liquidity(picks)
    cost = 0.0
    for symbol in {*now, *target}:
        volume, fund = known.get(symbol, (None, symbol in funds))
        cost += half_spread(volume, fund or symbol in funds) * abs(
            target.get(symbol, 0.0) - now.get(symbol, 0.0)
        )
    return _finite(round(cost, 6))


def planned_turnover(picks: PicksResponse) -> float | None:
    """How much of the portfolio a rebuild planned to trade, as a share of its value: half
    the sum, over every security and cash, of how far its target is from its weight now.
    Targets are the picks' weights (0 for a holding not picked, and for cash whatever the
    picks leave over); weights now are the holdings' shares of ``portfolio_value``, with
    money-market funds counted in cash, as ``cash`` already holds them. ``None`` for a
    list that rebuilt nothing, or whose portfolio had no value."""
    context = picks.context
    total = context.portfolio_value or 0.0
    if not context.rebuild or total <= 0:
        return None
    now: dict[str, float] = {}
    for holding in context.holdings:
        if not holding.money_market and holding.weight is not None:
            symbol = holding.symbol.upper()
            now[symbol] = now.get(symbol, 0.0) + holding.weight
    target: dict[str, float] = {}
    for pick in picks.report.picks:
        symbol = pick.symbol.upper()
        target[symbol] = target.get(symbol, 0.0) + pick.weight
    cash_now = (context.cash or 0.0) / total
    cash_target = max(0.0, 1.0 - sum(target.values()))
    traded = abs(cash_target - cash_now) + sum(
        abs(target.get(symbol, 0.0) - now.get(symbol, 0.0)) for symbol in {*now, *target}
    )
    return _finite(round(traded / 2, 6))


def _sold_weights(picks: PicksResponse) -> list[tuple[PickSell, float]]:
    """A rebuild's sells, each with the share of all the money it sold: the holding's
    share (in the sell's account, when it names one) less its target."""
    context = picks.context
    total = context.portfolio_value or 0.0
    if not context.rebuild or total <= 0:
        return []
    held = {
        h.symbol.upper(): h.value
        for h in context.holdings
        if not h.money_market and h.value is not None
    }
    held_in = {
        (account.portfolio, h.symbol.upper()): h.value
        for account in context.accounts
        for h in account.holdings
        if not h.money_market and h.value is not None
    }
    found: list[tuple[PickSell, float]] = []
    for sell in picks.report.sells:
        symbol = sell.symbol.upper()
        value = (
            held_in.get((sell.portfolio, symbol))
            if sell.portfolio is not None
            else held.get(symbol)
        )
        if value is None:
            continue
        share = value / total - sell.target_weight
        if share > 0:
            found.append((sell, share))
    return found


def _aligned(curves: list[tuple[float, pd.Series]]) -> pd.Series:
    """The weighted sum of ``curves`` (each a multiple of the money it started as), on
    every day any of them has, each carried forward and 1 before it begins."""
    frame = pd.DataFrame({i: curve for i, (_, curve) in enumerate(curves)}).sort_index()
    frame = frame.ffill().fillna(1.0)
    return sum(
        (frame[i] * share for i, (share, _) in enumerate(curves)),
        start=pd.Series(0.0, index=frame.index),
    )


def _entry_curve(
    closes: pd.Series, bars: pd.DataFrame | None, session: date, during: bool
) -> pd.Series | None:
    """``closes`` as a multiple of what a market order placed for ``session`` would have
    paid: that session's open, or its close when the list was made during it; ``None``
    without a bar for it."""
    if bars is None:
        return None
    window = bars[bars.index >= pd.Timestamp(session)].dropna(subset=["Close"])
    if window.empty:
        return None
    day = window.index[0]
    opened = _finite(window["Open"].iloc[0])
    paid = float(window["Close"].iloc[0]) if during or opened is None else opened
    if paid <= 0:
        return None
    later = closes[closes.index >= day].dropna()
    return (later / paid).ffill() if not later.empty else None


FUNDING_TOLERANCE: float = 0.001
"""A share of the portfolio small enough to treat as rounding when matching buys with the
money that pays for them."""


def _alternative(
    pick: Pick,
    picks: PicksResponse,
    window: pd.DataFrame,
    bars: dict[str, pd.DataFrame] | None,
    start: date,
) -> tuple[pd.DataFrame | None, tuple[float | None, float | None]]:
    """The bars of ``pick``'s alternative, and the exits that guard its money there: none
    for a candidate bought instead, or the other pick's own stop-loss and profit target,
    scaled to its adjusted prices, when the money is added to that pick."""
    instead = None if pick.order is None else pick.order.instead
    if instead is None:
        return None, (None, None)
    frame = (bars or {}).get(instead.symbol)
    if instead.kind != "add_to_pick":
        return frame, (None, None)
    target = next((p for p in picks.report.picks if p.symbol.upper() == instead.symbol), None)
    if target is None or target.order is None:
        return frame, (None, None)
    series = window[target.symbol] if target.symbol in window.columns else pd.Series(dtype=float)
    first = _start_index(series, start)
    then = _seen_prices(picks).get(target.symbol)
    scale = float(series.loc[first]) / then if first is not None and then else 1.0
    stop, take = target.order.stop_loss, target.order.take_profit
    return frame, (
        None if stop is None else stop * scale,
        None if take is None else take * scale,
    )


def _late_money(
    picks: PicksResponse,
    window: pd.DataFrame,
    bars: dict[str, pd.DataFrame] | None,
    start: date,
    finish: date,
) -> dict[str, list[tuple[float, date]]]:
    """For a rebuild, the parts of each pick's new money that did not exist yet when its
    order filled: a cash account buys only with cash and sales that have filled. In each
    pool of money (each account, for a plan made for each), the cash comes first and each
    sale's money on the day it fills; the buys take it in the order they filled, and a
    buy that finds too little waits for the next sale. Each pick maps to the shares of
    its new money that were bought later, and the day of each; most lists, whose sales
    fill at the open with the buys, have none."""
    context = picks.context
    total = context.portfolio_value or 0.0
    if not context.rebuild or total <= 0 or not bars:
        return {}
    session, during = first_session(picks)
    seen = _seen_prices(picks)
    kept = _kept_weights(picks)
    by_account = context.per_account and any(p.allocations for p in picks.report.picks)
    arrivals: dict[int | None, list[tuple[date, float]]] = {}
    # A list that recorded no cash had what its holdings leave of the portfolio's value.
    if by_account:
        for account in context.accounts:
            cash = account.cash
            if cash is None:
                cash = (account.value or 0.0) - sum(
                    h.value or 0.0 for h in account.holdings if not h.money_market
                )
            arrivals[account.portfolio] = [(date.min, max(0.0, cash) / total)]
    else:
        cash = context.cash
        if cash is None:
            cash = total - sum(h.value or 0.0 for h in context.holdings if not h.money_market)
        arrivals[None] = [(date.min, max(0.0, cash) / total)]
    for sell, share in _sold_weights(picks):
        symbol = sell.symbol.upper()
        series = window[symbol] if symbol in window.columns else pd.Series(dtype=float)
        first = _start_index(series, start)
        frame = bars.get(symbol)
        if first is None or frame is None:
            continue
        then = seen.get(symbol) or next(
            (h.price for h in context.holdings if h.symbol.upper() == symbol and h.price), None
        )
        scale = float(series.loc[first]) / then if then else 1.0
        sold = replay_sale(sell, frame, session, finish, scale, during)
        if sold is not None:
            key = sell.portfolio if by_account else None
            arrivals.setdefault(key, []).append((sold[0], share))
    held_in = {
        (account.portfolio, h.symbol.upper()): (h.value or 0.0) / total
        for account in context.accounts
        for h in account.holdings
        if not h.money_market
    }
    buys: dict[int | None, list[tuple[date, str, float]]] = {}
    for pick in picks.report.picks:
        frame = bars.get(pick.symbol)
        series = window[pick.symbol] if pick.symbol in window.columns else pd.Series(dtype=float)
        first = _start_index(series, start)
        if pick.order is None or frame is None or first is None:
            continue
        then = seen.get(pick.symbol)
        scale = float(series.loc[first]) / then if then else 1.0
        other, exits = _alternative(pick, picks, window, bars, start)
        played = replay(pick.order, frame, session, finish, scale, during, other, exits)
        if played is None or played.filled_on is None:
            continue
        if by_account:
            for allocation in pick.allocations:
                need = allocation.weight - held_in.get(
                    (allocation.portfolio, pick.symbol.upper()), 0.0
                )
                if need > FUNDING_TOLERANCE:
                    buys.setdefault(allocation.portfolio, []).append(
                        (played.filled_on, pick.symbol, need)
                    )
        else:
            need = pick.weight - kept.get(pick.symbol, 0.0)
            if need > FUNDING_TOLERANCE:
                buys.setdefault(None, []).append((played.filled_on, pick.symbol, need))
    late: dict[str, list[tuple[float, date]]] = {}
    wanted: dict[str, float] = {}
    for key, orders in buys.items():
        # The money each buy takes, oldest first: the cash, then each sale as it fills.
        money = [list(item) for item in sorted(arrivals.get(key, []))]
        for filled, symbol, need in sorted(orders):
            wanted[symbol] = wanted.get(symbol, 0.0) + need
            rest = need
            for chunk in money:
                if rest <= FUNDING_TOLERANCE:
                    break
                part = min(cast(float, chunk[1]), rest)
                if part <= 0:
                    continue
                chunk[1] = cast(float, chunk[1]) - part
                rest -= part
                arrived = cast(date, chunk[0])
                if arrived > filled:
                    late.setdefault(symbol, []).append((part, arrived))
    return {
        symbol: [(part / wanted[symbol], day) for part, day in parts if wanted.get(symbol)]
        for symbol, parts in late.items()
    }


def measure(
    picks: PicksResponse,
    closes: pd.DataFrame,
    benchmark: PicksBenchmark,
    today: date,
    bars: dict[str, pd.DataFrame] | None = None,
    cash: pd.Series | None = None,
    scope: PicksScope = "portfolio",
    through_next_open: bool = False,
    curves: dict[str, pd.Series] | None = None,
) -> tuple[PicksPerformance, pd.DataFrame]:
    """:func:`track`'s answer, and every trading day's gain since the start of the list
    (``picks``) and the benchmark (``benchmark``), unthinned, for a record of several
    lists; the frame is empty when nothing could be priced. In the ``picks`` scope a
    rebuild's sales are measured, for ``sales_return``, but left out of the return.

    With ``through_next_open``, everything still held at the period's end, the
    benchmark's money too, is measured on to the next session's open (a holding the next
    rebuild sells is sold at market then), once that open has happened and has prices
    in ``bars``; until then the list is measured to the last close, and the notice says
    so. The buy orders' cost against market buys and the cash they left idle stay
    measured within the period.

    ``curves``, when given, is filled with each priced pick's money day by day, as a
    multiple of what it started as (cash it waited in or was sold into included), which
    the performance adjusted by checks builds on."""
    assert picks.id is not None
    start = start_day(picks.generated_at)
    finish = min(today, ends_on(picks))
    ended = today > ends_on(picks)
    window = closes[closes.index <= pd.Timestamp(finish)] if not closes.empty else closes
    next_day, open_notice = (
        _next_open(picks, today, bars, benchmark)
        if through_next_open
        else (
            None,
            None,
        )
    )
    no_open: list[str] = []

    def opened(symbol: str) -> tuple[float, float] | None:
        """The security's open on ``next_day`` and its last close in the period."""
        frame = (bars or {}).get(symbol)
        if next_day is None or frame is None:
            return None
        before = frame[frame.index <= pd.Timestamp(finish)].dropna(subset=["Close"])
        on = frame[frame.index == pd.Timestamp(next_day)]
        if before.empty or on.empty:
            return None
        price = _finite(on["Open"].iloc[0]) or _finite(on["Close"].iloc[0])
        close = float(before["Close"].iloc[-1])
        return (price, close) if price and close > 0 else None

    def to_open(value: pd.Series, parts: list[tuple[str, float]]) -> pd.Series:
        """``value`` with a point at ``next_day``: each part (a security, and the money in
        it at the end, in the curve's units) moved from its last close to that open."""
        if next_day is None or value.empty:
            return value
        end = float(value.iloc[-1])
        for symbol, amount in parts:
            found = opened(symbol)
            if found is None:
                if amount:
                    no_open.append(symbol)
                continue
            end += amount * (found[0] / found[1] - 1)
        extended: pd.Series = pd.concat([value, pd.Series([end], index=[pd.Timestamp(next_day)])])
        return extended

    # What each order did against a market buy at the first open: (money, gain over the
    # market buy, sessions its money sat in cash).
    order_parts: list[tuple[float, float, int]] = []
    performances: list[PickPerformance] = []
    growth: dict[str, pd.Series] = {}
    # The share of each pick's money counted from the last close before the list: all of
    # it for a pick measured without an order, else what a rebuild kept of a holding.
    from_close: dict[str, float] = {}
    missing: list[str] = []
    session, during = first_session(picks)
    seen = _seen_prices(picks)
    kept_weights = _kept_weights(picks)
    late = _late_money(picks, window, bars, start, finish)
    for pick in picks.report.picks:
        series = window[pick.symbol] if pick.symbol in window.columns else pd.Series(dtype=float)
        first = _start_index(series, start)
        if first is None:
            missing.append(pick.symbol)
            performances.append(
                PickPerformance(symbol=pick.symbol, weight=pick.weight, status="unpriced")
            )
            continue
        base = float(series.loc[first])
        relative = (series[series.index >= first] / base).ffill()
        latest = _finite(series.dropna().iloc[-1])
        held = min(1.0, kept_weights.get(pick.symbol, 0.0) / pick.weight) if pick.weight else 0.0
        frame = (bars or {}).get(pick.symbol)
        # Dividends since lower the adjusted prices before them; scale the order's prices,
        # set against the day's price, the same way.
        then = seen.get(pick.symbol)
        scale = base / then if then else 1.0
        # What was already held, watched by the list's exits from its first session.
        kept: Replay | None = None
        kept_curve = relative
        if (
            held > 0
            and pick.order is not None
            and frame is not None
            and (pick.order.stop_loss is not None or pick.order.take_profit is not None)
        ):
            kept = replay_kept(pick.order, frame, session, finish, base, scale)
            if kept is not None:
                opening = pd.Timestamp(kept.value.index[0])
                kept_curve = pd.concat([relative[relative.index < opening], kept.value])
        kept_sold = kept is not None and kept.sold_on is not None
        if pick.order is not None and frame is not None and held < 1:
            other, exits = _alternative(pick, picks, window, bars, start)
            played = replay(pick.order, frame, session, finish, scale, during, other, exits)
            twin = replay(market_twin(pick.order), frame, session, finish, scale, during)
            if played is not None and twin is not None:
                if played.filled_on is None:
                    idle = len(played.value)
                else:
                    idle = int((played.value.index < pd.Timestamp(played.filled_on)).sum())
                order_parts.append(
                    (
                        pick.weight * (1 - held),
                        float(played.value.iloc[-1]) - float(twin.value.iloc[-1]),
                        idle,
                    )
                )
            if played is not None and played.filled_on is not None and late.get(pick.symbol):
                # Part of the money came from a sale that filled after the buy: that part
                # is bought at the open on the day the sale filled, guarded by the exits
                # of what it was bought in.
                owned = (bars or {}).get(played.switched_to or pick.symbol)
                if played.switched_to is None:
                    guards: tuple[float | None, float | None] = (
                        None if pick.order.stop_loss is None else pick.order.stop_loss * scale,
                        None if pick.order.take_profit is None else pick.order.take_profit * scale,
                    )
                else:
                    guards = exits
                parts: list[tuple[float, pd.Series]] = []
                for share, day in late[pick.symbol]:
                    curve = bought_at_open(owned, played.value.index, day, guards)
                    if curve is not None:
                        parts.append((share, curve))
                if parts:
                    on_time = max(0.0, 1.0 - sum(share for share, _ in parts))
                    later = played.value * on_time + sum(
                        (curve * share for share, curve in parts),
                        start=pd.Series(0.0, index=played.value.index),
                    )
                    days = listed(
                        [f"{day:%b %-d}" for day in sorted({day for _, day in late[pick.symbol]})]
                    )
                    played = replace(
                        played,
                        value=later,
                        note=(
                            f"{played.note or ''} {percent_text(1 - on_time)} of its money "
                            f"came from sales that filled on {days}, so that part was bought "
                            "at the open then."
                        ).strip(),
                    )
            if played is not None:
                value = played.value
                status = played.status
                note = played.note
                bought = played.fill_price
                sold_on, sold_by = played.sold_on, played.sold_by
                exit_price = played.exit_price
                if held > 0:
                    # What was already held is counted from the last close before the list,
                    # as it was owned through the time before the first order could fill.
                    value = _aligned([(held, kept_curve), (1 - held, played.value)])
                    exited = ""
                    if kept is not None and kept_sold:
                        name = "stop-loss" if kept.sold_by == "stop_loss" else "profit target"
                        exited = (
                            f", and its {name} sold that part {kept.sold_on:%b %-d} at "
                            f"{_money((kept.exit_price or 0.0) / scale)}"
                        )
                    note = (
                        f"{percent_text(held)} of it was already held, counted from the close "
                        f"on {pd.Timestamp(first):%b %-d} at {_money(base / scale)}{exited}; "
                        f"the rest was to be bought: {played.note or ''}"
                    ).strip()
                    if status in ("waiting", "not_filled"):
                        status = "held"
                    if kept is not None and kept_sold and played.status != "held":
                        # Nothing is left held: the exit sold the kept part, and the rest
                        # was sold too or never bought.
                        status = "sold"
                        if played.sold_on is None:
                            sold_on, sold_by = kept.sold_on, kept.sold_by
                            exit_price = kept.exit_price
                    # The average price paid, weighting each part by its money.
                    bought = (
                        base
                        if bought is None or played.status in ("waiting", "not_filled")
                        else 1 / (held / base + (1 - held) / bought)
                    )
                if next_day is not None:
                    # Money an exit sold stays in cash to the next open.
                    invested = (
                        [(pick.symbol, held * float(kept_curve.iloc[-1]))]
                        if held > 0 and not kept_sold
                        else []
                    )
                    if played.status == "held":
                        invested.append(
                            (
                                played.switched_to or pick.symbol,
                                (1 - held) * float(played.value.iloc[-1]),
                            )
                        )
                    value = to_open(value, invested)
                growth[pick.symbol] = value
                from_close[pick.symbol] = held
                last_value = float(value.iloc[-1])
                if played.switched_to is not None:
                    # Bought in the pick's place: the prices are the alternative's own.
                    paid = played.fill_price
                    start_price = None if paid is None else round(paid, 4)
                    latest_price = (
                        None if paid is None else round(paid * float(played.value.iloc[-1]), 4)
                    )
                else:
                    start_price = None if bought is None else round(bought / scale, 4)
                    found = opened(pick.symbol) if exit_price is None else None
                    last_price = (
                        found[0] if found is not None else (exit_price if exit_price else latest)
                    )
                    latest_price = None if last_price is None else round(last_price / scale, 4)
                performances.append(
                    PickPerformance(
                        symbol=pick.symbol,
                        weight=pick.weight,
                        start_price=start_price,
                        latest_price=latest_price,
                        gain=round(last_value - 1, 6),
                        status=status,  # type: ignore[arg-type]
                        filled_on=played.filled_on,
                        sold_on=sold_on,
                        sold_by=sold_by,  # type: ignore[arg-type]
                        switched_to=played.switched_to,
                        added_to_pick=played.added_to_pick,
                        note=note,
                    )
                )
                continue
        # Measured from the close: a pick from before orders, or one a rebuild kept whole,
        # whose kept part an exit may have sold.
        if held >= 1 and kept is not None:
            relative = kept_curve
        if kept_sold and kept is not None and held >= 1:
            latest = kept.exit_price
        elif next_day is not None:
            relative = to_open(relative, [(pick.symbol, float(relative.iloc[-1]))])
            found = opened(pick.symbol)
            if found is not None and latest is not None:
                latest = found[0]
        growth[pick.symbol] = relative
        from_close[pick.symbol] = 1.0
        gain = None if latest is None else float(relative.iloc[-1]) - 1
        whole = held >= 1 and kept is not None
        exit_by = kept.sold_by if whole and kept is not None else None
        performances.append(
            PickPerformance(
                symbol=pick.symbol,
                weight=pick.weight,
                start_price=round(base, 4),
                latest_price=None if latest is None else round(latest, 4),
                gain=None if gain is None else round(gain, 6),
                status="sold" if whole and kept_sold else "held",
                sold_on=kept.sold_on if whole and kept is not None else None,
                sold_by=exit_by,  # type: ignore[arg-type]
                note=(
                    f"Already held at its weight, so no order: counted from the close on "
                    f"{pd.Timestamp(first):%b %-d}, before the list was made."
                    + (f" {kept.note}" if whole and kept is not None and kept.note else "")
                    if held >= 1 and pick.order is not None
                    else None
                ),
            )
        )
    priced_weight = sum(p.weight for p in performances if p.gain is not None)
    for performance in performances:
        if performance.gain is not None and priced_weight > 0:
            performance.contribution = round(
                performance.weight / priced_weight * performance.gain, 6
            )

    # A rebuild's sales, counted from the last close before the list to the sale, so the
    # time between is counted for every holding, whether Claude kept it or sold it.
    sales: dict[str, pd.Series] = {}
    sale_shares: dict[str, float] = {}
    unpriced_sales: list[str] = []
    for sell, share in _sold_weights(picks):
        symbol = sell.symbol.upper()
        key = f"{symbol}#{sell.portfolio}" if sell.portfolio is not None else symbol
        series = window[symbol] if symbol in window.columns else pd.Series(dtype=float)
        first = _start_index(series, start)
        frame = (bars or {}).get(symbol)
        if first is None or frame is None:
            unpriced_sales.append(symbol)
            continue
        base = float(series.loc[first])
        relative = (series[series.index >= first] / base).ffill()
        then = seen.get(symbol) or next(
            (h.price for h in picks.context.holdings if h.symbol.upper() == symbol and h.price),
            None,
        )
        scale = base / then if then else 1.0
        sold = replay_sale(sell, frame, session, finish, scale, during)
        if sold is not None:
            day, price = sold
            relative = relative.copy()
            relative[relative.index >= pd.Timestamp(day)] = price / base
        elif next_day is not None:
            relative = to_open(relative, [(symbol, float(relative.iloc[-1]))])
        sales[key] = relative
        sale_shares[key] = share
    sold_total = (
        sum(sale_shares[key] * (float(curve.iloc[-1]) - 1) for key, curve in sales.items())
        if sales
        else 0.0
    )
    sales_return = _finite(round(sold_total, 6)) if sales else None
    if scope == "picks":
        counted_sales: dict[str, pd.Series] = {}
        sold_total = 0.0
    else:
        counted_sales = sales
    total = (
        round(sum(p.contribution or 0.0 for p in performances) + sold_total, 6)
        if priced_weight > 0
        else None
    )

    bench = window[benchmark] if benchmark in window.columns else pd.Series(dtype=float)
    bench_first = _start_index(bench, start)
    bench_growth = None
    if bench_first is not None:
        since_close = (bench[bench.index >= bench_first] / float(bench.loc[bench_first])).ffill()
        # The benchmark's money goes in when the list's does: what was counted from the
        # last close (held, or measured without an order) from then, the rest as a market
        # order would have bought it, so neither gains a move the other missed.
        held_share = (
            sum(p.weight / priced_weight * from_close.get(p.symbol, 0.0) for p in performances)
            if priced_weight > 0
            else 1.0
        )
        held_share = min(1.0, held_share + sum(sale_shares[k] for k in counted_sales))
        entry = _entry_curve(bench, (bars or {}).get(benchmark), session, during)
        if entry is None or held_share >= 1:
            bench_growth = since_close
        else:
            bench_growth = _aligned([(held_share, since_close), (1 - held_share, entry)])
        if next_day is not None:
            bench_growth = to_open(bench_growth, [(benchmark, float(bench_growth.iloc[-1]))])
    bench_return = None if bench_growth is None else _finite(bench_growth.dropna().iloc[-1] - 1)

    series_points: list[PerformancePoint] = []
    joined = pd.DataFrame()
    if growth:
        frame = pd.DataFrame(growth).sort_index().ffill()
        weights = pd.Series(
            {p.symbol: p.weight / priced_weight for p in performances if p.gain is not None}
        )
        value = frame.fillna(1.0).mul(weights, axis=1).sum(axis=1) - 1
        if counted_sales:
            sale_frame = pd.DataFrame(counted_sales)
            sale_frame = sale_frame.reindex(frame.index.union(sale_frame.index))
            sale_frame = sale_frame.sort_index().ffill().fillna(1.0)
            value = value.reindex(sale_frame.index).ffill().fillna(0.0) + (sale_frame - 1).mul(
                pd.Series({k: sale_shares[k] for k in counted_sales}), axis=1
            ).sum(axis=1)
        joined = pd.DataFrame({"picks": value})
        if bench_growth is not None:
            joined["benchmark"] = bench_growth - 1
            joined = joined.sort_index().ffill()
        series_points = points_of(joined)
        if curves is not None:
            curves.update({p.symbol: growth[p.symbol] for p in performances if p.gain is not None})

    first_days = [g.index[0] for g in growth.values()]
    notices = []
    unfilled = [p.symbol for p in performances if p.status == "not_filled"]
    if unfilled:
        notices.append(
            f"{listed(unfilled)} {'was' if len(unfilled) == 1 else 'were'} not bought: "
            f"{'its' if len(unfilled) == 1 else 'their'} buy order did not fill, so "
            f"{'its' if len(unfilled) == 1 else 'their'} money counts as cash, earning nothing."
        )
    waiting = [p.symbol for p in performances if p.status == "waiting"]
    if waiting:
        notices.append(
            f"{listed(waiting)} {'is' if len(waiting) == 1 else 'are'} not bought yet: until "
            f"{'its' if len(waiting) == 1 else 'their'} order fills, "
            f"{'its' if len(waiting) == 1 else 'their'} money counts as cash, earning nothing."
        )
    if missing:
        notices.append(
            f"No prices for {listed(missing)}: the list's return counts the other picks, "
            "their weights scaled up to fill its share."
        )
    if sales and sales_return is not None:
        sold_names = listed(list(dict.fromkeys(key.split("#")[0] for key in sales)))
        notices.append(
            f"The holdings sold ({sold_names}) count from the close before the list until "
            f"each sale, as the ones kept do: {sales_return * 100:+.2f} points of the return."
            if scope == "portfolio"
            else f"Only what Claude said to hold is counted: the holdings sold ({sold_names}) "
            f"are left out. Counting them, as the whole portfolio does, would add "
            f"{sales_return * 100:+.2f} points."
        )
    if unpriced_sales:
        notices.append(
            f"No prices for {listed(list(dict.fromkeys(unpriced_sales)))}, sold to make room, "
            "so the move before the sale is left out."
        )
    if bench_return is None:
        notices.append(f"{BENCHMARK_NAMES[benchmark]} could not be priced.")
    if open_notice:
        notices.append(open_notice)
    if next_day is not None and no_open:
        notices.append(
            f"No open on {next_day:%b %-d} for {listed(list(dict.fromkeys(no_open)))}, so "
            f"{'it is' if len(set(no_open)) == 1 else 'they are'} measured to the last close."
        )
    stats = list_stats(performances, joined, bench_return, cash)
    ordered = sum(money for money, _, _ in order_parts)
    idle_money = sum(money for money, _, sessions in order_parts if sessions > 0)
    shares = priced_weight if priced_weight > 0 else 1.0
    result = PicksPerformance(
        id=picks.id,
        benchmark=benchmark,
        benchmark_name=BENCHMARK_NAMES[benchmark],
        start=pd.Timestamp(min(first_days)).date() if first_days else None,
        as_of=series_points[-1].date if series_points else None,
        ends_on=ends_on(picks),
        ended=ended,
        total_return=total,
        benchmark_return=None if bench_return is None else round(bench_return, 6),
        excess_return=(
            None if total is None or bench_return is None else round(total - bench_return, 6)
        ),
        picks=performances,
        series=series_points,
        notice=" ".join(notices) or None,
        stats=stats,
        scope=scope,
        rebuild=picks.context.rebuild,
        sales_return=sales_return,
        order_cost=(
            _finite(round(sum(money * gain for money, gain, _ in order_parts) / shares, 6))
            if ordered > 0
            else None
        ),
        idle_money=_finite(round(idle_money / shares, 6)) if ordered > 0 else None,
        idle_sessions=(
            _finite(
                round(
                    sum(money * sessions for money, _, sessions in order_parts if sessions > 0)
                    / idle_money,
                    2,
                )
            )
            if idle_money > 0
            else None
        ),
        order_review=order_review(picks, performances),
        turnover=planned_turnover(picks),
        spread_cost=spread_cost(picks),
        through_next_open=through_next_open,
        next_open=next_day,
    )
    return result, joined


def points_of(joined: pd.DataFrame) -> list[PerformancePoint]:
    """``joined`` (each day's gain of the list, ``picks``, and of ``benchmark``) as the
    answer's series, thinned to :data:`MAX_POINTS`, keeping its last day."""
    step = max(1, math.ceil(len(joined) / MAX_POINTS))
    thinned = joined.iloc[::step]
    if len(joined) and thinned.index[-1] != joined.index[-1]:
        thinned = pd.concat([thinned, joined.iloc[[-1]]])
    return [
        PerformancePoint(
            date=cast(pd.Timestamp, day).date(),
            picks=_finite(round(row["picks"], 6)),
            benchmark=_finite(round(row["benchmark"], 6)) if "benchmark" in row else None,
        )
        for day, row in thinned.iterrows()
    ]


def _next_open(
    picks: PicksResponse,
    today: date,
    bars: dict[str, pd.DataFrame] | None,
    benchmark: str,
) -> tuple[date | None, str | None]:
    """The session after the holding period's last, when its open has happened and the
    benchmark's bars (else any) price it; else ``None`` and why, in a sentence."""
    following = sessions_after(ends_on(picks) + timedelta(days=1), 1)
    frames = [frame for frame in [(bars or {}).get(benchmark), *(bars or {}).values()]]
    priced = any(
        frame is not None and (frame.index == pd.Timestamp(following)).any() for frame in frames
    )
    if today < following or not priced:
        return None, (
            f"The next open, on {following:%b %-d}, has not happened yet"
            f"{'' if today < following else ' or has no prices yet'}, so the list is "
            "measured to the last close of its holding period."
        )
    return following, None


def order_review(picks: PicksResponse, performances: list[PickPerformance]) -> str | None:
    """How each limit or stop-limit buy of ``picks`` went, a line each, from the replay's
    notes: what the next list's handoff carries, so its limits can be set better. ``None``
    when the list had no such order."""
    notes = {p.symbol: p.note for p in performances}
    lines = []
    for pick in picks.report.picks:
        order = pick.order
        if order is None or order.order_type == "market" or order.limit_price is None:
            continue
        kind = "stop-limit" if order.order_type == "stop_limit" else "limit"
        note = notes.get(pick.symbol) or "No prices to replay it on."
        lines.append(f"- {pick.symbol}, {kind} {_money(order.limit_price)}: {note}")
    return "\n".join(lines) or None


def list_stats(
    performances: list[PickPerformance],
    gains: pd.DataFrame,
    benchmark_return: float | None,
    cash: pd.Series | None,
) -> PicksListStats | None:
    """One list's measures beyond its return: the risk of its daily ``gains`` (columns
    ``picks`` and ``benchmark``, each day's gain since the start) beside the benchmark's,
    and how many of ``performances`` beat ``benchmark_return``; ``None`` when nothing was
    priced."""
    if gains.empty or "picks" not in gains:
        return None
    bench = daily_returns(gains["benchmark"]) if "benchmark" in gains else None
    own = daily_returns(gains["picks"])
    priced = [p for p in performances if p.gain is not None]
    best = max(priced, key=lambda p: p.gain or 0.0, default=None)
    worst = min(priced, key=lambda p: p.gain or 0.0, default=None)
    return PicksListStats(
        picks=risk_stats(own, cash, bench),
        benchmark=None if bench is None else risk_stats(bench, cash),
        priced=len(priced),
        beat_benchmark=(
            0
            if benchmark_return is None
            else sum(1 for p in priced if (p.gain or 0.0) > benchmark_return)
        ),
        best_symbol=None if best is None else best.symbol,
        best_gain=None if best is None else best.gain,
        worst_symbol=None if worst is None else worst.symbol,
        worst_gain=None if worst is None else worst.gain,
    )


def record_returns(
    measured: list[tuple[PicksPerformance, pd.DataFrame]],
) -> tuple[pd.Series, pd.Series]:
    """The daily returns of running the lists in ``measured`` side by side
    (:func:`app.stats.picks_stats.blended_returns`), and the benchmark's on the same
    days."""
    curves = [daily_returns(g["picks"]) for _, g in measured if not g.empty and "picks" in g]
    benches = [
        daily_returns(g["benchmark"]) for _, g in measured if not g.empty and "benchmark" in g
    ]
    own = blended_returns(curves)
    # The benchmark is the same on every list's days, so its return on each held day is
    # taken from whichever list holds it.
    bench = (
        pd.concat(benches, axis=1).mean(axis=1, skipna=True).reindex(own.index)
        if benches
        else pd.Series(dtype=float)
    )
    return own, bench


def record_skill(
    measured: list[tuple[PicksPerformance, pd.DataFrame]],
    own: pd.Series,
    bench: pd.Series,
    cash: pd.Series | None,
    benchmark: PicksBenchmark,
) -> RecordSkill | None:
    """What separates skill from luck in the record: the lists' excess returns with their
    interval, the daily excess with Newey-West errors, the Sharpe ratio's evidence against
    the benchmark's, the share of lists that beat it with its interval, and the lead after
    estimated spreads. The factor-adjusted alpha needs factor data, which the caller
    adds. ``None`` with nothing measured."""
    compared = [p.excess_return for p, _ in measured if p.excess_return is not None]
    if not compared and own.empty:
        return None
    joined = pd.DataFrame({"r": own, "b": bench}).dropna()
    evidence = sharpe_evidence(joined["r"], cash, joined["b"]) if not joined.empty else None
    costs = [p.spread_cost for p, _ in measured if p.spread_cost is not None]
    average_cost = _finite(round(sum(costs) / len(costs), 6)) if costs else None
    average_excess = sum(compared) / len(compared) if compared else None
    return RecordSkill(
        excess=mean_interval(compared),
        daily_excess=newey_west_interval(joined["r"] - joined["b"]) if not joined.empty else None,
        sharpe=evidence,
        beat=wilson(sum(1 for e in compared if e > 0), len(compared)),
        spread_cost=average_cost,
        excess_after_spreads=(
            _finite(round(average_excess - average_cost, 6))
            if average_excess is not None and average_cost is not None
            else None
        ),
        verdict=luck_verdict(evidence, benchmark, len(measured)),
    )


def record(
    measured: list[tuple[PicksPerformance, pd.DataFrame]],
    benchmark: PicksBenchmark,
    cash: pd.Series | None = None,
    scope: PicksScope = "portfolio",
    horizons: Sequence[float] | None = None,
) -> PicksRecord:
    """The lists in ``measured`` (each :func:`measure`'s answer) as one record: how many
    beat the benchmark, their average excess return and its spread, and the risk of
    running them side by side (:func:`app.stats.picks_stats.blended_returns`) beside the
    benchmark's on the same days. ``scope`` names what the lists were measured counting.
    ``horizons``, each list's holding period in weeks in the same order, turns the lists'
    average planned turnover into one over a year."""
    compared = [p.excess_return for p, _ in measured if p.excess_return is not None]
    own, bench = record_returns(measured)
    series: list[PerformancePoint] = []
    total = bench_total = None
    if not own.empty:
        growth = (1.0 + own).cumprod() - 1.0
        bench_growth = (1.0 + bench.fillna(0.0)).cumprod() - 1.0 if not bench.empty else None
        total = _finite(round(float(growth.iloc[-1]), 6))
        if bench_growth is not None:
            bench_total = _finite(round(float(bench_growth.iloc[-1]), 6))
        step = max(1, math.ceil(len(growth) / MAX_POINTS))
        days = list(growth.index[::step])
        if days[-1] != growth.index[-1]:
            days.append(growth.index[-1])
        series = [
            PerformancePoint(
                date=cast(pd.Timestamp, day).date(),
                picks=_finite(round(float(growth.loc[day]), 6)),
                benchmark=(
                    None
                    if bench_growth is None
                    else _finite(round(float(bench_growth.loc[day]), 6))
                ),
            )
            for day in days
        ]
        # Start from nothing gained at the close the first list is measured from, as one
        # list's chart does, so the record starts at its stake.
        starts = [p.start for p, _ in measured if p.start is not None]
        if starts and min(starts) < series[0].date:
            series.insert(
                0,
                PerformancePoint(
                    date=min(starts), picks=0.0, benchmark=None if bench_growth is None else 0.0
                ),
            )
    unmeasured = len(measured) - len(compared)
    # What the buy orders gained or cost against market buys, each list's, oldest first.
    costs = sorted(
        (
            ListOrderCost(
                id=p.id,
                start=p.start,
                order_cost=p.order_cost,
                idle_money=p.idle_money,
                idle_sessions=p.idle_sessions,
            )
            for p, _ in measured
            if p.order_cost is not None
        ),
        key=lambda cost: cost.start or date.min,
    )
    turnover, annual_turnover = _record_turnover(measured, horizons)
    return PicksRecord(
        benchmark=benchmark,
        benchmark_name=BENCHMARK_NAMES[benchmark],
        scope=scope,
        lists=len(measured),
        measured=len(compared),
        beat_benchmark=sum(1 for excess in compared if excess > 0),
        average_excess=(round(sum(compared) / len(compared), 6) if compared else None),
        excess_spread=(
            round(float(pd.Series(compared).std(ddof=1)), 6) if len(compared) >= 2 else None
        ),
        total_return=total,
        benchmark_return=bench_total,
        picks=None if own.empty else risk_stats(own, cash, None if bench.empty else bench),
        benchmark_stats=None if bench.dropna().empty else risk_stats(bench.dropna(), cash),
        series=series,
        notice=(
            f"{unmeasured} of the lists chosen could not be measured against the benchmark "
            "yet, so the counts leave them out."
            if unmeasured
            else None
        ),
        order_cost=(_finite(round(sum(c.order_cost or 0.0 for c in costs), 6)) if costs else None),
        idle_sessions=(
            _finite(
                round(
                    sum((c.idle_money or 0.0) * (c.idle_sessions or 0.0) for c in costs)
                    / len(costs),
                    2,
                )
            )
            if costs
            else None
        ),
        order_costs=costs,
        average_turnover=turnover,
        annual_turnover=annual_turnover,
        skill=record_skill(measured, own, bench, cash, benchmark),
    )


def twin_record(
    pairs: list[
        tuple[tuple[PicksPerformance, pd.DataFrame], tuple[PicksPerformance, pd.DataFrame]]
    ],
    benchmark: PicksBenchmark,
    cash: pd.Series | None,
    turnovers: Sequence[float | None] = (),
) -> TwinRecord | None:
    """The score-only twins of the lists in ``pairs`` (each Claude's list measured and its
    twin measured, oldest first) as one record, beside Claude's lists over the same ones:
    the twins' return, risk, and series, and how much Claude's choices added per list.
    ``turnovers`` are the twins' own. ``None`` without a pair."""
    if not pairs:
        return None
    claude = record([own for own, _ in pairs], benchmark, cash)
    twins = record([twin for _, twin in pairs], benchmark, cash)
    each = [
        round(own.total_return - twin.total_return, 6)
        for (own, _), (twin, _) in pairs
        if own.total_return is not None and twin.total_return is not None
    ]
    traded = [t for t in turnovers if t is not None]
    costs = [twin.spread_cost for _, (twin, _) in pairs if twin.spread_cost is not None]
    return TwinRecord(
        lists=len(pairs),
        total_return=twins.total_return,
        benchmark_return=twins.benchmark_return,
        claude_return=claude.total_return,
        average_excess=twins.average_excess,
        versus=_finite(round(sum(each) / len(each), 6)) if each else None,
        versus_each=each,
        versus_interval=mean_interval(each),
        stats=twins.picks,
        series=twins.series,
        average_turnover=_finite(round(sum(traded) / len(traded), 6)) if traded else None,
        spread_cost=_finite(round(sum(costs) / len(costs), 6)) if costs else None,
    )


def _record_turnover(
    measured: list[tuple[PicksPerformance, pd.DataFrame]], horizons: Sequence[float] | None
) -> tuple[float | None, float | None]:
    """The lists' average planned turnover, and the same over a year (each list's times
    the lists of its length a year holds, averaged), among the lists that rebuilt."""
    found = [p.turnover for p, _ in measured]
    planned = [turnover for turnover in found if turnover is not None]
    if not planned:
        return None, None
    yearly = (
        [
            turnover * WEEKS_A_YEAR / weeks
            for turnover, weeks in zip(found, horizons, strict=True)
            if turnover is not None and weeks > 0
        ]
        if horizons is not None and len(horizons) == len(found)
        else []
    )
    return (
        _finite(round(sum(planned) / len(planned), 6)),
        _finite(round(sum(yearly) / len(yearly), 6)) if yearly else None,
    )


def history_period(oldest: date, today: date) -> str:
    """The shortest lookback of daily bars that reaches back before ``oldest``."""
    days = (today - oldest).days + 10
    for period, length in (("1mo", 28), ("3mo", 88), ("6mo", 180), ("1y", 362), ("2y", 727)):
        if days <= length:
            return period
    return "5y" if days <= 1820 else "10y"
