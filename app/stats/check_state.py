"""What following a run of Claude's Picks and its Claude checks would have done, day by
day: the state a new check starts from, and the run's performance adjusted by checks.

The run is scored by :func:`app.stats.picks_performance.measure`, so its fills, missed
orders, switches, and stops or targets already hit are the performance view's own, and
each pick's money is followed day by day on its curve. Each Claude check is then applied
in the order made (automatic checks give no advice and change nothing):

- A sell or trim is done at the open of the session after the day the check read
  (:func:`app.stats.picks_orders.replay_sale`, as a market sell), of what was held of the
  security then, a pick and an earlier check's buy alike. Its money is cash from then.
- Each buy the check suggested is replayed as a list's buys are
  (:func:`app.stats.picks_orders.replay`: its limit, deadline, ``if_unfilled``, stop, and
  target, the buy day included), funded only by cash on hand when the check read and by
  its own sales once they fill, oldest first; a buy whose money has not arrived waits.
  Money it never spends, or that its stop or target frees, is cash again.
- What no buy takes is held as cash, earning nothing.

:class:`_Ledger` keeps all of it, so :func:`check_state` (the state on the last close) and
:func:`with_checks` (every day's gain) read the same rules and cannot disagree. Nothing
here fetches prices.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from datetime import date, timedelta
from uuid import UUID

import pandas as pd

from app.models.checks import (
    CheckBuy,
    CheckHolding,
    CheckOffer,
    CheckState,
    EarlierAdvice,
    PicksCheck,
)
from app.models.picks import (
    CheckMark,
    PickOrder,
    PickPerformance,
    PicksBenchmark,
    PicksPerformance,
    PicksResponse,
    PicksScope,
    PickSell,
)
from app.stats.schedule import is_trading_day
from app.stats.picks_orders import Replay, given_up_on, replay, replay_sale, sessions_after
from app.stats.picks_performance import ends_on, first_session, list_stats, measure, points_of

HELD_STATUSES: frozenset[str] = frozenset({"held"})
"""Statuses whose money is in the security; the rest of a pick's money is cash."""

FUNDING_TOLERANCE: float = 1e-6
"""Money too small to buy with, as a share of the run's."""

MARKET_BUY = PickOrder(order_type="market", time_in_force="day", if_unfilled="skip")
"""The order a check's buy is given when it names none: at market at the next open."""


def _at(curve: pd.Series, day: date, before: float = 1.0) -> float:
    """``curve``'s value on ``day``: its last on or before it, else ``before``."""
    if curve.empty:
        return before
    known = curve[curve.index <= pd.Timestamp(day)].dropna()
    return before if known.empty else float(known.iloc[-1])


def _on(curve: pd.Series, index: pd.Index, before: float = 1.0) -> pd.Series:
    """``curve`` on each day of ``index``, carried forward, and ``before`` until it begins,
    as :func:`app.stats.picks_performance.measure` lines up its picks' curves."""
    if curve.empty:
        return pd.Series(before, index=index)
    union = curve.reindex(index.union(curve.index)).sort_index().ffill()
    return union.reindex(index).fillna(before)


