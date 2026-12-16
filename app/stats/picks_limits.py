"""Limits on the weights of a recurring list of picks, so no single stock or sector can set
the portfolio far back.

Claude sets each pick's weight by conviction and risk, but nothing checked it. For a list
the person makes again every period, the weights are held within round risk budgets that
depend on the profile's risk tolerance (:data:`LIMITS`): a cap on any one stock, a lower
cap on a volatile one (its weight times its volatility stays within a budget), and a cap
on the stocks of one sector together. What a cap cuts is spread over the picks with room,
pro rata. Funds, and picks the screener has no figures for, have no cap. A holding whose
sale would be taxed is never cut below its current weight by the limits alone. Nothing
here reads the database or the network.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from app.core.text import listed
from app.models.picks import Pick, PicksContext, PicksProfile, PicksReport, ScreenerFacts

CLEAN_STEP: int = 20
"""Parts the whole is split into for clean weights: twenty, so each is a multiple of 5%."""


def clean_weights(weights: list[float]) -> list[float]:
    """``weights`` (summing to 1) as whole multiples of 5% that still sum to 1, each the
    nearest it can be, the remainders going to the largest fractions first; none falls to
    zero."""
    scaled = [weight * CLEAN_STEP for weight in weights]
    steps = [max(1, math.floor(value)) for value in scaled]
    order = sorted(
        range(len(weights)), key=lambda i: scaled[i] - math.floor(scaled[i]), reverse=True
    )
    index = 0
    while sum(steps) < CLEAN_STEP:
        steps[order[index % len(order)]] += 1
        index += 1
    while sum(steps) > CLEAN_STEP:
        largest = max(range(len(steps)), key=lambda i: steps[i])
        steps[largest] -= 1
    return [step / CLEAN_STEP for step in steps]


@dataclass(frozen=True)
class WeightLimits:
    """The most of the money one stock, or one sector's stocks together, may hold."""

    name_cap: float
    """Most one stock may hold, however steady it is."""
    risk_cap: float
    """Most a stock's weight times its annual volatility may come to: with 4%, a stock
    alone moves the portfolio about 4% in a one-sigma year."""
    sector_cap: float
    """Most the stocks of one sector may hold together."""
    profile: str
    """The profile these limits are for, in words, as "a moderate profile"."""


LIMITS: dict[str | None, WeightLimits] = {
    "conservative": WeightLimits(0.10, 0.025, 0.30, "a conservative profile"),
    "moderate": WeightLimits(0.15, 0.04, 0.35, "a moderate profile"),
    None: WeightLimits(0.15, 0.05, 0.40, "a profile with no risk tolerance set"),
    "aggressive": WeightLimits(0.20, 0.06, 0.45, "an aggressive profile"),
}
"""The limits for each risk tolerance, ``None`` when the profile sets none. Round risk
budgets, not fitted numbers; the picks' prompt states the same ones."""

MIN_VOLATILITY: float = 0.15
"""The least volatility a stock's cap is figured from, so a stock that has been unusually
calm is not given more than the cap on any one stock allows anyway."""

MAX_PASSES: int = 50
"""Most rounds of cutting and spreading: each round caps at least one more pick or sector,
so 25 positions in a dozen sectors settle well within it."""

TOLERANCE: float = 1e-9
"""How far over a cap a weight may be and still count as within it, for rounding."""


def _figures(context: PicksContext) -> dict[str, ScreenerFacts]:
    """The screener's figures for every candidate and holding, by symbol, a candidate's
    first."""
    found: dict[str, ScreenerFacts] = {f.symbol: f for f in context.holding_figures}
    found.update({c.symbol: c for c in context.candidates})
    return found


def _is_stock(pick: Pick, figures: ScreenerFacts | None) -> bool:
    """Whether the limits apply to ``pick``: a stock the screener has figures for."""
    return figures is not None and figures.asset_type == "stock" and pick.kind == "stock"


