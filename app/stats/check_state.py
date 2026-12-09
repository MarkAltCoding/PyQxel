"""The state a check on a run of Claude's Picks starts from: what the person would hold
now had they followed the run's plan and every earlier Claude check exactly.

The run is scored by :func:`app.stats.picks_performance.track`, so its fills, missed
orders, switches, and stops or targets already hit are the performance view's own. Each
earlier Claude check's sell or trim is then done at the open of the session after the
day it read (:func:`app.stats.picks_orders.replay_sale`, as a market sell), and the money
it frees is held as cash. It makes no network calls, so the performance adjusted by
checks can reuse it.
"""

from datetime import date, timedelta

import pandas as pd

from app.models.checks import CheckHolding, CheckState, EarlierAdvice, PicksCheck
from app.models.picks import PickPerformance, PicksBenchmark, PicksResponse, PickSell
from app.stats.picks_performance import ends_on, track
from app.stats.picks_orders import replay_sale

HELD_STATUSES: frozenset[str] = frozenset({"held"})
"""Statuses whose money is in the security; the rest of a pick's money is cash."""


def _value(pick: PickPerformance) -> float:
    """The pick's money now, as a share of the run's money at the start."""
    return pick.weight * (1.0 + (pick.gain or 0.0))


def _latest_close(frame: pd.DataFrame | None, today: date) -> tuple[date, float] | None:
    if frame is None or frame.empty:
        return None
    window = frame[frame.index <= pd.Timestamp(today)].dropna(subset=["Close"])
    if window.empty:
        return None
    return pd.Timestamp(window.index[-1]).date(), float(window["Close"].iloc[-1])


def _sale(
    symbol: str, day: date, bars: dict[str, pd.DataFrame], finish: date
) -> tuple[date, float] | None:
    """The open of the first session after ``day`` that ``symbol`` sold at, at market;
    ``None`` until that open has prices."""
    frame = bars.get(symbol)
    if frame is None or frame.empty:
        return None
    order = PickSell(
        symbol=symbol,
        name=symbol,
        action="sell",
        target_weight=0.0,
        reason="",
        order_type="market",
        time_in_force="day",
    )
    return replay_sale(order, frame, day + timedelta(days=1), finish)


def check_state(
    picks: PicksResponse,
    closes: pd.DataFrame,
    benchmark: PicksBenchmark,
    today: date,
    bars: dict[str, pd.DataFrame],
    checks: list[PicksCheck],
) -> CheckState:
    """The run ``picks`` as it stands on ``today``, on ``closes`` and ``bars`` (as for
    :func:`track`), with each earlier Claude check in ``checks`` applied in the order made.

    A sell sells all of what is still held; a trim sells down to its ``target_weight`` of
    the run's money at the sale. Advice on a pick no longer held (a stop sold it, its order
    never filled) does nothing, and a sale whose open has not come yet is listed with no
    ``sold_on`` and leaves the money in the pick.
    """
    performance = track(picks, closes, benchmark, today, bars)
    last = ends_on(picks)
    finish = min(today, last)
    plan = {pick.symbol: pick for pick in picks.report.picks}
    values = {pick.symbol: _value(pick) for pick in performance.picks}
    held = {pick.symbol: pick.status in HELD_STATUSES for pick in performance.picks}
    # The security each pick's money is in, and the pick each security belongs to.
    security = {pick.symbol: pick.switched_to or pick.symbol for pick in performance.picks}
    owner = {held_in: symbol for symbol, held_in in security.items()}
    notes: dict[str, list[str]] = {}
    cash = sum(value for symbol, value in values.items() if not held[symbol])
    earlier: list[EarlierAdvice] = []
    for check in sorted(checks, key=lambda item: item.created_at):
        if check.kind != "claude":
            continue
        # The run's money at the check, to size a trim's target weight against.
        total = sum(values.values())
        for advice in check.advice:
            entry = EarlierAdvice(
                market_day=check.market_day,
                symbol=advice.symbol,
                action=advice.action,
                reason=advice.reason,
            )
            earlier.append(entry)
            symbol = owner.get(advice.symbol.upper(), advice.symbol.upper())
            if advice.action == "keep" or not held.get(symbol) or values.get(symbol, 0.0) <= 0:
                continue
            sold = _sale(security[symbol], check.market_day, bars, finish)
            latest = _latest_close(bars.get(security[symbol]), finish)
            if sold is None or latest is None or latest[1] <= 0:
                continue
            day, price = sold
            entry.sold_on, entry.price = day, round(price, 4)
            # The money is valued at the latest close; what it sold for is that times the
            # sale price over the latest close.
            now = values[symbol]
            at_sale = now * price / latest[1]
            share = 1.0
            if advice.action == "trim" and advice.target_weight is not None and at_sale > 0:
                share = max(0.0, min(1.0, 1.0 - advice.target_weight * total / at_sale))
            cash += at_sale * share
            values[symbol] = now * (1.0 - share)
            if share >= 1.0:
                held[symbol] = False
            notes.setdefault(symbol, []).append(
                f"{'Sold' if share >= 1.0 else f'Trimmed {share:.0%} of it'} at the "
                f"{day:%b %-d} open, ${price:,.2f}, on a check's advice."
            )
    total = sum(value for symbol, value in values.items() if held[symbol]) + cash
    holdings: list[CheckHolding] = []
    for pick in performance.picks:
        planned = plan.get(pick.symbol)
        order = planned.order if planned is not None else None
        sold_by_check = pick.status == "held" and not held[pick.symbol]
        note = " ".join(([pick.note] if pick.note else []) + notes.get(pick.symbol, [])) or None
        holdings.append(
            CheckHolding(
                symbol=pick.switched_to or pick.symbol,
                name=planned.name if planned is not None and not pick.switched_to else None,
                status="check_sold" if sold_by_check else pick.status,
                start_weight=pick.weight,
                share=(
                    round(values[pick.symbol] / total, 4)
                    if held[pick.symbol] and total > 0
                    else 0.0
                ),
                gain=pick.gain,
                latest_price=pick.latest_price,
                stop_loss=order.stop_loss if order is not None else None,
                take_profit=order.take_profit if order is not None else None,
                thesis=planned.thesis if planned is not None else None,
                risk=planned.risk if planned is not None else None,
                note=note,
            )
        )
    return CheckState(
        as_of=performance.as_of,
        ends_on=last,
        days_left=max(0, (last - today).days),
        total_return=None if performance.total_return is None else round(total - 1.0, 4),
        cash=round(cash / total, 4) if total > 0 else 1.0,
        holdings=holdings,
        earlier=earlier,
    )
