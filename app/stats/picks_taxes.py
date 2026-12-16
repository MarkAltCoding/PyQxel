"""Estimated taxes on the trades a record of Claude's Picks made.

Each list's trades are written down once (:func:`list_trades`): what it bought at its
fills, what a rebuild sold of what was held when it was made, what its stop-losses and
targets sold, and, when everything is sold at the period's end, that. The record then
walks its lists oldest first (:func:`estimated_taxes`), keeping each portfolio's lots of
each security first in, first out, and taxes each calendar year's net gains in taxed
lists at the rates the picks' prompt assumes: 24% short term, 15% long term, a net loss
carried into the next year. A position held before the first list counted has no known
cost, so its sales are left out and counted. An estimate only: no wash sales, no state
tax, and no loss deducted from other income.
"""

from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from app.models.picks import PicksPerformance, PicksResponse
from app.stats.picks_performance import kept_weights, sold_weights

SHORT_TERM_RATE: float = 0.24
"""The tax on a gain held a year or less, as the picks' prompt assumes."""

LONG_TERM_RATE: float = 0.15
"""The tax on a gain held more than a year, as the picks' prompt assumes."""

LONG_TERM_DAYS: int = 365
"""A lot sold more than this many days after it was bought is held long term."""

NOTIONAL_MONEY: float = 10_000.0
"""The money a list with no amount is counted with, as its chart starts at; only the
taxes' share of it is used."""


class Trade(BaseModel):
    """One trade a list made: ``buy`` and ``sell`` of ``dollars``, or ``sell_all`` of
    every lot held of the security."""

    symbol: str
    day: date
    side: Literal["buy", "sell", "sell_all"]
    price: float = Field(gt=0)
    dollars: float = Field(default=0.0, ge=0)


class PickRange(BaseModel):
    """What Claude expected of a pick over the period, from its buy price, for the
    scorecard's calibration."""

    symbol: str
    expected: float | None = None
    upside: float | None = None
    downside: float | None = None


class ListTrades(BaseModel):
    """What a list traded, kept with its outcome once its period is over, and what it
    expected of its picks and held before, for the handoff's scorecard."""

    start: date
    taxed: bool = Field(description="Whether a gain on its sales may owe tax.")
    portfolios: list[int] = Field(
        default_factory=list, description="The portfolios it traded, its lots' home."
    )
    money: float = Field(gt=0, description="The dollars its weights divide.")
    trades: list[Trade] = Field(default_factory=list)
    ranges: list[PickRange] = Field(default_factory=list)
    held: list[str] = Field(
        default_factory=list, description="The securities held before it, money-market aside."
    )


def list_taxed(picks: PicksResponse) -> bool:
    """Whether a gain on the list's sales may owe tax: not in an untaxed account, and some
    account or holding traded whose sales are taxed or whose account type was never
    said."""
    context = picks.context
    if context.untaxed_account:
        return False
    if context.accounts:
        return any(account.sales_taxed is not False for account in context.accounts)
    traded = {pick.symbol.upper() for pick in picks.report.picks} | {
        sell.symbol.upper() for sell in picks.report.sells
    }
    held = [h for h in context.holdings if not h.money_market]
    touched = [h for h in held if h.symbol.upper() in traded]
    return any(h.sales_taxed is not False for h in (touched or held)) if held else True


def list_trades(picks: PicksResponse, performance: PicksPerformance) -> ListTrades | None:
    """The trades the list made, measured as ``performance`` (a list's own measure, not
    its twin's): a rebuild's sales at its first session at the price each holding was
    valued at, each pick's buy at its fill for the money not already held, each exit's
    sale, and, when everything is sold at the end, the rest at the last price. ``None``
    before the list has a first session."""
    if performance.start is None:
        return None
    context = picks.context
    money = (
        context.portfolio_value
        if context.rebuild and context.portfolio_value
        else picks.context.profile.amount or NOTIONAL_MONEY
    )
    prices = {h.symbol.upper(): h.price for h in context.holdings if h.price}
    trades: list[Trade] = []
    for sell, share in sold_weights(picks):
        price = prices.get(sell.symbol.upper())
        if price:
            trades.append(
                Trade(
                    symbol=sell.symbol.upper(),
                    day=performance.start,
                    side="sell",
                    price=price,
                    dollars=share * money,
                )
            )
    kept = {symbol.upper(): share for symbol, share in kept_weights(picks).items()}
    later: list[Trade] = []
    for row in performance.picks:
        if row.source != "pick" or row.status in ("waiting", "not_filled", "unpriced"):
            continue
        symbol = (row.switched_to or row.symbol).upper()
        bought = row.weight - kept.get(row.symbol.upper(), 0.0)
        if row.start_price and bought > 1e-9:
            trades.append(
                Trade(
                    symbol=symbol,
                    day=row.filled_on or performance.start,
                    side="buy",
                    price=row.start_price,
                    dollars=bought * money,
                )
            )
        if row.status == "sold" and row.sold_on is not None and row.latest_price:
            later.append(
                Trade(symbol=symbol, day=row.sold_on, side="sell_all", price=row.latest_price)
            )
        elif (
            row.status == "held"
            and picks.context.profile.sell_at_end
            and performance.ended
            and row.latest_price
        ):
            later.append(
                Trade(
                    symbol=symbol,
                    day=performance.as_of or performance.ends_on,
                    side="sell_all",
                    price=row.latest_price,
                )
            )
    trades.extend(sorted(later, key=lambda trade: trade.day))
    return ListTrades(
        start=performance.start,
        taxed=list_taxed(picks),
        portfolios=list(context.portfolios),
        money=money,
        trades=trades,
        ranges=[
            PickRange(
                symbol=pick.symbol.upper(),
                expected=pick.order.return_at_limit,
                upside=pick.order.upside_at_limit,
                downside=pick.order.downside_at_limit,
            )
            for pick in picks.report.picks
            if pick.order is not None
            and (pick.order.upside_at_limit is not None or pick.order.return_at_limit is not None)
        ],
        held=sorted({h.symbol.upper() for h in context.holdings if not h.money_market}),
    )