def stock_caps(picks: Sequence[Pick], context: PicksContext) -> list[float | None]:
    """Each pick's cap: for a stock, the lower of the cap on any one stock and its risk
    budget over its volatility (at least :data:`MIN_VOLATILITY`), or the first alone when
    its volatility is unknown; ``None`` (no cap) for a fund or a pick without figures."""
    limits = LIMITS[context.profile.risk_tolerance]
    figures = _figures(context)
    caps: list[float | None] = []
    for pick in picks:
        found = figures.get(pick.symbol)
        if found is None or not _is_stock(pick, found):
            caps.append(None)
        elif found.volatility is None or not found.volatility > 0:
            caps.append(limits.name_cap)
        else:
            risk = limits.risk_cap / max(found.volatility, MIN_VOLATILITY)
            caps.append(min(limits.name_cap, risk))
    return caps


def stock_sectors(picks: Sequence[Pick], context: PicksContext) -> list[str | None]:
    """Each pick's sector, for the cap on a sector's stocks together; ``None`` for a fund,
    a pick without figures, or a stock whose sector is unknown."""
    figures = _figures(context)
    sectors: list[str | None] = []
    for pick in picks:
        found = figures.get(pick.symbol)
        sectors.append(found.sector if found is not None and _is_stock(pick, found) else None)
    return sectors


def sale_floors(picks: Sequence[Pick], context: PicksContext) -> list[float]:
    """Below what weight the limits may not cut each pick: in a rebuild, a holding whose
    sale may be taxed (``sales_taxed`` true or unknown, outside an untaxed account) keeps
    its current weight, so the limits alone never make a taxable sale; 0 for the rest."""
    if not context.rebuild or context.untaxed_account:
        return [0.0] * len(picks)
    taxed = {
        h.symbol: h.weight or 0.0
        for h in context.holdings
        if not h.money_market and h.sales_taxed is not False
    }
    return [taxed.get(pick.symbol, 0.0) for pick in picks]


@dataclass(frozen=True)
class _Bounds:
    """The caps in force: each pick's (infinite for none) and each sector's."""

    caps: list[float]
    sectors: dict[str, list[int]]
    sector_caps: dict[str, float]
    relaxed: bool


def _bounds(
    weights: Sequence[float],
    caps: Sequence[float | None],
    sectors: Sequence[str | None],
    sector_cap: float,
    floors: Sequence[float],
) -> _Bounds:
    """The caps each pick and sector are held to: a pick's own, raised to its floor (no
    lower than its weight, since the floor only keeps what Claude chose); a sector's,
    raised to its members' floors together. When they cannot hold all the money (too few
    picks), every cap is raised by one common factor until they just can."""
    kept = [min(floor, weight) for floor, weight in zip(floors, weights, strict=True)]
    limits = [
        math.inf if cap is None else max(cap, floor) for cap, floor in zip(caps, kept, strict=True)
    ]
    members: dict[str, list[int]] = {}
    for i, sector in enumerate(sectors):
        if sector is not None:
            members.setdefault(sector, []).append(i)
    sector_caps = {
        sector: max(sector_cap, sum(kept[i] for i in found)) for sector, found in members.items()
    }
    in_sector = {i for found in members.values() for i in found}
    room = sum(limits[i] for i in range(len(limits)) if i not in in_sector) + sum(
        min(sector_caps[sector], sum(limits[i] for i in found)) for sector, found in members.items()
    )
    if room >= 1 - TOLERANCE:
        return _Bounds(limits, members, sector_caps, False)
    factor = 1 / room
    return _Bounds(
        [limit * factor for limit in limits],
        members,
        {sector: cap * factor for sector, cap in sector_caps.items()},
        True,
    )


def _floors(weights: Sequence[float], floors: Sequence[float]) -> list[float]:
    return [min(floor, weight) for floor, weight in zip(floors, weights, strict=True)]


