"""What a saved portfolio holds when it keeps in step with a list of Claude's Picks that
rebuilt it: the list's state on the last close, as :func:`app.stats.check_state.check_state`
reads it (its fills, exits, and Claude checks' sales and buys), written as shares in each
account the plan named.

The rules, for each account the list rebuilt:

- A pick is bought in the accounts its ``allocations`` name, in their proportions (all of
  it in the one portfolio of a list that rebuilt one). Its shares are its money in that
  account at the last close divided by that close, so they follow its fill price and any
  split, as the orders the app gives buy whole shares and a fraction.
- A pick already held that the rebuild buys none of (``no_order``, or planned at no more
  than what was held) keeps the shares the account held, cut in proportion when the plan
  trims it, so no rounding of the price changes them. Held but with its buy not filled,
  it keeps the shares the account held.
- A Claude check's buy goes to the accounts whose money paid for it: the sales and the
  cash it was funded from, each as those were split.
- A holding the list did not pick stays until its sell would have filled
  (:func:`app.stats.picks_orders.replay_sale`); then what its target keeps stays, nothing
  for a sale. One with no sell stays as it was.
- Once the period's end sales have happened (:func:`final_on`), what the plan sells at
  the end leaves; what it keeps past the end stays, as it stood on the last day.
- A saved portfolio holds no cash: a money-market fund it held is kept, cut only to the
  cash the plan says the account has left once that is less.

Nothing here fetches prices.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from app.models.checks import PicksCheck
from app.models.picks import Pick, PicksBenchmark, PicksResponse, PickSell
from app.models.portfolio import MAX_SYMBOLS, HoldingShares
from app.stats.check_state import _Ledger, _Position, run_ledger
from app.stats.picks_orders import replay_sale, sessions_after
from app.stats.picks_performance import ends_on, first_session

FOLLOW_BENCHMARK: PicksBenchmark = "SPY"
"""The benchmark the run is scored against, which what it holds does not depend on."""

NO_BUY_TOLERANCE: float = 0.001
"""How far above what was held a pick's planned dollars may be with the rebuild buying
none of it: rounding of the weight, not a buy."""

SMALLEST_SHARES: float = 1e-6
"""Fewer shares than this are left out."""


def followable(picks: PicksResponse) -> bool:
    """Whether the list's rebuild can be followed: it rebuilt one known portfolio, or
    several planned for each account with every pick placed in its accounts."""
    context = picks.context
    if not context.rebuild or not context.portfolio_value or not context.portfolios:
        return False
    if len(context.portfolios) == 1:
        return True
    if not context.per_account or not context.accounts:
        return False
    return all(pick.allocations for pick in picks.report.picks if pick.weight > 0)


def final_on(picks: PicksResponse) -> date:
    """The session whose open the plan's end-of-period sales are made at; from its close
    on, a followed portfolio is final."""
    return sessions_after(ends_on(picks) + timedelta(days=1), 1)


@dataclass
class _Account:
    """What one account held when the list was made."""

    value: float
    shares: dict[str, float] = field(default_factory=dict)
    values: dict[str, float] = field(default_factory=dict)
    prices: dict[str, float] = field(default_factory=dict)
    money_market: list[tuple[str, float, float]] = field(default_factory=list)
    """Each money-market fund: its symbol, shares, and value."""
    order: list[str] = field(default_factory=list)


def _accounts(picks: PicksResponse) -> dict[int, _Account]:
    """Each rebuilt account as it stood when the list was made, by portfolio number."""
    context = picks.context
    found: dict[int, _Account] = {}
    if len(context.portfolios) == 1:
        account = _Account(value=context.portfolio_value or 0.0)
        for holding in context.holdings:
            _add(account, holding.symbol, holding.shares, holding.value, holding.money_market)
        found[context.portfolios[0]] = account
        return found
    for snapshot in context.accounts:
        account = _Account(value=snapshot.value or 0.0)
        for item in snapshot.holdings:
            _add(account, item.symbol, item.shares, item.value, item.money_market)
        found[snapshot.portfolio] = account
    return found


def _add(
    account: _Account, symbol: str, shares: float, value: float | None, money_market: bool
) -> None:
    symbol = symbol.upper()
    if money_market:
        account.money_market.append((symbol, shares, value if value is not None else shares))
        return
    account.order.append(symbol)
    account.shares[symbol] = account.shares.get(symbol, 0.0) + shares
    if value is not None and shares > 0:
        account.values[symbol] = account.values.get(symbol, 0.0) + value
        account.prices[symbol] = account.values[symbol] / account.shares[symbol]


def _split(pick: Pick | None, accounts: dict[int, _Account]) -> dict[int, float]:
    """A pick's accounts and each one's part of it."""
    if len(accounts) == 1:
        return {next(iter(accounts)): 1.0}
    if pick is None:
        return {}
    total = sum(item.weight for item in pick.allocations if item.portfolio in accounts)
    if total <= 0:
        return {}
    return {
        item.portfolio: item.weight / total
        for item in pick.allocations
        if item.portfolio in accounts and item.weight > 0
    }


class _Splits:
    """Each position's accounts: a pick's from its allocations, a check's buy from whose
    money paid for it."""

    def __init__(self, plan: dict[str, Pick], accounts: dict[int, _Account]) -> None:
        self.plan = plan
        self.accounts = accounts
        self.found: dict[int, dict[int, float]] = {}

    def of(self, position: _Position) -> dict[int, float]:
        key = id(position)
        if key not in self.found:
            self.found[key] = {}  # A guard against a cycle, which the ledger never makes.
            self.found[key] = self._work(position)
        return self.found[key]

    def _work(self, position: _Position) -> dict[int, float]:
        if position.pick is not None:
            return _split(self.plan.get(position.pick.symbol), self.accounts)
        parts: dict[int, float] = {}
        for chunk, part in position.funded:
            weights = sum(weight for _, weight in chunk.sources)
            if weights <= 0:
                continue
            for source, weight in chunk.sources:
                for account, share in self.of(source).items():
                    parts[account] = parts.get(account, 0.0) + part * weight / weights * share
        total = sum(parts.values())
        if total <= 0:
            return _split(None, self.accounts)
        return {account: share / total for account, share in parts.items()}


def _close(closes: pd.DataFrame, symbol: str, day: date) -> float | None:
    """``symbol``'s last close on or before ``day``."""
    if symbol not in closes.columns:
        return None
    series = closes[symbol]
    known = series[series.index <= pd.Timestamp(day)].dropna()
    if known.empty or float(known.iloc[-1]) <= 0:
        return None
    return float(known.iloc[-1])


