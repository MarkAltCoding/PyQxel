"""The state a check on a run of Claude's Picks starts from: what the person would hold
now had they followed the run's plan and every earlier Claude check exactly.

The run is scored by :func:`app.stats.picks_performance.track`, so its fills, missed
orders, switches, and stops or targets already hit are the performance view's own. Each
earlier Claude check's sell or trim is then done at the open of the session after the
day it read (:func:`app.stats.picks_orders.replay_sale`, as a market sell). The buys it
suggested with the money are replayed as a list's buys are (:func:`replay`, its limit,
deadline, ``if_unfilled``, stop and target, the buy day included), funded only by cash
and sales that have filled, as :func:`app.stats.picks_performance._late_money` funds a
rebuild's buys; what no buy takes is held as cash. It makes no network calls, so the
performance adjusted by checks can reuse it.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from app.models.checks import (
    CheckHolding,
    CheckOffer,
    CheckState,
    EarlierAdvice,
    PicksCheck,
)
from app.models.picks import PickPerformance, PicksBenchmark, PicksResponse, PickSell
from app.stats.picks_orders import replay, replay_sale
from app.stats.picks_performance import ends_on, track

HELD_STATUSES: frozenset[str] = frozenset({"held"})
"""Statuses whose money is in the security; the rest of a pick's money is cash."""

FUNDING_TOLERANCE: float = 1e-6
"""Money too small to buy with, as a share of the run's."""


@dataclass
class _Position:
    """Money in one security: a pick's, or a check's buy."""

    symbol: str
    value: float
    """What it is worth now (at the last close priced), as a share of the run's money at
    the start; what a sale frees is this times the sale price over that close."""
    held: bool
    pick: PickPerformance | None = None
    bought_after: date | None = None
    filled_on: date | None = None
    status: str = "held"
    notes: list[str] = field(default_factory=list)


def _value(pick: PickPerformance) -> float:
    """The pick's money now, as a share of the run's money at the start."""
    return pick.weight * (1.0 + (pick.gain or 0.0))


def _latest_close(frame: pd.DataFrame | None, today: date) -> float | None:
    if frame is None or frame.empty:
        return None
    window = frame[frame.index <= pd.Timestamp(today)].dropna(subset=["Close"])
    return None if window.empty else float(window["Close"].iloc[-1])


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