def limited_weights(
    weights: Sequence[float],
    caps: Sequence[float | None],
    sectors: Sequence[str | None],
    sector_cap: float,
    floors: Sequence[float] | None = None,
) -> tuple[list[float], bool]:
    """``weights`` (scaled to sum to 1) held within ``caps`` and the cap on each sector's
    stocks together, and whether the caps had to be raised to hold all the money.

    Each weight over its cap is clipped to it; each sector over its cap is scaled down to
    it, its members above their ``floors`` pro rata; what was cut is spread over the
    picks below their caps in sectors below theirs, pro rata to their weights; and again,
    until nothing is over. When the caps cannot hold all the money, every cap is first
    raised by one common factor until they just can."""
    count = len(weights)
    total = sum(weights)
    found = [w / total for w in weights] if total > 0 else [1 / count] * count
    lowest = _floors(found, floors or [0.0] * count)
    bounds = _bounds(found, caps, sectors, sector_cap, lowest)
    for _ in range(MAX_PASSES):
        cut = 0.0
        for i in range(count):
            if found[i] > bounds.caps[i]:
                cut += found[i] - bounds.caps[i]
                found[i] = bounds.caps[i]
        for sector, members in bounds.sectors.items():
            over = sum(found[i] for i in members) - bounds.sector_caps[sector]
            if over <= TOLERANCE:
                continue
            spare = {i: found[i] - lowest[i] for i in members if found[i] > lowest[i]}
            free = sum(spare.values())
            if free <= 0:
                continue
            taken = min(over, free)
            for i, above in spare.items():
                found[i] -= above * taken / free
            cut += taken
        if cut <= TOLERANCE:
            break
        held = {s: sum(found[i] for i in m) for s, m in bounds.sectors.items()}
        full = {s for s, total in held.items() if total >= bounds.sector_caps[s] - TOLERANCE}
        takers = [
            i
            for i in range(count)
            if found[i] < bounds.caps[i] - TOLERANCE and sectors[i] not in full
        ]
        if not takers:
            break
        base = sum(found[i] for i in takers)
        for i in takers:
            found[i] += cut * (found[i] / base if base > 0 else 1 / len(takers))
    total = sum(found)
    return [w / total for w in found], bounds.relaxed


def clean_within(
    weights: Sequence[float],
    caps: Sequence[float | None],
    sectors: Sequence[str | None],
    sector_cap: float,
    floors: Sequence[float] | None = None,
) -> list[float]:
    """``weights``, already held within their limits by :func:`limited_weights`, as whole
    multiples of 5% summing to 1 (:func:`clean_weights`), with any that rounding takes
    over its cap, or its sector over the sector's, rounded down a step instead, the step
    going to the pick furthest under its own weight that has room."""
    count = len(weights)
    lowest = _floors(weights, floors or [0.0] * count)
    bounds = _bounds(weights, caps, sectors, sector_cap, lowest)
    steps = [round(w * CLEAN_STEP) for w in clean_weights(list(weights))]
    most = [
        CLEAN_STEP if math.isinf(cap) else max(1, math.floor(cap * CLEAN_STEP + TOLERANCE))
        for cap in bounds.caps
    ]
    sector_most = {
        sector: math.floor(cap * CLEAN_STEP + TOLERANCE)
        for sector, cap in bounds.sector_caps.items()
    }

    def in_sector(sector: str | None) -> int:
        return 0 if sector is None else sum(steps[i] for i in bounds.sectors[sector])

    def has_room(i: int) -> bool:
        sector = sectors[i]
        return steps[i] < most[i] and (sector is None or in_sector(sector) < sector_most[sector])

    for _ in range(CLEAN_STEP * count):
        over = [i for i in range(count) if steps[i] > most[i] and steps[i] > 1]
        for sector, members in bounds.sectors.items():
            if in_sector(sector) > sector_most[sector]:
                over.extend(i for i in members if steps[i] > 1)
        if not over:
            break
        giver = max(over, key=lambda i: (steps[i] - most[i], steps[i]))
        steps[giver] -= 1
        takers = [i for i in range(count) if i != giver and has_room(i)]
        if not takers:
            steps[giver] += 1
            break
        taker = max(takers, key=lambda i: weights[i] * CLEAN_STEP - steps[i])
        steps[taker] += 1
    return [step / CLEAN_STEP for step in steps]


def _percent(weight: float) -> str:
    """A weight as a percentage, to one decimal only where it needs one: "15%", "6.7%"."""
    shown = f"{weight * 100:.1f}".removesuffix(".0")
    return f"{shown}%"