def _worth(position: _Position, day: date) -> float:
    """What the position adds to its accounts' money at ``day``'s close, cash it holds or
    brought back included, less what a buy took from the cash."""
    worth = position.value(day) + position.proceeds
    if position.buy is not None:
        if position.begins is not None and position.begins <= day:
            worth -= position.money
        if position.returned_on is not None and position.returned_on <= day:
            worth += position.returned()
    return worth


def _sells(picks: PicksResponse, portfolio: int, single: bool) -> dict[str, PickSell]:
    """The rebuild's sells in ``portfolio``, by symbol."""
    return {
        sell.symbol.upper(): sell
        for sell in picks.report.sells
        if single or sell.portfolio == portfolio
    }


def _sold(
    sell: PickSell,
    account: _Account,
    closes: pd.DataFrame,
    bars: dict[str, pd.DataFrame],
    session: tuple[date, bool],
    day: date,
) -> bool:
    """Whether ``sell`` had filled by ``day``'s close, its limit moved as the prices
    since the list were adjusted."""
    symbol = sell.symbol.upper()
    frame = bars.get(symbol)
    if frame is None or frame.empty:
        return False
    scale = 1.0
    then = account.prices.get(symbol)
    before = (
        closes[symbol][closes.index < pd.Timestamp(session[0])].dropna()
        if symbol in closes.columns
        else pd.Series(dtype=float)
    )
    if then and not before.empty:
        scale = float(before.iloc[-1]) / then
    return replay_sale(sell, frame, session[0], day, scale, session[1]) is not None


def followed_holdings(
    picks: PicksResponse,
    closes: pd.DataFrame,
    bars: dict[str, pd.DataFrame],
    today: date,
    checks: list[PicksCheck],
) -> dict[int, list[HoldingShares]] | None:
    """Each rebuilt portfolio's holdings had the list's plan and its Claude checks been
    followed, on the closes through ``today`` (the latest session whose prices are ready),
    by the module's rules; ``None`` when the list cannot be followed, or before its first
    session has closed."""
    if not followable(picks):
        return None
    performance, ledger = run_ledger(picks, closes, FOLLOW_BENCHMARK, today, bars, checks)
    day = performance.as_of
    session = first_session(picks)
    if day is None or day < session[0]:
        return None
    priced = next(
        (p.pick.weight / p.money for p in ledger.positions if p.pick is not None and p.money > 0),
        None,
    )
    total = picks.context.portfolio_value or 0.0
    if priced is None or total <= 0:
        return None
    unit = priced * total
    accounts = _accounts(picks)
    plan = {pick.symbol: pick for pick in picks.report.picks}
    ended = today >= final_on(picks)
    return _write(picks, ledger, accounts, plan, closes, bars, session, day, unit, total, ended)


