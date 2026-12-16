"""The score-only portfolio: a rules-only twin of each list of Claude's Picks.

From the same candidates and on the same days as Claude's list, code alone picks the
stocks with PyQxel's best composite scores (:func:`app.stats.picks.with_composite_scores`)
and sizes them by risk, while the funds (a broad fund, bonds, T-bills) keep Claude's
weights, as Claude's sleeve. Measured beside Claude's list, it shows what Claude's
judgment of the stocks adds: same candidates, same days, same costs; only the decisions
differ. It also runs a systematic strategy forward with no look-ahead, which no backtest
can.

Its rules, fixed in advance and never fitted:

- the stocks that can be bought easily (the lenses' floors on daily dollar volume, price,
  and size) with a composite score, best first;
- as many as Claude's list holds, at least :data:`MIN_TWIN_STOCKS`;
- the previous twin's stocks still ranked within twice that number are kept, so it does
  not trade for small changes of rank; the best others fill the rest, at most a sector's
  share of them from one sector;
- each stock weighted by one over its volatility (at least
  :data:`~app.stats.picks_limits.VOLATILITY_FLOOR`), as every stock had medium
  conviction, by the rule a list sized by risk follows
  (:func:`~app.stats.picks_limits.risk_weights`), then held within the limits on one
  stock, a volatile stock, and one sector (:mod:`app.stats.picks_limits`) for the
  profile's risk tolerance.

Claude is never told of it, so it cannot play to it. Nothing here reads the database or
fetches prices.
"""

import math
from collections.abc import Collection, Sequence
from uuid import UUID

from app.models.picks import (
    Pick,
    PickCandidate,
    PickOrder,
    PicksContext,
    PicksReport,
    PicksResponse,
    PicksTwin,
    TwinHolding,
)
from app.stats.picks import (
    MIN_DOLLAR_VOLUME,
    MIN_MARKET_CAP,
    MIN_PRICE,
    with_composite_scores,
)
from app.stats.picks_limits import (
    LIMITS,
    MIN_VOLATILITY,
    limited_weights,
    risk_weights,
    sizing_volatility,
)
from app.stats.picks_stats import half_spread

MIN_TWIN_STOCKS: int = 8
"""Fewest stocks the twin holds, as a recurring list holds at least eight positions."""

KEEP_WITHIN: int = 2
"""A previous twin's stock is kept while it ranks within this many times the twin's size."""

MARKET_BUY = PickOrder(order_type="market", time_in_force="day", if_unfilled="skip")
"""How the twin is bought: at market, at the first session's open."""


def scored_candidates(context: PicksContext) -> list[PickCandidate]:
    """The list's candidates with their composite scores: as stored, or computed from
    their sector percentiles for a list saved before the scores were kept."""
    candidates = list(context.candidates)
    if any(c.composite_score is not None for c in candidates):
        return candidates
    return with_composite_scores(candidates)


def eligible_stocks(candidates: Sequence[PickCandidate]) -> list[PickCandidate]:
    """The stocks the twin may hold, best composite score first (ties to the earlier
    ticker): those with a score that are traded, priced, and sized above the lenses'
    floors. A floor whose figure is unknown is not held against a stock."""

    def above(value: float | None, floor: float) -> bool:
        return value is None or value >= floor

    found = [
        c
        for c in candidates
        if c.asset_type == "stock"
        and c.composite_score is not None
        and above(c.avg_dollar_volume, MIN_DOLLAR_VOLUME)
        and above(c.price, MIN_PRICE)
        and above(c.market_cap, MIN_MARKET_CAP)
    ]
    return sorted(found, key=lambda c: (-(c.composite_score or 0.0), c.symbol))


def chosen_stocks(
    ranked: Sequence[PickCandidate], count: int, previous: Collection[str], sector_share: float
) -> list[PickCandidate]:
    """``count`` stocks of ``ranked`` (best first): the ``previous`` twin's still within
    :data:`KEEP_WITHIN` times ``count``, then the best others, each sector holding at most
    ``sector_share`` of them (at least one), unless too few others remain."""
    near = ranked[: KEEP_WITHIN * count]
    chosen = [c for c in near if c.symbol in previous][:count]
    per_sector = max(1, math.floor(sector_share * count + 1e-9))
    held: dict[str | None, int] = {}
    for c in chosen:
        held[c.sector] = held.get(c.sector, 0) + 1
    passed: list[PickCandidate] = []
    for c in ranked:
        if len(chosen) >= count:
            break
        if c in chosen:
            continue
        if c.sector is not None and held.get(c.sector, 0) >= per_sector:
            passed.append(c)
            continue
        chosen.append(c)
        held[c.sector] = held.get(c.sector, 0) + 1
    # Too few sectors to spread over: the best of those passed fill what is left.
    chosen += passed[: count - len(chosen)]
    order = {c.symbol: at for at, c in enumerate(ranked)}
    return sorted(chosen, key=lambda c: order[c.symbol])