def limits_notice(
    picks: Sequence[Pick],
    before: Sequence[float],
    after: Sequence[float],
    sectors: Sequence[str | None],
    limits: WeightLimits,
    relaxed: bool,
) -> str | None:
    """What the limits changed, in words, or ``None`` when they changed nothing worth
    saying (no weight moved by a tenth of a point). A stock the app sized by risk is cut
    from the weight Claude chose (``claude_weight``), which is the one the person and the
    next list read; one the limits cut but sizing had already raised above Claude's weight
    is no cut from Claude's and is not named."""
    cuts = [
        f"{pick.symbol} from {_percent(chosen)} to {_percent(new)}"
        for pick, old, new in zip(picks, before, after, strict=True)
        if old - new > 0.001
        and (chosen := pick.claude_weight if pick.claude_weight is not None else old) - new > 0.001
    ]
    if not cuts:
        return None
    held: dict[str, tuple[float, float]] = {}
    for sector, old, new in zip(sectors, before, after, strict=True):
        if sector is not None:
            was, now = held.get(sector, (0.0, 0.0))
            held[sector] = (was + old, now + new)
    capped = sorted(
        sector
        for sector, (was, now) in held.items()
        if was > limits.sector_cap + 0.001 and now < was - 0.001
    )
    text = (
        f"PyQxel cut {listed(cuts)} to keep the list within the limits for "
        f"{limits.profile}, and spread the rest over the other picks."
    )
    if capped:
        text += (
            f" The stocks of {listed(capped)} may hold at most "
            f"{_percent(limits.sector_cap)} together{' each' if len(capped) > 1 else ''}."
        )
    if relaxed:
        text += (
            " With this few picks the limits could not hold all the money, so each was "
            "raised by the same share."
        )
    return text


CONVICTION_TILT: dict[str, float] = {"high": 1.5, "medium": 1.0, "low": 0.6}
"""How much more or less money a stock gets for Claude's conviction, when the app sizes
stocks by risk: a bounded tilt, kept until the record shows whether conviction is
calibrated."""

VOLATILITY_FLOOR: float = 0.12
"""The least volatility a stock's size is figured from, so an unusually calm stock is not
given an outsized share."""

UNKNOWN_VOLATILITY: float = 0.30
"""The volatility assumed for a stock without one, when its sector's median is unknown
too: about a typical single stock's."""


def sizes_by_risk(profile: PicksProfile) -> bool:
    """Whether the app sets the stocks' weights by risk (``sizing`` ``risk``), rather than
    keeping Claude's (``claude``): when the profile does not say, a recurring list is sized
    by risk and any other keeps Claude's weights."""
    if profile.sizing is None:
        return profile.recurring
    return profile.sizing == "risk"


def sizing_volatility(figures: ScreenerFacts | None, context: PicksContext) -> float:
    """The volatility a stock is sized by: its own, else its sector's median among the
    screener's stocks, else :data:`UNKNOWN_VOLATILITY`."""
    if figures is not None and figures.volatility is not None and figures.volatility > 0:
        return float(figures.volatility)
    sector = None if figures is None else figures.sector
    for snapshot in context.sectors:
        if sector is not None and snapshot.sector == sector and snapshot.median_volatility:
            return float(snapshot.median_volatility)
    return UNKNOWN_VOLATILITY