@dataclass
class _Position:
    """Money in one security: a pick's, or a check's buy."""

    symbol: str
    money: float
    """For a pick, its share of the run's money at the start (among the picks priced, as
    the performance view weights them); for a buy, the money it was given."""
    curve: pd.Series
    """That money on each session, as a multiple of what it was (cash it waited in or was
    sold into included)."""
    status: str
    pick: PickPerformance | None = None
    buy: CheckBuy | None = None
    replayed: Replay | None = None
    held_from: date | None = None
    """The first day it was held; ``date.min`` for what was held from the start."""
    held_until: date | None = None
    """The day its own stop-loss or profit target sold it."""
    begins: date | None = None
    """For a buy: the day its money left the cash for its order."""
    returned_on: date | None = None
    """For a buy: the day its money came back to the cash, unspent or sold by an exit."""
    sales: list[tuple[date, float]] = field(default_factory=list)
    """Checks' sales of it: each day and the share of what was left that it sold."""
    proceeds: float = 0.0
    """What those sales brought, as a share of the run's money."""
    bought_after: date | None = None
    notes: list[str] = field(default_factory=list)
    funded: list[tuple["_Chunk", float]] = field(default_factory=list)
    """For a buy: the money each chunk gave it, which tells whose sales or cash paid."""

    def keep(self, day: date) -> float:
        """The share of it the checks' sales had left by ``day``."""
        share = 1.0
        for sold, part in self.sales:
            if sold <= day:
                share *= 1.0 - part
        return share

    def in_play(self, day: date) -> bool:
        """Whether its money was in it on ``day``: always for a pick (its cash included);
        for a buy, from when its money left the cash until it came back."""
        if self.buy is None:
            return True
        return (
            self.begins is not None
            and self.begins <= day
            and (self.returned_on is None or day < self.returned_on)
        )

    def value(self, day: date) -> float:
        """What it was worth at ``day``'s close, as a share of the run's money."""
        if not self.in_play(day):
            return 0.0
        return self.money * _at(self.curve, day) * self.keep(day)

    def values(self, index: pd.Index) -> pd.Series:
        """:meth:`value` on each day of ``index``."""
        keep = pd.Series(1.0, index=index)
        for sold, part in self.sales:
            keep[index >= pd.Timestamp(sold)] *= 1.0 - part
        worth = self.money * _on(self.curve, index) * keep
        if self.buy is None:
            return worth
        if self.begins is None:
            return pd.Series(0.0, index=index)
        playing = index >= pd.Timestamp(self.begins)
        if self.returned_on is not None:
            playing &= index < pd.Timestamp(self.returned_on)
        return worth.where(playing, 0.0)

    def returned(self) -> float:
        """What came back to the cash on :attr:`returned_on`."""
        if self.returned_on is None:
            return 0.0
        return self.money * _at(self.curve, self.returned_on) * self.keep(self.returned_on)

    def owned(self, read: date, sale: date) -> bool:
        """Whether a check that read ``read`` saw it held, and it was still held at the
        open of ``sale``."""
        return (
            self.money > 0
            and self.held_from is not None
            and self.held_from <= read
            and (self.held_until is None or self.held_until >= sale)
            and self.keep(read) > FUNDING_TOLERANCE
        )

    def held_on(self, day: date) -> bool:
        """Whether some of it is still held at ``day``'s close."""
        return (
            self.status in HELD_STATUSES
            and self.in_play(day)
            and self.value(day) > FUNDING_TOLERANCE
        )


@dataclass
class _Chunk:
    """Money a check's buy may take: a pick's cash, a sale's, or a buy's come back."""

    arrived: date
    worth: Callable[[], float]
    check: UUID | None = None
    """The check whose sale it is, which may spend it before it arrives."""
    taken: float = 0.0
    sources: list[tuple[_Position, float]] = field(default_factory=list)
    """The positions its money came from, each with how much."""

    def left(self) -> float:
        return max(0.0, self.worth() - self.taken)


@dataclass
class _Ledger:
    """Every position of the run and the cash the checks moved, day by day."""

    positions: list[_Position]
    proceeds: list[tuple[date, float]] = field(default_factory=list)
    earlier: list[EarlierAdvice] = field(default_factory=list)
    marks: list[CheckMark] = field(default_factory=list)
    applied: int = 0
    """Claude checks applied."""

    def moved(self, day: date) -> float:
        """The cash the checks moved by ``day``'s close: sales in, buys out, and what
        came back."""
        total = sum(amount for sold, amount in self.proceeds if sold <= day)
        for position in self.positions:
            if position.buy is None or position.begins is None:
                continue
            if position.begins <= day:
                total -= position.money
            if position.returned_on is not None and position.returned_on <= day:
                total += position.returned()
        return total

    def worth(self, day: date) -> float:
        """The run's money at ``day``'s close, as a share of what it started with."""
        return sum(p.value(day) for p in self.positions) + self.moved(day)

    def change(self, day: date) -> float:
        """What the checks added to the run's return by ``day``'s close."""
        plan = sum(p.money * _at(p.curve, day) for p in self.positions if p.buy is None)
        return self.worth(day) - plan

    def changes(self, index: pd.Index) -> pd.Series:
        """:meth:`change` on each day of ``index``."""
        found = pd.Series(0.0, index=index)
        for position in self.positions:
            found += position.values(index)
            if position.buy is None:
                found -= position.money * _on(position.curve, index)
                continue
            if position.begins is not None:
                found[index >= pd.Timestamp(position.begins)] -= position.money
            if position.returned_on is not None:
                found[index >= pd.Timestamp(position.returned_on)] += position.returned()
        for sold, amount in self.proceeds:
            found[index >= pd.Timestamp(sold)] += amount
        return found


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