@dataclass
class _Lot:
    shares: float
    price: float
    day: date


@dataclass
class TaxEstimate:
    """The record's estimated taxes: each year's as a share of the money of the last
    taxed list that year, how many taxed lists there were, and how many sales were left
    out for want of a cost."""

    drags: list[float] = field(default_factory=list)
    taxed_lists: int = 0
    unknown_sales: int = 0

    def after_tax(self, total_return: float | None) -> float | None:
        """``total_return`` after the taxes, each paid from what the record had then."""
        if total_return is None:
            return None
        grown = 1.0 + total_return
        for drag in self.drags:
            grown *= 1.0 - drag
        return round(grown - 1.0, 6)


def year_tax(short: float, long: float) -> tuple[float, float]:
    """The tax on a year's net short- and long-term gains, each netted against the other's
    loss, and the net loss left to carry into the next year (zero or less)."""
    if short < 0 <= long or long < 0 <= short:
        net = short + long
        rate = LONG_TERM_RATE if long > 0 else SHORT_TERM_RATE
        return (rate * net, 0.0) if net > 0 else (0.0, net)
    if short < 0 and long < 0:
        return 0.0, short + long
    return SHORT_TERM_RATE * short + LONG_TERM_RATE * long, 0.0


def estimated_taxes(lists: list[ListTrades]) -> TaxEstimate:
    """Walk ``lists`` oldest first, keeping each portfolio's lots first in, first out, and
    tax each calendar year's realized gains in taxed lists (:func:`year_tax`), a net loss
    carried forward as a short-term one."""
    lots: dict[tuple[tuple[int, ...], str], deque[_Lot]] = defaultdict(deque)
    gains: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0])
    money: dict[int, float] = {}
    estimate = TaxEstimate()
    for trades in sorted(lists, key=lambda found: found.start):
        home = tuple(trades.portfolios)
        if trades.taxed:
            estimate.taxed_lists += 1
        for trade in trades.trades:
            held = lots[(home, trade.symbol)]
            if trade.side == "buy":
                held.append(_Lot(trade.dollars / trade.price, trade.price, trade.day))
                continue
            wanted = (
                sum(lot.shares for lot in held)
                if trade.side == "sell_all"
                else trade.dollars / trade.price
            )
            if trade.side == "sell" and wanted > sum(lot.shares for lot in held) + 1e-9:
                estimate.unknown_sales += 1
            while wanted > 1e-12 and held:
                lot = held[0]
                sold = min(lot.shares, wanted)
                if trades.taxed:
                    term = 1 if (trade.day - lot.day).days > LONG_TERM_DAYS else 0
                    gains[trade.day.year][term] += sold * (trade.price - lot.price)
                    money[trade.day.year] = trades.money
                lot.shares -= sold
                wanted -= sold
                if lot.shares <= 1e-12:
                    held.popleft()
    carried = 0.0
    for year in sorted(gains):
        short, long = gains[year]
        tax, carried = year_tax(short + carried, long)
        if tax > 0:
            estimate.drags.append(min(1.0, tax / money[year]))
    return estimate


def tax_notice(estimate: TaxEstimate, include_checks: bool = False) -> str | None:
    """What the estimate leaves out, in a sentence or two; ``None`` when nothing."""
    parts = []
    if estimate.unknown_sales:
        sales = "sale" if estimate.unknown_sales == 1 else "sales"
        parts.append(
            f"{estimate.unknown_sales} {sales} of positions held before the first list "
            "counted are left out of the estimated taxes, since their cost is unknown."
        )
    if include_checks and estimate.taxed_lists:
        parts.append("Trades made on Claude checks' advice are not in the estimate.")
    return " ".join(parts) or None
