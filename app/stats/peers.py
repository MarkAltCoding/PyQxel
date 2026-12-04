"""Where a stock's screening metrics fall among its peers', and which named peers its
peer table compares it with.

Percentiles count the peers below the stock and half of those tied with it, so they do
not depend on which way is better: a high P/E and a high margin both rank high. A P/E
is compared only among profitable companies, since a negative P/E is a loss, not a
cheap price.
"""

import math
import statistics
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.stats.share_classes import main_classes
from app.models.metrics import KeyMetrics
from app.models.peers import ListedPeer, PeerReason, PeerRow, us_peer_symbol
from app.models.screener import PeerMetric, ScreenedStock, ScreenField, ScreenMetrics

PEER_FIELDS: tuple[ScreenField, ...] = (
    "market_cap",
    "avg_dollar_volume",
    "pe_ratio",
    "price_to_sales",
    "ev_to_ebitda",
    "fcf_yield",
    "gross_margin",
    "operating_margin",
    "net_margin",
    "return_on_equity",
    "revenue_growth",
    "earnings_growth",
    "return_1m",
    "return_6m",
    "momentum_12_1",
    "volatility",
    "max_drawdown",
    "beta_market",
)
"""Metrics compared with peers: size, valuation, profitability, growth, price momentum,
and risk. The remaining factor betas are in the analysis's own factor exposures."""

MIN_PEERS_WITH_DATA: int = 5
"""Fewest peers with a metric for its median and percentile to be given."""


def _value(stock: ScreenMetrics, field: ScreenField) -> float | None:
    """``field`` of ``stock``, leaving out a P/E that is a loss."""
    value: float | None = getattr(stock, field)
    if field == "pe_ratio" and value is not None and value <= 0:
        return None
    return value


def percentile_in_sorted(value: float, ordered: Sequence[float]) -> float:
    """:func:`percentile_of` for ``ordered``, already sorted: two binary searches in
    place of a pass over every value, for ranking many stocks among one sector."""
    if not ordered:
        raise ValueError("A percentile needs at least one other value.")
    below = bisect_left(ordered, value)
    ties = bisect_right(ordered, value) - below
    return 100 * (below + ties / 2) / len(ordered)


def percentile_of(value: float, others: Sequence[float]) -> float:
    """Percent of ``others`` below ``value``, counting ties as half."""
    if not others:
        raise ValueError("A percentile needs at least one other value.")
    below = sum(other < value for other in others)
    ties = sum(other == value for other in others)
    return 100 * (below + ties / 2) / len(others)


def compare_to_peers(stock: ScreenMetrics, peers: Sequence[ScreenMetrics]) -> list[PeerMetric]:
    """Rank each of :data:`PEER_FIELDS` of ``stock`` among ``peers``, which exclude it."""
    metrics: list[PeerMetric] = []
    for field in PEER_FIELDS:
        own: float | None = getattr(stock, field)
        values = [value for peer in peers if (value := _value(peer, field)) is not None]
        enough = len(values) >= MIN_PEERS_WITH_DATA
        comparable = _value(stock, field)
        metrics.append(
            PeerMetric(
                field=field,
                value=own,
                peer_median=statistics.median(values) if enough else None,
                percentile=(
                    percentile_of(comparable, values) if enough and comparable is not None else None
                ),
                peers_with_data=len(values),
            )
        )
    return metrics


PEER_TABLE_SIZE: int = 6
"""Peers named beside a stock in its peer table: enough to compare, few enough to read."""

LISTED_FIRST: int = 4
"""Of them, at most this many from the providers' lists before the screener's stocks of
the same industry and nearest size take the rest; more when the screener has too few."""


@dataclass(frozen=True)
class PeerCandidate:
    """A company chosen for a stock's peer table, and why."""

    symbol: str
    reasons: tuple[PeerReason, ...]
    name: str | None = None
    market_cap: float | None = None


def size_distance(cap: float | None, own: float | None) -> float:
    """How far apart two market caps are, as the size of their log ratio: 2x apart is as
    far as half. Unknown sizes are as far as can be."""
    if cap is None or own is None or cap <= 0 or own <= 0:
        return math.inf
    return abs(math.log(cap / own))