def _close_before(frame: pd.DataFrame | None, day: date) -> tuple[date, float] | None:
    """The last session before ``day`` and its close."""
    if frame is None or frame.empty:
        return None
    window = frame[frame.index < pd.Timestamp(day)].dropna(subset=["Close"])
    if window.empty:
        return None
    return pd.Timestamp(window.index[-1]).date(), float(window["Close"].iloc[-1])


def _sessions_between(today: date, last: date) -> int:
    """The NYSE sessions after ``today`` through ``last``: those whose prices a holding
    still rides before the period ends."""
    count = 0
    day = today + timedelta(days=1)
    while day <= last:
        if is_trading_day(day):
            count += 1
        day += timedelta(days=1)
    return count


def _latest_close(frame: pd.DataFrame | None, today: date) -> float | None:
    if frame is None or frame.empty:
        return None
    window = frame[frame.index <= pd.Timestamp(today)].dropna(subset=["Close"])
    return None if window.empty else float(window["Close"].iloc[-1])


def _fund(chunks: list[_Chunk], need: float) -> list[tuple[_Chunk, float]]:
    """Take up to ``need`` from ``chunks``, oldest first; return what each gave."""
    taken: list[tuple[_Chunk, float]] = []
    rest = need
    for chunk in sorted(chunks, key=lambda item: item.arrived):
        if rest <= FUNDING_TOLERANCE:
            break
        part = min(chunk.left(), rest)
        if part <= FUNDING_TOLERANCE:
            continue
        chunk.taken += part
        rest -= part
        taken.append((chunk, part))
    return taken


def _to_open(
    curve: pd.Series, frame: pd.DataFrame | None, finish: date, next_day: date | None
) -> pd.Series:
    """``curve``, of money still held at the period's end, with a point at ``next_day``'s
    open, as the performance view measures to the next open."""
    if next_day is None or frame is None or curve.empty:
        return curve
    before = _close_before(frame, finish + timedelta(days=1))
    on = frame[frame.index == pd.Timestamp(next_day)]
    if before is None or on.empty:
        return curve
    price = (
        float(on["Open"].iloc[0]) if pd.notna(on["Open"].iloc[0]) else float(on["Close"].iloc[0])
    )
    end = float(curve.iloc[-1]) * price / before[1]
    extended: pd.Series = pd.concat([curve, pd.Series([end], index=[pd.Timestamp(next_day)])])
    return extended


