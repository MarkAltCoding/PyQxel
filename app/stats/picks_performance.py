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
a pick's part that was already held is measured from that close, not bought again, and
each sale adds its holding's move from that close to the sale
(:func:`app.stats.picks_orders.replay_sale`). Counting it for every holding, not only
those kept, means no choice of what to keep can gain from a move already seen.

The benchmark's money goes in when the list's does: the share counted from the last close
from that close, the rest as a market order placed with the list's would have bought it
(the first session's open, or its close when the list was made during it). Measuring
stops when the holding period ends, so a list's record is frozen then and stays as it
was. Nothing here fetches prices.
"""

import math
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import cast
from zoneinfo import ZoneInfo

import pandas as pd

from app.core.text import listed
from app.core.clock import market_day
from app.stats.picks_orders import replay, replay_sale
from app.stats.schedule import holding_window
from app.models.picks import (
    BENCHMARK_NAMES,
    PerformancePoint,
    PickPerformance,
    PicksBenchmark,
    PicksListStats,
    PicksPerformance,
    PicksRecord,
    PicksResponse,
    PicksScope,
    PickSell,
)
from app.stats.picks_stats import blended_returns, daily_returns, risk_stats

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
) -> PicksPerformance:
    """How ``picks`` have done, from ``closes`` (adjusted closes, a column per symbol and
    the benchmark's, indexed by date) and ``bars`` (each symbol's adjusted ``Open``,
    ``High``, ``Low``, and ``Close``, indexed by date, which the picks' orders are replayed
    on), up to ``today`` or the end of the holding period, with its risk measured against
    ``cash`` (each day's Treasury bill return), counting what ``scope`` says, as
    :func:`measure` does."""
    return measure(picks, closes, benchmark, today, bars, cash, scope)[0]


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


def _bought_from(bars: pd.DataFrame | None, index: pd.Index, day: date) -> pd.Series | None:
    """Money put in a security at the open of the first session on or after ``day``, from
    its ``bars``, as a multiple of what it started as on ``index``: 1 before then."""
    if bars is None:
        return None
    after = bars[bars.index >= pd.Timestamp(day)].dropna(subset=["Close"])
    if after.empty:
        return None
    opened = _finite(after["Open"].iloc[0])
    paid = opened if opened else float(after["Close"].iloc[0])
    if paid <= 0:
        return None
    curve = after["Close"] / paid
    return curve.reindex(index.union(curve.index)).ffill().reindex(index).fillna(1.0)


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
        instead = pick.order.instead
        other = None if instead is None else bars.get(instead.symbol)
        played = replay(pick.order, frame, session, finish, scale, during, other)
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
) -> tuple[PicksPerformance, pd.DataFrame]:
    """:func:`track`'s answer, and every trading day's gain since the start of the list
    (``picks``) and the benchmark (``benchmark``), unthinned, for a record of several
    lists; the frame is empty when nothing could be priced. In the ``picks`` scope a
    rebuild's sales are measured, for ``sales_return``, but left out of the return."""
    assert picks.id is not None
    start = start_day(picks.generated_at)
    finish = min(today, ends_on(picks))
    ended = today > ends_on(picks)
    window = closes[closes.index <= pd.Timestamp(finish)] if not closes.empty else closes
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
        if pick.order is not None and frame is not None and held < 1:
            # Dividends since lower the adjusted prices before them; scale the order's
            # prices, set against the day's price, the same way.
            then = seen.get(pick.symbol)
            scale = base / then if then else 1.0
            instead = pick.order.instead
            other = None if instead is None else (bars or {}).get(instead.symbol)
            played = replay(pick.order, frame, session, finish, scale, during, other)
            if played is not None and played.filled_on is not None and late.get(pick.symbol):
                # Part of the money came from a sale that filled after the buy: that part
                # is bought at the open on the day the sale filled.
                owned = (bars or {}).get(played.switched_to or pick.symbol)
                parts: list[tuple[float, pd.Series]] = []
                for share, day in late[pick.symbol]:
                    curve = _bought_from(owned, played.value.index, day)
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
                if held > 0:
                    # What was already held is counted from the last close before the list,
                    # as it was owned through the time before the first order could fill.
                    value = _aligned([(held, relative), (1 - held, played.value)])
                    note = (
                        f"{percent_text(held)} of it was already held, counted from the close "
                        f"on {pd.Timestamp(first):%b %-d} at {_money(base / scale)}; the rest "
                        f"was to be bought: {played.note or ''}"
                    ).strip()
                    if status in ("waiting", "not_filled"):
                        status = "held"
                    # The average price paid, weighting each part by its money.
                    bought = (
                        base
                        if bought is None or played.status in ("waiting", "not_filled")
                        else 1 / (held / base + (1 - held) / bought)
                    )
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
                    latest_price = (
                        None
                        if latest is None
                        else round((played.exit_price if played.exit_price else latest) / scale, 4)
                    )
                performances.append(
                    PickPerformance(
                        symbol=pick.symbol,
                        weight=pick.weight,
                        start_price=start_price,
                        latest_price=latest_price,
                        gain=round(last_value - 1, 6),
                        status=status,  # type: ignore[arg-type]
                        filled_on=played.filled_on,
                        sold_on=played.sold_on,
                        sold_by=played.sold_by,  # type: ignore[arg-type]
                        switched_to=played.switched_to,
                        note=note,
                    )
                )
                continue
        growth[pick.symbol] = relative
        from_close[pick.symbol] = 1.0
        gain = None if latest is None else latest / base - 1
        performances.append(
            PickPerformance(
                symbol=pick.symbol,
                weight=pick.weight,
                start_price=round(base, 4),
                latest_price=None if latest is None else round(latest, 4),
                gain=None if gain is None else round(gain, 6),
                note=(
                    f"Already held at its weight, so no order: counted from the close on "
                    f"{pd.Timestamp(first):%b %-d}, before the list was made."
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
        step = max(1, math.ceil(len(joined) / MAX_POINTS))
        thinned = joined.iloc[::step]
        if len(joined) and thinned.index[-1] != joined.index[-1]:
            thinned = pd.concat([thinned, joined.iloc[[-1]]])
        series_points = [
            PerformancePoint(
                date=cast(pd.Timestamp, day).date(),
                picks=_finite(round(row["picks"], 6)),
                benchmark=_finite(round(row["benchmark"], 6)) if "benchmark" in row else None,
            )
            for day, row in thinned.iterrows()
        ]

    first_days = [g.index[0] for g in growth.values()]
    notices = []
    unfilled = [p.symbol for p in performances if p.status in ("not_filled", "waiting")]
    if unfilled:
        notices.append(
            f"{listed(unfilled)} {'was' if len(unfilled) == 1 else 'were'} not bought: "
            f"{'its' if len(unfilled) == 1 else 'their'} buy order did not fill, so "
            f"{'its' if len(unfilled) == 1 else 'their'} money counts as cash, earning nothing."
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
    stats = list_stats(performances, joined, bench_return, cash)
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
    )
    return result, joined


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


def record(
    measured: list[tuple[PicksPerformance, pd.DataFrame]],
    benchmark: PicksBenchmark,
    cash: pd.Series | None = None,
    scope: PicksScope = "portfolio",
) -> PicksRecord:
    """The lists in ``measured`` (each :func:`measure`'s answer) as one record: how many
    beat the benchmark, their average excess return and its spread, and the risk of
    running them side by side (:func:`app.stats.picks_stats.blended_returns`) beside the
    benchmark's on the same days. ``scope`` names what the lists were measured counting."""
    compared = [p.excess_return for p, _ in measured if p.excess_return is not None]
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
    unmeasured = len(measured) - len(compared)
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
    )


def history_period(oldest: date, today: date) -> str:
    """The shortest lookback of daily bars that reaches back before ``oldest``."""
    days = (today - oldest).days + 10
    for period, length in (("1mo", 28), ("3mo", 88), ("6mo", 180), ("1y", 362), ("2y", 727)):
        if days <= length:
            return period
    return "5y" if days <= 1820 else "10y"