def risk_weights(
    weights: Sequence[float],
    stocks: Sequence[bool],
    convictions: Sequence[str],
    volatilities: Sequence[float],
    floors: Sequence[float] | None = None,
) -> list[float]:
    """``weights`` (summing to 1) with the funds' kept and the stocks' share of the money
    (what the funds leave) split among the stocks in proportion to their conviction's tilt
    (:data:`CONVICTION_TILT`) over their volatility (at least :data:`VOLATILITY_FLOOR`):
    steadier stocks get more, and conviction moves a stock's size within bounds. A stock
    is never sized below its floor (in ``floors``, at most its weight in ``weights``), the
    others sharing what is left in the same proportions.

    The one rule both a list sized by risk (:func:`sized_report`) and its score-only twin
    (:mod:`app.stats.picks_twin`) follow, so the two never drift apart."""
    count = len(weights)
    sleeve = max(0.0, 1.0 - sum(w for w, stock in zip(weights, stocks, strict=True) if not stock))
    raw = [
        CONVICTION_TILT.get(conviction, 1.0) / max(volatility, VOLATILITY_FLOOR) if stock else 0.0
        for stock, conviction, volatility in zip(stocks, convictions, volatilities, strict=True)
    ]
    if sum(raw) <= 0:
        return list(weights)
    lowest = [
        min(floor, weight) if stock else 0.0
        for floor, weight, stock in zip(floors or [0.0] * count, weights, stocks, strict=True)
    ]
    held: dict[int, float] = {}
    sized = list(weights)
    for _ in range(count + 1):
        free = [i for i in range(count) if stocks[i] and i not in held]
        room = max(0.0, sleeve - sum(held.values()))
        total = sum(raw[i] for i in free)
        for i in free:
            sized[i] = room * raw[i] / total if total > 0 else 0.0
        under = [i for i in free if sized[i] < lowest[i] - TOLERANCE]
        if not under:
            break
        for i in under:
            held[i] = lowest[i]
            sized[i] = lowest[i]
    return sized


def sized_report(report: PicksReport, context: PicksContext) -> PicksReport:
    """``report``'s picks, their weights already scaled to sum to 1, sized by risk when the
    profile asks (:func:`sizes_by_risk`): the funds keep Claude's weights, and the stocks
    share the rest by :func:`risk_weights`, none below the weight it holds now where its
    sale would be taxed and Claude kept it (:func:`sale_floors`), each pick's split
    between accounts scaled with its weight. Each pick keeps Claude's own weight as
    ``claude_weight``, shown beside the final one; without risk sizing it is left empty,
    as the weight is Claude's."""
    picks = report.picks
    if not sizes_by_risk(context.profile):
        return report.model_copy(
            update={"picks": [pick.model_copy(update={"claude_weight": None}) for pick in picks]}
        )
    figures = _figures(context)
    stocks = [pick.kind == "stock" for pick in picks]
    weights = risk_weights(
        [pick.weight for pick in picks],
        stocks,
        [pick.conviction for pick in picks],
        [sizing_volatility(figures.get(pick.symbol), context) for pick in picks],
        # Sizing alone never makes a taxed sale Claude did not choose.
        sale_floors(picks, context),
    )
    return report.model_copy(
        update={
            "picks": [
                _reweighed(pick, weight).model_copy(update={"claude_weight": pick.weight})
                for pick, weight in zip(picks, weights, strict=True)
            ]
        }
    )


def _reweighed(pick: Pick, weight: float) -> Pick:
    """``pick`` at ``weight``, its split between accounts scaled with it."""
    return pick.model_copy(
        update={
            "weight": weight,
            "allocations": (
                [
                    allocation.model_copy(
                        update={"weight": min(1.0, allocation.weight * weight / pick.weight)}
                    )
                    for allocation in pick.allocations
                ]
                if pick.weight > 0
                else pick.allocations
            ),
        }
    )


def limited_report(report: PicksReport, context: PicksContext, clean: bool) -> PicksReport:
    """``report``'s picks, their weights already scaled to sum to 1, held within the
    limits for a recurring list (:func:`limited_weights`), then made whole multiples of
    5% when ``clean``, each pick's split between accounts scaled with its weight, and
    ``limits_notice`` saying what changed. A list that is not recurring is unchanged."""
    if not context.profile.recurring:
        return report.model_copy(update={"limits_notice": None})
    picks = report.picks
    limits = LIMITS[context.profile.risk_tolerance]
    caps = stock_caps(picks, context)
    sectors = stock_sectors(picks, context)
    floors = sale_floors(picks, context)
    before = [pick.weight for pick in picks]
    limited, relaxed = limited_weights(before, caps, sectors, limits.sector_cap, floors)
    weights = limited
    if clean and len(picks) <= CLEAN_STEP:
        weights = clean_within(limited, caps, sectors, limits.sector_cap, floors)
    settled = [_reweighed(pick, weight) for pick, weight in zip(picks, weights, strict=True)]
    notice = limits_notice(picks, before, limited, sectors, limits, relaxed)
    return report.model_copy(update={"picks": settled, "limits_notice": notice})