def _ledger(
    picks: PicksResponse,
    performance: PicksPerformance,
    curves: dict[str, pd.Series],
    bars: dict[str, pd.DataFrame],
    checks: list[PicksCheck],
    finish: date,
    next_day: date | None = None,
) -> _Ledger:
    """The run scored as ``performance`` (its picks' ``curves`` from
    :func:`~app.stats.picks_performance.measure`), with each Claude check in ``checks``
    applied in the order made, on ``bars`` up to ``finish`` (and ``next_day``'s open)."""
    priced = sum(p.weight for p in performance.picks if p.symbol in curves)
    session = first_session(picks)[0]
    plan = {pick.symbol: pick for pick in picks.report.picks}
    ledger = _Ledger(positions=[])
    chunks: list[_Chunk] = []
    for pick in performance.picks:
        curve = curves.get(pick.symbol)
        position = _Position(
            symbol=pick.switched_to or pick.symbol,
            money=pick.weight / priced if curve is not None and priced > 0 else 0.0,
            curve=curve if curve is not None else pd.Series(dtype=float),
            status=pick.status,
            pick=pick,
        )
        ledger.positions.append(position)
        if position.money <= 0:
            continue
        if pick.status in ("held", "sold"):
            position.held_from = pick.filled_on or date.min
            position.held_until = pick.sold_on
        # Its money in cash, once it is: after an exit sold it, or its order was given up.
        planned = plan.get(pick.symbol)
        arrived = None
        if pick.status == "sold":
            arrived = pick.sold_on
        elif pick.status == "not_filled" and planned is not None and planned.order is not None:
            arrived = given_up_on(planned.order, session)
        if arrived is not None:
            chunks.append(
                _Chunk(arrived, partial(position.value, arrived), sources=[(position, 1.0)])
            )

    for check in sorted(checks, key=lambda item: item.created_at):
        if check.kind != "claude":
            continue
        ledger.applied += 1
        read = check.market_day
        # The run's money at the check, to size trims and buys against.
        total = ledger.worth(read)
        for advice in check.advice:
            entry = EarlierAdvice(
                market_day=read, symbol=advice.symbol, action=advice.action, reason=advice.reason
            )
            ledger.earlier.append(entry)
            symbol = advice.symbol.upper()
            if advice.action == "keep":
                continue
            sold = _sale(symbol, read, bars, finish)
            if sold is None:
                # Not sold yet: the money stays put, so buys counting on it wait.
                continue
            day, price = sold
            before = _close_before(bars.get(symbol), day)
            owned = [p for p in ledger.positions if p.symbol == symbol and p.owned(read, day)]
            if before is None or before[1] <= 0 or not owned:
                continue
            at_sale = [p.value(before[0]) * price / before[1] for p in owned]
            whole = sum(at_sale)
            share = 1.0
            if advice.action == "trim" and advice.target_weight is not None:
                share = max(0.0, min(1.0, 1.0 - advice.target_weight * total / whole))
            if whole * share <= FUNDING_TOLERANCE:
                continue
            entry.sold_on, entry.price = day, round(price, 4)
            ledger.proceeds.append((day, whole * share))
            chunks.append(
                _Chunk(
                    day,
                    partial(float, whole * share),
                    check.id,
                    sources=list(zip(owned, at_sale, strict=True)),
                )
            )
            ledger.marks.append(
                CheckMark(
                    date=day,
                    symbol=symbol,
                    action="sell" if share >= 1.0 else "trim",
                    price=round(price, 4),
                )
            )
            note = (
                f"{'Sold' if share >= 1.0 else f'Trimmed {share:.0%} of it'} at the "
                f"{day:%b %-d} open, ${price:,.2f}, on a check's advice."
            )
            for position, worth in zip(owned, at_sale, strict=True):
                position.proceeds += worth * share
                position.sales.append((day, share))
                position.notes.append(note)
                if share >= 1.0:
                    position.status = "check_sold"
        for buy in check.buys:
            symbol = buy.symbol.upper()
            position = _Position(
                symbol=symbol,
                money=0.0,
                curve=pd.Series(dtype=float),
                status="waiting",
                buy=buy,
                bought_after=read,
            )
            ledger.positions.append(position)
            usable = [c for c in chunks if c.arrived <= read or c.check == check.id]
            taken = _fund(usable, buy.weight * total)
            money = sum(part for _, part in taken)
            if money <= FUNDING_TOLERANCE:
                position.notes.append("Waiting for the sales that fund it to fill.")
                continue
            begins = max([read + timedelta(days=1)] + [chunk.arrived for chunk, _ in taken])
            frame = bars.get(symbol)
            order = buy.order or MARKET_BUY
            played = None if frame is None else replay(order, frame, begins, finish)
            if played is None:
                # No session to buy in yet: the money waits in cash.
                for chunk, part in taken:
                    chunk.taken -= part
                position.notes.append("Its order has not had a session yet.")
                continue
            position.money, position.begins, position.replayed = money, begins, played
            position.funded = taken
            position.curve = played.value
            if played.status in HELD_STATUSES:
                position.curve = _to_open(played.value, frame, finish, next_day)
            position.status = played.status
            position.held_from, position.held_until = played.filled_on, played.sold_on
            if played.note:
                position.notes.append(played.note)
            if played.status == "sold":
                position.returned_on = played.sold_on
            elif played.status == "not_filled":
                position.returned_on = min(given_up_on(order, begins), finish)
            if position.returned_on is not None:
                chunks.append(
                    _Chunk(position.returned_on, position.returned, sources=[(position, 1.0)])
                )
            if played.filled_on is not None:
                ledger.marks.append(
                    CheckMark(
                        date=played.filled_on,
                        symbol=symbol,
                        action="add" if buy.kind == "add_to_pick" else "buy",
                        price=None if played.fill_price is None else round(played.fill_price, 4),
                    )
                )
    ledger.marks.sort(key=lambda mark: mark.date)
    return ledger