def _write(
    picks: PicksResponse,
    ledger: _Ledger,
    accounts: dict[int, _Account],
    plan: dict[str, Pick],
    closes: pd.DataFrame,
    bars: dict[str, pd.DataFrame],
    session: tuple[date, bool],
    day: date,
    unit: float,
    total: float,
    ended: bool,
) -> dict[int, list[HoldingShares]]:
    """The holdings :func:`followed_holdings` gives, from the run's ``ledger`` on ``day``."""
    splits = _Splits(plan, accounts)
    shares: dict[int, dict[str, float]] = {number: {} for number in accounts}
    picked: dict[int, set[str]] = {number: set() for number in accounts}
    # Each account's money, in the ledger's units: what it had beyond the picks planned in
    # it (a pick's money is already in those units), then each position's part.
    money = {number: account.value / unit for number, account in accounts.items()}
    for position in ledger.positions:
        if position.pick is not None:
            for number, part in splits.of(position).items():
                money[number] -= position.money * part
    held = {number: 0.0 for number in accounts}
    for position in ledger.positions:
        split = splits.of(position)
        planned = plan.get(position.pick.symbol) if position.pick is not None else None
        sells_at_end = planned.sell_at_end if planned is not None else True
        for number, part in split.items():
            money[number] += _worth(position, day) * part
        if position.pick is not None:
            for number in split:
                picked[number].add(position.symbol.upper())
                picked[number].add(position.pick.symbol.upper())
        if ended and sells_at_end:
            continue
        keeps = position.held_on(day)
        price = _close(closes, position.symbol, day)
        for number, part in split.items():
            account = accounts[number]
            symbol = position.symbol.upper()
            had = account.shares.get(symbol, 0.0)
            value = account.values.get(symbol)
            count = 0.0
            if position.pick is not None and planned is not None and had > 0 and value:
                dollars = planned.weight * part * total
                cut = min(1.0, dollars / value)
                if planned.no_order or dollars <= value * (1.0 + NO_BUY_TOLERANCE):
                    count = had * cut * position.keep(day) if keeps else 0.0
                elif not keeps and position.status in ("waiting", "not_filled"):
                    count = had
                elif keeps and price is not None:
                    count = position.value(day) * part * unit / price
            elif keeps and price is not None:
                count = position.value(day) * part * unit / price
            if keeps:
                held[number] += position.value(day) * part
            if count > SMALLEST_SHARES:
                shares[number][symbol] = shares[number].get(symbol, 0.0) + count
    single = len(accounts) == 1
    written: dict[int, list[HoldingShares]] = {}
    for number, account in accounts.items():
        sells = _sells(picks, number, single)
        found = dict(shares[number])
        for symbol in account.order:
            if symbol in picked[number] or symbol in found:
                continue
            had = account.shares[symbol]
            sell = sells.get(symbol)
            if sell is not None and _sold(sell, account, closes, bars, session, day):
                value = account.values.get(symbol)
                had = had * min(1.0, sell.target_weight * total / value) if value else 0.0
            if had > SMALLEST_SHARES:
                found[symbol] = had
        cash = max(0.0, money[number] - held[number]) * unit
        funds = sum(value for _, _, value in account.money_market)
        kept = 1.0 if funds <= 0 else min(1.0, cash / funds)
        for symbol, count, _ in account.money_market:
            if count * kept > SMALLEST_SHARES:
                found[symbol] = found.get(symbol, 0.0) + count * kept
        written[number] = [
            HoldingShares(symbol=symbol, shares=round(count, 6))
            for symbol, count in list(found.items())[:MAX_SYMBOLS]
            if round(count, 6) > 0
        ]
    return written


def symbols_to_price(checks: Iterable[PicksCheck]) -> list[str]:
    """What following the list prices beyond its picks and sells: its checks' buys."""
    return list(dict.fromkeys(buy.symbol.upper() for check in checks for buy in check.buys))