def choose_peers(
    symbol: str,
    own_cap: float | None,
    industry: Sequence[ScreenedStock],
    finnhub: Sequence[str],
    fmp: Sequence[ListedPeer],
    screened: Mapping[str, ScreenedStock],
    own_cik: int | None = None,
    limit: int = PEER_TABLE_SIZE,
) -> list[PeerCandidate]:
    """Up to ``limit`` peers of ``symbol``: the companies Finnhub and FMP list (those both
    list first, then the nearest in size), then ``industry``'s stocks nearest in size.

    Args:
        symbol: The stock, which is never its own peer.
        own_cap: Its market cap, for matching sizes.
        industry: Stocks in its industry in the screener, its other share classes left out.
        finnhub: The symbols Finnhub lists as its peers, in Finnhub's order.
        fmp: The US companies FMP lists, with their names and market caps.
        screened: What the screener holds of any of these, by symbol: its market cap and
            CIK are preferred to FMP's, and a listed company with ``own_cik`` is the stock's
            other share class, not a peer.
        own_cik: The stock's SEC registrant.
        limit: Peers wanted.
    """
    own = symbol.strip().upper()
    # A company that lists several share classes is one peer, in the class that stands
    # for it: the most traded (app.stats.share_classes).
    main = main_classes([*industry, *screened.values()])
    industry = [stock for stock in industry if main.get(stock.symbol, stock.symbol) == stock.symbol]
    in_industry = {stock.symbol for stock in industry}
    listed: dict[str, PeerCandidate] = {}
    order: dict[str, int] = {}

    def add(found: str | None, reason: PeerReason, name: str | None, cap: float | None) -> None:
        if found is None or found == own:
            return
        found = main.get(found, found)
        known = screened.get(found)
        if known is not None and own_cik is not None and known.cik == own_cik:
            return
        before = listed.get(found)
        reasons = (*(before.reasons if before else ()), reason)
        listed[found] = PeerCandidate(
            symbol=found,
            reasons=reasons,
            name=known.name if known else (before.name if before else None) or name,
            market_cap=(known.market_cap if known else None)
            or (before.market_cap if before else None)
            or cap,
        )
        order.setdefault(found, len(order))

    for peer in finnhub:
        add(us_peer_symbol(peer), "finnhub", None, None)
    for listed_peer in fmp:
        add(listed_peer.symbol, "fmp", listed_peer.name, listed_peer.market_cap)
    ranked = sorted(
        listed.values(),
        key=lambda c: (len(c.reasons) < 2, size_distance(c.market_cap, own_cap), order[c.symbol]),
    )
    ranked = [
        PeerCandidate(
            symbol=c.symbol,
            reasons=("industry", *c.reasons) if c.symbol in in_industry else c.reasons,
            name=c.name,
            market_cap=c.market_cap,
        )
        for c in ranked
    ]
    nearest = sorted(
        (stock for stock in industry if stock.symbol not in listed and stock.symbol != own),
        key=lambda stock: (size_distance(stock.market_cap, own_cap), stock.symbol),
    )
    chosen = ranked[:LISTED_FIRST]
    chosen += [
        PeerCandidate(
            symbol=stock.symbol,
            reasons=("industry",),
            name=stock.name,
            market_cap=stock.market_cap,
        )
        for stock in nearest[: max(0, limit - len(chosen))]
    ]
    chosen += ranked[LISTED_FIRST : LISTED_FIRST + max(0, limit - len(chosen))]
    return chosen


def _profit_multiple(value: float | None) -> float | None:
    """A price multiple of earnings, left out when the earnings are a loss."""
    return value if value is not None and value > 0 else None


def screener_row(stock: ScreenedStock, reasons: Sequence[PeerReason] = ()) -> PeerRow:
    """A peer table row from the screener's figures of ``stock``."""
    return PeerRow(
        symbol=stock.symbol,
        name=stock.name,
        reasons=list(reasons),
        source="screener",
        market_cap=stock.market_cap,
        pe_ratio=_profit_multiple(stock.pe_ratio),
        price_to_sales=stock.price_to_sales,
        ev_to_ebitda=_profit_multiple(stock.ev_to_ebitda),
        revenue_growth=stock.revenue_growth,
        earnings_growth=stock.earnings_growth,
        gross_margin=stock.gross_margin,
        operating_margin=stock.operating_margin,
        net_margin=stock.net_margin,
        return_on_equity=stock.return_on_equity,
        return_6m=stock.return_6m,
        volatility=stock.volatility,
        beta=stock.beta_market,
    )


def finnhub_row(
    symbol: str, metrics: KeyMetrics, name: str | None = None, reasons: Sequence[PeerReason] = ()
) -> PeerRow:
    """A peer table row from Finnhub's key metrics of ``symbol``."""
    return PeerRow(
        symbol=symbol,
        name=name,
        reasons=list(reasons),
        source="finnhub",
        market_cap=metrics.market_cap,
        pe_ratio=_profit_multiple(metrics.pe_ttm),
        price_to_sales=metrics.ps_ttm,
        ev_to_ebitda=_profit_multiple(metrics.ev_ebitda_ttm),
        revenue_growth=metrics.revenue_growth_ttm,
        earnings_growth=metrics.eps_growth_ttm,
        gross_margin=metrics.gross_margin_ttm,
        operating_margin=metrics.operating_margin_ttm,
        net_margin=metrics.net_margin_ttm,
        return_on_equity=metrics.roe_ttm,
        return_1y=metrics.return_52_week,
        beta=metrics.beta,
    )


def bare_row(candidate: PeerCandidate) -> PeerRow:
    """A row for a peer neither the screener nor Finnhub has figures of: its name and, from
    FMP's list, its market cap."""
    return PeerRow(
        symbol=candidate.symbol,
        name=candidate.name,
        reasons=list(candidate.reasons),
        source="fmp" if candidate.market_cap is not None else "none",
        market_cap=candidate.market_cap,
    )


def ordered_rows(subject: PeerRow, peers: Sequence[PeerRow]) -> list[PeerRow]:
    """The stock first, then its peers from largest to smallest, unknown sizes last."""
    ranked = sorted(peers, key=lambda row: (row.market_cap is None, -(row.market_cap or 0)))
    return [subject.model_copy(update={"subject": True, "reasons": []}), *ranked]