def run_ledger(
    picks: PicksResponse,
    closes: pd.DataFrame,
    benchmark: PicksBenchmark,
    today: date,
    bars: dict[str, pd.DataFrame],
    checks: list[PicksCheck],
) -> tuple[PicksPerformance, _Ledger]:
    """The run ``picks`` scored as :func:`check_state` scores it, with its ledger: every
    position (each pick's money as a share of the priced picks' together, as the
    performance view weights them) and the cash the checks moved, up to the last close
    through ``today`` or the period's last day, whichever is first."""
    curves: dict[str, pd.Series] = {}
    performance, _ = measure(picks, closes, benchmark, today, bars, curves=curves)
    finish = min(today, ends_on(picks))
    return performance, _ledger(picks, performance, curves, bars, checks, finish)


def check_state(
    picks: PicksResponse,
    closes: pd.DataFrame,
    benchmark: PicksBenchmark,
    today: date,
    bars: dict[str, pd.DataFrame],
    checks: list[PicksCheck],
) -> CheckState:
    """The run ``picks`` as it stands at the last close up to ``today``, on ``closes`` and
    ``bars`` (as for :func:`~app.stats.picks_performance.track`), with each Claude check
    in ``checks`` applied in the order made (see the module's rules).

    A sell sells all of what is still held of a security, a pick and a check's buy of it
    alike; a trim sells down to its ``target_weight`` of the run's money. Advice on what is
    no longer held does nothing, and a sale whose open has not come yet is listed with no
    ``sold_on`` and leaves the money where it is.
    """
    curves: dict[str, pd.Series] = {}
    performance, _ = measure(picks, closes, benchmark, today, bars, curves=curves)
    last = ends_on(picks)
    finish = min(today, last)
    ledger = _ledger(picks, performance, curves, bars, checks, finish)
    day = performance.as_of or finish
    plan = {pick.symbol: pick for pick in picks.report.picks}
    total = ledger.worth(day)
    held = sum(p.value(day) for p in ledger.positions if p.held_on(day))
    holdings: list[CheckHolding] = []
    for position in ledger.positions:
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
                filled_on=pick.filled_on if pick is not None else position.held_from,
                status=position.status,  # type: ignore[arg-type]
                start_weight=pick.weight if pick is not None else 0.0,
                share=(
                    round(position.value(day) / total, 4)
                    if position.held_on(day) and total > 0
                    else 0.0
                ),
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
                sell_at_end=planned.sell_at_end if planned is not None else None,
                exit=planned.exit if planned is not None else None,
                note=" ".join(notes) or None,
            )
        )
    return CheckState(
        as_of=performance.as_of,
        ends_on=last,
        days_left=max(0, (last - today).days),
        sessions_left=_sessions_between(today, last),
        sold_at=sessions_after(last + timedelta(days=1), 1),
        total_return=(
            None
            if performance.total_return is None
            else round(performance.total_return + ledger.change(day), 4)
        ),
        cash=round(max(0.0, total - held) / total, 4) if total > 0 else 1.0,
        holdings=holdings,
        earlier=ledger.earlier,
    )