def _fund(money: list[list[object]], need: float) -> tuple[float, date | None]:
    """Take up to ``need`` from ``money`` (each ``[day it arrived, amount]``, oldest
    first; ``None`` for a sale not filled yet, which funds nothing); return what was
    taken and the day the last of it arrived."""
    taken, latest = 0.0, None
    for chunk in money:
        if need - taken <= FUNDING_TOLERANCE:
            break
        arrived, amount = chunk
        if arrived is None or not isinstance(amount, float) or amount <= 0:
            continue
        part = min(amount, need - taken)
        chunk[1] = amount - part
        taken += part
        if isinstance(arrived, date) and (latest is None or arrived > latest):
            latest = arrived
    return taken, latest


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

    A sell sells all of what is still held of a security, a pick and a check's buy of it
    alike; a trim sells down to its ``target_weight`` of the run's money. Advice on what is
    no longer held does nothing, and a sale whose open has not come yet is listed with no
    ``sold_on`` and leaves the money where it is. A check's buys then take the cash, oldest
    first, and each sale's money once it fills; a buy whose money has not arrived waits.
    """
    performance = track(picks, closes, benchmark, today, bars)
    last = ends_on(picks)
    finish = min(today, last)
    plan = {pick.symbol: pick for pick in picks.report.picks}
    positions = [
        _Position(
            symbol=pick.switched_to or pick.symbol,
            value=_value(pick),
            held=pick.status in HELD_STATUSES,
            pick=pick,
            status=pick.status,
        )
        for pick in performance.picks
    ]
    # The cash, as money that arrived before any check: a pick never bought, or sold.
    cash: list[list[object]] = [
        [date.min, sum(p.value for p in positions if not p.held)],
    ]
    earlier: list[EarlierAdvice] = []

    def cash_now() -> float:
        return sum(amount for _, amount in cash if isinstance(amount, float) and amount > 0)

    for check in sorted(checks, key=lambda item: item.created_at):
        if check.kind != "claude":
            continue
        # The run's money at the check, to size trims and buys against.
        total = sum(p.value for p in positions if p.held) + cash_now()
        for advice in check.advice:
            entry = EarlierAdvice(
                market_day=check.market_day,
                symbol=advice.symbol,
                action=advice.action,
                reason=advice.reason,
            )
            earlier.append(entry)
            symbol = advice.symbol.upper()
            owned = [p for p in positions if p.held and p.symbol == symbol and p.value > 0]
            if advice.action == "keep" or not owned:
                continue
            sold = _sale(symbol, check.market_day, bars, finish)
            latest = _latest_close(bars.get(symbol), finish)
            if latest is None or latest <= 0:
                continue
            now = sum(p.value for p in owned)
            if sold is None:
                # Not sold yet: the money stays put, so buys counting on it wait.
                continue
            day, price = sold
            entry.sold_on, entry.price = day, round(price, 4)
            at_sale = now * price / latest
            share = 1.0
            if advice.action == "trim" and advice.target_weight is not None and at_sale > 0:
                share = max(0.0, min(1.0, 1.0 - advice.target_weight * total / at_sale))
            cash.append([day, at_sale * share])
            note = (
                f"{'Sold' if share >= 1.0 else f'Trimmed {share:.0%} of it'} at the "
                f"{day:%b %-d} open, ${price:,.2f}, on a check's advice."
            )
            for position in owned:
                position.value *= 1.0 - share
                position.notes.append(note)
                if share >= 1.0:
                    position.held = False
                    position.status = "check_sold"
        for buy in check.buys:
            symbol = buy.symbol.upper()
            frame = bars.get(symbol)
            want = buy.weight * total
            money, arrived = _fund(cash, want)
            position = _Position(
                symbol=symbol,
                value=0.0,
                held=False,
                bought_after=check.market_day,
                status="waiting",
            )
            positions.append(position)
            if money <= FUNDING_TOLERANCE:
                position.notes.append("Waiting for the sales that fund it to fill.")
                continue
            begins = check.market_day + timedelta(days=1)
            if arrived is not None and arrived > begins:
                begins = arrived
            played = (
                None
                if buy.order is None or frame is None
                else replay(buy.order, frame, begins, finish)
            )
            if played is None:
                # No session to buy in yet: the money waits in cash.
                cash.append([arrived or date.min, money])
                position.notes.append("Its order has not had a session yet.")
                continue
            position.filled_on = played.filled_on
            position.status = played.status
            if played.note:
                position.notes.append(played.note)
            worth = money * float(played.value.iloc[-1])
            if played.status in HELD_STATUSES:
                position.value, position.held = worth, True
            else:
                # Never filled, or its stop or target sold it: the money is cash again.
                cash.append([played.sold_on or finish, worth])
    left = cash_now()
    total = sum(p.value for p in positions if p.held) + left
    holdings: list[CheckHolding] = []
    for position in positions:
        pick = position.pick
        planned = plan.get(pick.symbol) if pick is not None else None
        order = planned.order if planned is not None else None
        notes = ([pick.note] if pick is not None and pick.note else []) + position.notes
        holdings.append(
            CheckHolding(
                symbol=position.symbol,
                name=(
                    planned.name
                    if planned is not None and pick is not None and not pick.switched_to
                    else None
                ),
                source="pick" if pick is not None else "check_buy",
                bought_after=position.bought_after,
                filled_on=position.filled_on if pick is None else pick.filled_on,
                status=position.status,  # type: ignore[arg-type]
                start_weight=pick.weight if pick is not None else 0.0,
                share=round(position.value / total, 4) if position.held and total > 0 else 0.0,
                gain=pick.gain if pick is not None else None,
                latest_price=(
                    pick.latest_price
                    if pick is not None
                    else _latest_close(bars.get(position.symbol), finish)
                ),
                stop_loss=order.stop_loss if order is not None else None,
                take_profit=order.take_profit if order is not None else None,
                thesis=planned.thesis if planned is not None else None,
                risk=planned.risk if planned is not None else None,
                note=" ".join(notes) or None,
            )
        )
    return CheckState(
        as_of=performance.as_of,
        ends_on=last,
        days_left=max(0, (last - today).days),
        total_return=None if performance.total_return is None else round(total - 1.0, 4),
        cash=round(left / total, 4) if total > 0 else 1.0,
        holdings=holdings,
        earlier=earlier,
    )


MOST_CANDIDATES: int = 15
"""Most of the run's candidates offered to a check, in the order the run ranked them."""


def offered_symbols(picks: PicksResponse, most: int = MOST_CANDIDATES) -> list[str]:
    """What a check may buy besides the picks: each pick's named alternative, then the
    run's first ``most`` candidates that were not picked, to be priced fresh."""
    picked = {pick.symbol.upper() for pick in picks.report.picks}
    named = [
        pick.order.instead.symbol.upper()
        for pick in picks.report.picks
        if pick.order is not None
        and pick.order.instead is not None
        and pick.order.instead.kind == "candidate"
    ]
    rest = [c.symbol.upper() for c in picks.context.candidates if c.symbol.upper() not in picked]
    return list(dict.fromkeys(named + rest[:most]))


def check_offers(
    picks: PicksResponse, state: CheckState, closes: pd.DataFrame, today: date
) -> list[CheckOffer]:
    """Where a check may put freed money besides cash, each at its latest close in
    ``closes``: the picks still held (to add to), then the alternatives and candidates not
    held (:func:`offered_symbols`). One with no price is left out."""

    def price(symbol: str) -> float | None:
        if symbol not in closes.columns:
            return None
        column = closes[symbol][closes.index <= pd.Timestamp(today)].dropna()
        return None if column.empty else round(float(column.iloc[-1]), 4)

    held = {h.symbol for h in state.holdings if h.status == "held"}
    names = {c.symbol.upper(): c.name for c in picks.context.candidates}
    names.update({p.symbol.upper(): p.name for p in picks.report.picks})
    alternative_of = {
        pick.order.instead.symbol.upper(): pick.symbol
        for pick in picks.report.picks
        if pick.order is not None and pick.order.instead is not None
    }
    offers = [
        CheckOffer(symbol=symbol, name=names.get(symbol), kind="add_to_pick", price=price(symbol))
        for symbol in sorted(held)
    ]
    offers += [
        CheckOffer(
            symbol=symbol,
            name=names.get(symbol),
            kind="candidate",
            price=price(symbol),
            alternative_to=alternative_of.get(symbol),
        )
        for symbol in offered_symbols(picks)
        if symbol not in held
    ]
    return [offer for offer in offers if offer.price is not None]