def twin_of(
    report: PicksReport, context: PicksContext, previous: Collection[str] = ()
) -> PicksTwin | None:
    """The twin of Claude's list (``report``, made from ``context``), carrying over the
    ``previous`` twin's stocks where they still rank high; ``None`` when no candidate
    stock has a score to rank by."""
    ranked = eligible_stocks(scored_candidates(context))
    funds = [p for p in report.picks if p.kind == "etf"]
    fund_weight = min(1.0, sum(p.weight for p in funds))
    sleeve = 1.0 - fund_weight
    holdings = [
        TwinHolding(symbol=p.symbol, name=p.name, kind="etf", weight=round(p.weight, 6))
        for p in funds
    ]
    if not ranked:
        return None
    if sleeve <= 1e-9:
        return PicksTwin(holdings=holdings)
    limits = LIMITS[context.profile.risk_tolerance]
    count = min(
        len(ranked), max(MIN_TWIN_STOCKS, sum(1 for p in report.picks if p.kind == "stock"))
    )
    stocks = chosen_stocks(ranked, count, set(previous), limits.sector_cap / sleeve)
    volatility = [sizing_volatility(c, context) for c in stocks]
    # Sized by the same rule as a list sized by risk, every stock at medium conviction.
    raw = risk_weights(
        [0.0] * len(stocks), [True] * len(stocks), ["medium"] * len(stocks), volatility
    )
    # The limits are shares of all the money; within the stocks' sleeve they are larger.
    caps: list[float | None] = [
        min(limits.name_cap, limits.risk_cap / max(v, MIN_VOLATILITY)) / sleeve for v in volatility
    ]
    weights, _ = limited_weights(raw, caps, [c.sector for c in stocks], limits.sector_cap / sleeve)
    holdings += [
        TwinHolding(
            symbol=c.symbol,
            name=c.name,
            kind="stock",
            weight=round(w * sleeve, 6),
            composite_score=c.composite_score,
        )
        for c, w in zip(stocks, weights, strict=True)
    ]
    return PicksTwin(holdings=holdings)


def twin_turnover(twin: PicksTwin, previous: PicksTwin | None) -> float | None:
    """How much of the twin's money changed from the ``previous`` twin's: half the sum of
    how far each holding's weight moved; ``None`` without a previous twin."""
    if previous is None:
        return None
    before = {h.symbol: h.weight for h in previous.holdings}
    after = {h.symbol: h.weight for h in twin.holdings}
    return round(
        0.5
        * sum(abs(after.get(s, 0.0) - before.get(s, 0.0)) for s in before.keys() | after.keys()),
        6,
    )


def twin_spread_cost(
    twin: PicksTwin, previous: PicksTwin | None, context: PicksContext
) -> float | None:
    """The estimated cost in bid-ask spreads of changing the ``previous`` twin into
    ``twin``: each security's half-spread (by the list's candidates' trading) times how
    far its weight moved; ``None`` without a previous twin."""
    if previous is None:
        return None
    known = {c.symbol: c for c in context.candidates}
    before = {h.symbol: h for h in previous.holdings}
    after = {h.symbol: h for h in twin.holdings}
    cost = 0.0
    for symbol in before.keys() | after.keys():
        held = after.get(symbol) or before[symbol]
        facts = known.get(symbol)
        moved = abs(
            (after[symbol].weight if symbol in after else 0.0)
            - (before[symbol].weight if symbol in before else 0.0)
        )
        cost += moved * half_spread(
            None if facts is None else facts.avg_dollar_volume, held.kind == "etf"
        )
    return round(cost, 6)


def twin_list(picks: PicksResponse, twin: PicksTwin) -> PicksResponse:
    """``picks`` as its twin would be measured: the twin's holdings bought at market at
    the first session's open and held to the period's end, as a list of new money (no
    rebuild, no sales, no plan per account), on the same days as Claude's list."""
    report = picks.report.model_copy(
        update={
            "picks": [
                Pick(
                    symbol=h.symbol,
                    name=h.name or h.symbol,
                    kind=h.kind,
                    conviction="medium",
                    weight=h.weight,
                    thesis="",
                    risk="",
                    entry="",
                    exit="",
                    order=MARKET_BUY,
                )
                for h in twin.holdings
                if h.weight > 0
            ],
            "sells": [],
        }
    )
    context = picks.context.model_copy(
        update={"rebuild": False, "per_account": False, "holdings": [], "accounts": []}
    )
    return picks.model_copy(
        update={"report": report, "context": context, "securities": [], "twin": None}
    )


def list_twin(picks: PicksResponse) -> PicksTwin | None:
    """The list's twin as stored, or, for a list saved before twins were kept, built now
    from its stored candidates, without a previous twin to carry over."""
    return picks.twin if picks.twin is not None else twin_of(picks.report, picks.context)


def chained_twins(
    lists: Sequence[PicksResponse], last: dict[float, PicksTwin | None] | None = None
) -> dict[UUID, PicksTwin | None]:
    """Each of ``lists``' twins (:func:`list_twin`), where a list saved before twins were
    kept carries over the twin of the list before it in the same routine: the latest
    earlier one among ``lists`` held as long and remade every period, as a stored twin
    carries over its predecessor's when it is made (with how much it traded since and
    that trading's spreads). A list with no such predecessor among ``lists`` is built
    without one, as before. ``last``, each routine's latest twin by holding period in
    weeks, carries the chain from an earlier batch of lists to this one, and is updated."""
    found: dict[UUID, PicksTwin | None] = {}
    last = {} if last is None else last
    for picks in sorted(lists, key=lambda item: item.generated_at):
        if picks.id is None:
            continue
        weeks = round(picks.context.horizon_weeks, 1)
        routine = picks.context.profile.recurring and not picks.context.profile.sell_at_end
        if picks.twin is not None:
            twin: PicksTwin | None = picks.twin
        else:
            previous = last.get(weeks) if routine else None
            twin = twin_of(
                picks.report,
                picks.context,
                [h.symbol for h in previous.holdings] if previous is not None else (),
            )
            if twin is not None and previous is not None:
                twin = twin.model_copy(
                    update={
                        "turnover": twin_turnover(twin, previous),
                        "spread_cost": twin_spread_cost(twin, previous, picks.context),
                    }
                )
        found[picks.id] = twin
        if routine:
            last[weeks] = twin
    return found