def _row(position: _Position, end: date, bars: dict[str, pd.DataFrame]) -> PickPerformance:
    """A check's buy as a row of the adjusted performance: its money, status, and gain."""
    played = position.replayed
    gain = contribution = latest = None
    if position.money > 0:
        worth = position.value(end) + position.proceeds
        if position.returned_on is not None and position.returned_on <= end:
            worth += position.returned()
        gain = round(worth / position.money - 1.0, 6)
        contribution = round(position.money * gain, 6)
        if played is not None and played.fill_price is not None:
            latest = round(
                (
                    played.exit_price
                    if played.exit_price is not None
                    else played.fill_price * _at(position.curve, end)
                ),
                4,
            )
        else:
            latest = _latest_close(bars.get(position.symbol), end)
    return PickPerformance(
        symbol=position.symbol,
        weight=round(min(1.0, position.money), 6),
        start_price=(
            None if played is None or played.fill_price is None else round(played.fill_price, 4)
        ),
        latest_price=latest,
        gain=gain,
        contribution=contribution,
        status=position.status,  # type: ignore[arg-type]
        filled_on=None if played is None else played.filled_on,
        sold_on=None if played is None else played.sold_on,
        sold_by=None if played is None else played.sold_by,  # type: ignore[arg-type]
        note=" ".join(position.notes) or None,
        source="check_buy",
        bought_after=position.bought_after,
    )


def with_checks(
    picks: PicksResponse,
    closes: pd.DataFrame,
    benchmark: PicksBenchmark,
    today: date,
    bars: dict[str, pd.DataFrame],
    checks: list[PicksCheck],
    cash: pd.Series | None = None,
    scope: PicksScope = "portfolio",
    through_next_open: bool = False,
) -> tuple[PicksPerformance, pd.DataFrame]:
    """:func:`~app.stats.picks_performance.measure`'s answer for ``picks``, adjusted by
    every Claude check in ``checks`` by the rules :func:`check_state` follows: each day's
    gain, the total, the risk measures, each pick's gain where a check sold or trimmed it,
    and a row for each buy a check suggested, with the checks' sales and fills marked."""
    curves: dict[str, pd.Series] = {}
    performance, joined = measure(
        picks, closes, benchmark, today, bars, cash, scope, through_next_open, curves
    )
    finish = min(today, ends_on(picks))
    ledger = _ledger(picks, performance, curves, bars, checks, finish, performance.next_open)
    if ledger.applied == 0 or joined.empty:
        return performance.model_copy(update={"include_checks": True}), joined
    adjusted = joined.copy()
    change = ledger.changes(joined.index)
    adjusted["picks"] = joined["picks"] + change
    end = pd.Timestamp(joined.index[-1]).date()
    rows: list[PickPerformance] = []
    for position in ledger.positions:
        pick = position.pick
        if pick is None:
            rows.append(_row(position, end, bars))
            continue
        if not position.sales or position.money <= 0:
            rows.append(pick)
            continue
        gain = round((position.value(end) + position.proceeds) / position.money - 1.0, 6)
        sold = position.status == "check_sold"
        rows.append(
            pick.model_copy(
                update={
                    "gain": gain,
                    "contribution": round(position.money * gain, 6),
                    "status": position.status,
                    "sold_on": position.sales[-1][0] if sold else pick.sold_on,
                    "sold_by": None if sold else pick.sold_by,
                    "note": " ".join(([pick.note] if pick.note else []) + position.notes),
                }
            )
        )
    total = (
        None
        if performance.total_return is None
        else round(performance.total_return + float(change.iloc[-1]), 6)
    )
    bench = performance.benchmark_return
    applied = f"{ledger.applied} Claude check{'' if ledger.applied == 1 else 's'}"
    notice = (
        f"Adjusted by {applied}: each sale at the open after its check, each suggested buy as "
        "its order would have gone, and money a check held kept as cash."
    )
    return (
        performance.model_copy(
            update={
                "total_return": total,
                "excess_return": (
                    None if total is None or bench is None else round(total - bench, 6)
                ),
                "picks": rows,
                "series": points_of(adjusted),
                # The risk is the adjusted run's; the picks that beat it are the plan's own.
                "stats": list_stats(
                    [row for row in rows if row.source == "pick"], adjusted, bench, cash
                ),
                "notice": " ".join(filter(None, [notice, performance.notice])),
                "include_checks": True,
                "check_marks": ledger.marks,
            }
        ),
        adjusted,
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
