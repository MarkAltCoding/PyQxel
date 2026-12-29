"""Choosing the candidates Claude picks from: the screener's leaders on many measures.

The screener holds thousands of securities, too many to show Claude, and most are not
worth showing. Each :class:`Lens` is a screen that takes the leaders on one measure, among
securities liquid and large enough to buy; the candidates are their union, so the list
holds what is strongest on value, growth, quality, momentum, and steadiness at once, and
Claude judges between them. Nothing here reads the database: the endpoint runs each lens's
screen and hands the results to :func:`merge_candidates`.
"""

import re
import statistics
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import TypeVar

from app.models.markets import EarningsEvent
from app.models.news import NewsArticle, NewsHeadline
from app.models.picks import (
    MAX_CANDIDATE_EVENTS,
    MAX_CANDIDATES,
    CandidateEvents,
    CandidateFiling,
    PickCandidate,
    ScoredFacts,
    ScreenerFacts,
    SectorSnapshot,
)
from app.models.alternative import SecFiling
from app.models.signals import EarningsSurprise, InsiderTrade, RecommendationMonth
from app.models.screener import (
    AssetType,
    ScreenedStock,
    ScreenField,
    ScreenFilter,
    ScreenRequest,
    ScreenSort,
)
from app.stats.evidence import NewsFocus
from app.stats.news import (
    ABOUT_COMPANY,
    company_focus,
    company_headline_importance,
    company_articles,
    company_names,
    events_first,
)
from app.stats.peers import percentile_in_sorted
from app.stats.sentiment import article_label, balance_sentiment

MIN_MARKET_CAP: float = 300_000_000.0
"""Smallest company offered as a candidate: below it, figures are noisy and trading thin."""

MIN_DOLLAR_VOLUME: float = 5_000_000.0
"""Least traded a day, in dollars, for a candidate to be easy to buy and sell."""

MIN_PRICE: float = 2.0
"""Lowest share price offered, leaving out penny stocks."""


GEARED_FUND_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # A multiple of a day's move: 2x, 3X, 1.5x, -1x, or cut short in a stored name,
        # where it runs into the words around it: "BL3X" (bull), "BR3X" (bear), "B2X",
        # "2XL", "2XLNG", "2XSHT", "3XE", "BL3".
        r"\b\d+(\.\d+)?x\b",
        r"-\d+(\.\d+)?x\b",
        r"(?<![a-z0-9])(bl|br)\s?\d(\.\d+)?x?e?\b",
        r"(?<![a-z0-9])b\d(\.\d+)?x\b",
        r"\b\d(\.\d+)?x(l|lng|long|s|sht|short)\b",
        r"\b\d\.\d+ (long|short)\b",
        # ProShares' names for twice or three times a day's move, or its opposite: Ultra,
        # UltraPro, UltraShort (cut to "Ultpro", "Ultrashrt", "Ultshrt"). Other funds use
        # "ultra" for ultra-short bonds or a deep buffer, so only a ProShares name counts.
        r"\bprosh\w*\b.*\bult(ra)?(pro|short|shrt)?\b",
        r"\bleveraged\b",
        r"\binverse\b",
        r"\bbull\b",
        r"\bbear\b",
        r"\bdaily\b",
        r"\bvix\b",
        r"volatility futures",
        r"volatility premium",
        # A fund that goes short ("SHRT" and "SHT" in a cut name), not one holding
        # short-term or short-dated bonds ("Short DUR", "SHRT TRM", "Short Muni"), a
        # long/short fund, or one whose cut name ends at the word.
        r"(?<!long/)(?<!long-)(?<!muni )(?<!ult-)(?<!ult )(?<!ultr )(?<!ultra )(?<!ultra-)"
        r"\b(short|shrt|sht)\b"
        r"(?!-| term| trm| treas| dur| mat| bond| income| muni| tax|\s*$)",
    )
)
"""Words in a fund's name that mark it as leveraged, inverse, or holding volatility
futures: see :func:`is_geared_fund`."""


def is_geared_fund(name: str) -> bool:
    """Whether a fund named ``name`` is leveraged, inverse, or holds volatility futures.

    Such funds reset every day, so over weeks their return drifts from the multiple of the
    market they follow, worst when it swings: tools for day traders, not for a portfolio
    followed for months. A wrong match only keeps a fund out of the lenses; one the person
    adds or holds still reaches Claude."""
    return any(pattern.search(name) for pattern in GEARED_FUND_PATTERNS)


@dataclass(frozen=True)
class Lens:
    """One measure the screener's leaders are taken on."""

    name: str
    """What a candidate found through it is said to lead on."""
    field: ScreenField
    descending: bool
    count: int
    asset_type: AssetType = "stock"
    filters: tuple[ScreenFilter, ...] = ()
    """Bounds beyond the baseline, which keep out figures too extreme to be meaningful."""

    def request(self) -> ScreenRequest:
        """The screen that finds this lens's leaders."""
        baseline = [
            ScreenFilter(field="avg_dollar_volume", min=MIN_DOLLAR_VOLUME),
            ScreenFilter(field="price", min=MIN_PRICE),
        ]
        if self.asset_type == "stock":
            baseline.append(ScreenFilter(field="market_cap", min=MIN_MARKET_CAP))
        return ScreenRequest(
            universe="all",
            asset_types=[self.asset_type],
            filters=[*baseline, *self.filters],
            sort=ScreenSort(field=self.field, descending=self.descending),
            limit=self.count,
        )

    @property
    def skips(self) -> Callable[[str], bool] | None:
        """Which names the screen leaves out before it ranks: leveraged, inverse, and
        volatility-futures funds from a lens of ETFs (a stock lens holds none, and
        reading every stock's name would cost the database transfer for nothing)."""
        return is_geared_fund if self.asset_type == "etf" else None


def _bounded(
    name: ScreenField, low: float | None = None, high: float | None = None
) -> ScreenFilter:
    return ScreenFilter(field=name, min=low, max=high)


SMALL_MID_CAP: float = 10_000_000_000.0
"""Market cap, in dollars, below which a company counts as small or mid cap."""

LENSES: tuple[Lens, ...] = (
    Lens("largest companies", "market_cap", True, 50),
    Lens("12-month momentum", "momentum_12_1", True, 30),
    Lens("6-month return", "return_6m", True, 20),
    Lens(
        "near 52-week high",
        "high_52w_ratio",
        True,
        20,
        filters=(_bounded("momentum_12_1", low=0.0),),
    ),
    Lens(
        "1-month pullback in an uptrend",
        "return_1m",
        False,
        15,
        filters=(_bounded("momentum_12_1", low=0.1),),
    ),
    Lens("free cash flow yield", "fcf_yield", True, 30, filters=(_bounded("fcf_yield", high=0.5),)),
    Lens("low P/E", "pe_ratio", False, 20, filters=(_bounded("pe_ratio", low=1.0),)),
    Lens(
        "revenue growth",
        "revenue_growth",
        True,
        25,
        filters=(_bounded("revenue_growth", high=5.0),),
    ),
    Lens(
        "earnings growth",
        "earnings_growth",
        True,
        20,
        filters=(_bounded("earnings_growth", high=10.0), _bounded("pe_ratio", low=1.0)),
    ),
    Lens(
        "return on equity",
        "return_on_equity",
        True,
        25,
        filters=(_bounded("return_on_equity", high=2.0),),
    ),
    Lens("operating margin", "operating_margin", True, 20),
    Lens("gross margin", "gross_margin", True, 15),
    Lens(
        "low EV/EBITDA",
        "ev_to_ebitda",
        False,
        15,
        filters=(_bounded("ev_to_ebitda", low=1.0),),
    ),
    Lens(
        "low price to sales with growth",
        "price_to_sales",
        False,
        15,
        filters=(_bounded("price_to_sales", low=0.05), _bounded("revenue_growth", low=0.1)),
    ),
    Lens("net margin", "net_margin", True, 15),
    Lens("smallest companies", "market_cap", False, 25),
    Lens(
        "value tilt",
        "beta_value",
        True,
        15,
        filters=(_bounded("factor_r_squared", low=0.1),),
    ),
    Lens(
        "small-company tilt",
        "beta_size",
        True,
        15,
        filters=(_bounded("factor_r_squared", low=0.1),),
    ),
    Lens("low volatility", "volatility", False, 25),
    Lens("small drawdown", "max_drawdown", True, 15),
    Lens(
        "low market beta",
        "beta_market",
        False,
        15,
        filters=(_bounded("beta_market", low=0.0), _bounded("factor_r_squared", low=0.1)),
    ),
    # Under-followed companies: small and mid caps, which fewer analysts and large funds
    # cover, on what tends to matter for them.
    Lens(
        "small/mid cap: growth with free cash flow",
        "revenue_growth",
        True,
        20,
        filters=(
            _bounded("market_cap", high=SMALL_MID_CAP),
            _bounded("revenue_growth", high=5.0),
            _bounded("fcf_yield", low=0.02),
        ),
    ),
    Lens(
        "small/mid cap: free cash flow yield",
        "fcf_yield",
        True,
        20,
        filters=(_bounded("market_cap", high=SMALL_MID_CAP), _bounded("fcf_yield", high=0.5)),
    ),
    Lens(
        "small/mid cap: 12-month momentum",
        "momentum_12_1",
        True,
        20,
        filters=(_bounded("market_cap", high=SMALL_MID_CAP),),
    ),
    Lens(
        "small/mid cap: return on equity at a low P/E",
        "return_on_equity",
        True,
        20,
        filters=(
            _bounded("market_cap", high=SMALL_MID_CAP),
            _bounded("return_on_equity", high=2.0),
            _bounded("pe_ratio", low=1.0, high=20.0),
        ),
    ),
    Lens(
        "cheap fast growers",
        "ev_to_ebitda",
        False,
        20,
        filters=(_bounded("ev_to_ebitda", low=1.0), _bounded("revenue_growth", low=0.15, high=5.0)),
    ),
    Lens(
        "recovering after a down year",
        "return_1m",
        True,
        15,
        filters=(_bounded("momentum_12_1", high=-0.1), _bounded("fcf_yield", low=0.0)),
    ),
    Lens("most traded ETFs", "avg_dollar_volume", True, 40, asset_type="etf"),
    Lens("ETF 12-month momentum", "momentum_12_1", True, 15, asset_type="etf"),
    Lens("low-volatility ETFs", "volatility", False, 10, asset_type="etf"),
)
"""The measures candidates are taken on, in the order their leaders are listed."""


def lenses_for(asset_types: list[AssetType]) -> list[Lens]:
    """The lenses for the kinds of security wanted; every one when none is named."""
    return [lens for lens in LENSES if not asset_types or lens.asset_type in asset_types]


SCORE_LEADERS: str = "PyQxel score leaders"
"""The lens of the stocks with PyQxel's best composite scores in the whole screener."""

SCORE_LEADERS_COUNT: int = 80
"""How many of the whole screener's best-scored stocks the score leaders lens takes: they
give the table breadth on every theme at once, at no cost, where the first pass over the
whole screener is not made."""


def wants_stocks(asset_types: Collection[AssetType]) -> bool:
    """Whether stocks are among the kinds of security wanted (every kind when none is
    named)."""
    return not asset_types or "stock" in asset_types


def score_leaders(
    companies: Sequence[ScreenedStock], count: int = SCORE_LEADERS_COUNT
) -> list[ScreenedStock]:
    """The ``count`` stocks of ``companies`` (the whole screener's) with the best composite
    scores (:func:`with_composite_scores`, ties to the earlier ticker) among those as easy
    to buy as any lens's leaders: trading at least :data:`MIN_DOLLAR_VOLUME` a day, at
    :data:`MIN_PRICE` a share or more, and worth :data:`MIN_MARKET_CAP` or more.

    Each is scored against its whole sector, as every candidate is, so a stock's score
    here is the score it carries in the table."""

    def above(value: float | None, floor: float) -> bool:
        return value is not None and value >= floor

    liquid = [
        stock
        for stock in companies
        if stock.asset_type == "stock"
        and above(stock.avg_dollar_volume, MIN_DOLLAR_VOLUME)
        and above(stock.price, MIN_PRICE)
        and above(stock.market_cap, MIN_MARKET_CAP)
    ]
    rows = [
        PickCandidate(**stock.model_dump(include=set(PickCandidate.model_fields)), lenses=[])
        for stock in liquid
    ]
    scored = with_composite_scores(with_sector_percentiles(rows, companies))
    best = sorted(
        (row for row in scored if row.composite_score is not None),
        key=lambda row: (-(row.composite_score or 0.0), row.symbol),
    )[:count]
    by_symbol = {stock.symbol: stock for stock in liquid}
    return [by_symbol[row.symbol] for row in best]


def merge_candidates(
    found: Sequence[tuple[Lens | str, Sequence[ScreenedStock]]],
) -> list[PickCandidate]:
    """The union of every lens's leaders (a lens, or a lens's name such as
    :data:`SCORE_LEADERS`), each security once with the lenses it led on, in the order
    first found, up to :data:`~app.models.picks.MAX_CANDIDATES`."""
    candidates: dict[str, PickCandidate] = {}
    for lens, stocks in found:
        name = lens if isinstance(lens, str) else lens.name
        for stock in stocks:
            known = candidates.get(stock.symbol)
            if known is not None:
                if name not in known.lenses:
                    known.lenses.append(name)
                continue
            if len(candidates) >= MAX_CANDIDATES:
                continue
            candidates[stock.symbol] = PickCandidate(
                **stock.model_dump(include=set(PickCandidate.model_fields) - {"lenses"}),
                lenses=[name],
            )
    return list(candidates.values())


SECTOR_PERCENTILE_FIELDS: tuple[ScreenField, ...] = (
    "pe_ratio",
    "forward_pe",
    "ev_to_ebitda",
    "fcf_yield",
    "revenue_growth",
    "operating_margin",
    "return_on_equity",
    "roic",
    "net_debt_to_ebitda",
    "piotroski_f_score",
    "momentum_12_1",
    "volatility",
)
"""Figures each candidate is ranked on within its sector, as ``<field>_sector_pct``."""

MIN_SECTOR_STOCKS: int = 5
"""Fewest stocks of a sector with a figure for a candidate to be ranked among them on it."""

ALL_STOCKS: str = "All stocks"
"""The name of the whole screener's row among the sector snapshots."""


LOSS_MULTIPLES: frozenset[str] = frozenset({"pe_ratio", "forward_pe", "ev_to_ebitda"})
"""Valuation multiples that are a loss, not a bargain, when zero or negative: such a
figure is left out of its sector's ranks and medians, and is given no rank of its own, so
a loss-making company never reads as cheap, and its peers' ranks are not pushed up by it.
(A negative EV/EBITDA can also be a company worth less than its cash; that is rare enough
to leave out too.)"""


def _is_loss(field: str, value: float) -> bool:
    """Whether ``value`` of ``field`` is a multiple of a loss rather than of earnings."""
    return field in LOSS_MULTIPLES and value <= 0


def _usable(stock: ScreenedStock, field: ScreenField) -> float | None:
    """``field`` of ``stock``, leaving out a multiple that is a loss
    (:data:`LOSS_MULTIPLES`) and anything not finite."""
    value: float | None = getattr(stock, field)
    if value is None or value != value:
        return None
    if _is_loss(field, value):
        return None
    return value


def _median(values: Sequence[float]) -> float | None:
    return round(statistics.median(values), 4) if values else None


def _snapshot(name: str, stocks: Sequence[ScreenedStock]) -> SectorSnapshot:
    def figures(field: ScreenField) -> list[float]:
        return [value for stock in stocks if (value := _usable(stock, field)) is not None]

    six_months = figures("return_6m")
    return SectorSnapshot(
        sector=name,
        stocks=len(stocks),
        median_pe_ratio=_median(figures("pe_ratio")),
        median_ev_to_ebitda=_median(figures("ev_to_ebitda")),
        median_fcf_yield=_median(figures("fcf_yield")),
        median_revenue_growth=_median(figures("revenue_growth")),
        median_operating_margin=_median(figures("operating_margin")),
        median_return_1m=_median(figures("return_1m")),
        median_return_6m=_median(six_months),
        median_momentum_12_1=_median(figures("momentum_12_1")),
        median_volatility=_median(figures("volatility")),
        rising_6m=(
            round(sum(1 for value in six_months if value > 0) / len(six_months), 4)
            if six_months
            else None
        ),
    )


def _by_sector(stocks: Iterable[ScreenedStock]) -> dict[str, list[ScreenedStock]]:
    sectors: dict[str, list[ScreenedStock]] = {}
    for stock in stocks:
        if stock.asset_type == "stock" and stock.sector:
            sectors.setdefault(stock.sector, []).append(stock)
    return sectors


def sector_snapshots(
    stocks: Sequence[ScreenedStock], only: Collection[str] | None = None
) -> list[SectorSnapshot]:
    """The whole screener's stocks, then each sector's (those in ``only``, when given),
    largest sector first, as medians."""
    companies = [stock for stock in stocks if stock.asset_type == "stock"]
    if not companies:
        return []
    sectors = sorted(
        (
            (name, group)
            for name, group in _by_sector(companies).items()
            if only is None or name in only
        ),
        key=lambda item: (-len(item[1]), item[0]),
    )
    return [_snapshot(ALL_STOCKS, companies)] + [_snapshot(name, group) for name, group in sectors]


Facts = TypeVar("Facts", bound=ScreenerFacts)


def with_sector_percentiles(
    candidates: list[Facts], stocks: Sequence[ScreenedStock]
) -> list[Facts]:
    """``candidates`` with where each stock's figures fall in its sector, as
    ``<field>_sector_pct`` for each of :data:`SECTOR_PERCENTILE_FIELDS`."""
    sectors = _by_sector(stocks)
    values: dict[tuple[str, ScreenField], list[float]] = {}
    for name, group in sectors.items():
        for field in SECTOR_PERCENTILE_FIELDS:
            values[name, field] = sorted(
                value for stock in group if (value := _usable(stock, field)) is not None
            )
    ranked = []
    for candidate in candidates:
        update: dict[str, float] = {}
        if candidate.asset_type == "stock" and candidate.sector in sectors:
            for field in SECTOR_PERCENTILE_FIELDS:
                own = getattr(candidate, field)
                if own is None or own != own or _is_loss(field, own):
                    continue
                peers = values[candidate.sector, field]
                if len(peers) >= MIN_SECTOR_STOCKS:
                    update[f"{field}_sector_pct"] = round(percentile_in_sorted(own, peers), 1)
        ranked.append(candidate.model_copy(update=update) if update else candidate)
    return ranked


MIN_THEMES: int = 2
"""Fewest theme scores a stock needs for a composite score."""


def _theme(parts: Iterable[float | None]) -> float | None:
    """The mean of the ``parts`` that could be had, to a tenth; ``None`` when none could."""
    known = [part for part in parts if part is not None]
    return round(statistics.fmean(known), 1) if known else None


def _cheapness(percentile: float | None, multiple: float | None) -> float | None:
    """100 minus a valuation multiple's sector ``percentile``, so cheap scores high; left
    out when the ``multiple`` is zero or negative, a loss rather than a bargain."""
    if percentile is None or multiple is None or multiple <= 0:
        return None
    return 100 - percentile


def momentum_score(facts: ScreenerFacts) -> float | None:
    """Twelve-month momentum, skipping the last month, against the stock's sector."""
    return _theme([facts.momentum_12_1_sector_pct])


def quality_score(facts: ScreenerFacts) -> float | None:
    """Returns on capital, margins, the F-score, and light debt, against the sector.

    A negative net debt to EBITDA is net cash only when EBITDA is positive, which a
    positive EV/EBITDA shows; with EBITDA negative or unknown, it is left out."""
    debt = facts.net_debt_to_ebitda_sector_pct
    if debt is not None and facts.net_debt_to_ebitda is not None:
        if facts.net_debt_to_ebitda < 0 and not (facts.ev_to_ebitda or 0) > 0:
            debt = None
    return _theme(
        [
            facts.roic_sector_pct,
            facts.operating_margin_sector_pct,
            facts.return_on_equity_sector_pct,
            facts.piotroski_f_score_sector_pct,
            None if debt is None else 100 - debt,
        ]
    )


def value_score(facts: ScreenerFacts) -> float | None:
    """Cash flow and earnings yields against the sector: a high free cash flow yield and
    low multiples score high, and a multiple that is a loss is left out."""
    return _theme(
        [
            facts.fcf_yield_sector_pct,
            _cheapness(facts.pe_ratio_sector_pct, facts.pe_ratio),
            _cheapness(facts.forward_pe_sector_pct, facts.forward_pe),
            _cheapness(facts.ev_to_ebitda_sector_pct, facts.ev_to_ebitda),
        ]
    )


def low_risk_score(facts: ScreenerFacts) -> float | None:
    """Lower volatility than the sector's stocks scores high."""
    volatility = facts.volatility_sector_pct
    return None if volatility is None else round(100 - volatility, 1)


def composite_score(themes: Sequence[float | None]) -> float | None:
    """The mean of the theme scores that could be had, with equal weights and nothing
    fitted; ``None`` with fewer than :data:`MIN_THEMES`."""
    known = [theme for theme in themes if theme is not None]
    return round(statistics.fmean(known), 1) if len(known) >= MIN_THEMES else None


def with_composite_scores[S: ScoredFacts](candidates: list[S]) -> list[S]:
    """``candidates`` with PyQxel's four theme scores and their composite, from the sector
    percentiles :func:`with_sector_percentiles` set, and each stock's ``composite_rank``
    among them (1 the highest; ties go to the earlier ticker). Funds get none.

    Value and momentum together have beaten either alone, and quality and low volatility
    are further, separate sources of return for the risk; equal weights keep it from being
    fitted to the past."""
    scored: list[S] = []
    for candidate in candidates:
        if candidate.asset_type != "stock":
            scored.append(candidate)
            continue
        themes = {
            "momentum_score": momentum_score(candidate),
            "quality_score": quality_score(candidate),
            "value_score": value_score(candidate),
            "low_risk_score": low_risk_score(candidate),
        }
        scored.append(
            candidate.model_copy(
                update={**themes, "composite_score": composite_score(list(themes.values()))}
            )
        )
    return with_composite_ranks(scored)


def with_composite_ranks[S: ScoredFacts](candidates: list[S]) -> list[S]:
    """``candidates`` with each scored stock's ``composite_rank`` among them (1 the
    highest; ties go to the earlier ticker), in their own order.

    Run again on the candidates Claude is shown, after a prompt too long to read whole
    has lost its last rows (:func:`app.api.v1.endpoints.picks.fit_picks`), so the ranks
    run 1, 2, 3, and on with no gap for a stock that is no longer there."""
    order = sorted(
        (candidate for candidate in candidates if candidate.composite_score is not None),
        key=lambda candidate: (-(candidate.composite_score or 0.0), candidate.symbol),
    )
    rank = {candidate.symbol: at for at, candidate in enumerate(order, start=1)}
    return [
        (
            candidate
            if candidate.composite_rank == rank.get(candidate.symbol)
            else candidate.model_copy(update={"composite_rank": rank.get(candidate.symbol)})
        )
        for candidate in candidates
    ]


def with_held_ranks[S: ScoredFacts](held: list[S], candidates: Sequence[ScoredFacts]) -> list[S]:
    """The holdings' figures ``held``, each scored stock's ``composite_rank`` where its score
    would place it among ``candidates`` (1 above them all; a tie goes to the candidate), so
    Claude reads a holding's standing in the same order as the candidates'. A holding
    that is a candidate too takes the candidate's place, not counting itself."""
    scores = [(c.symbol, c.composite_score) for c in candidates if c.composite_score is not None]
    return [
        figure.model_copy(
            update={
                "composite_rank": (
                    None
                    if figure.composite_score is None
                    else 1
                    + sum(
                        1
                        for symbol, score in scores
                        if score >= figure.composite_score and symbol != figure.symbol
                    )
                )
            }
        )
        for figure in held
    ]


def with_listing_facts(
    candidates: list[Facts],
    earnings: Iterable[EarningsEvent] | None,
    sp500: Collection[str] | None,
) -> list[Facts]:
    """``candidates`` with each one's next earnings report among ``earnings`` and whether
    the S&P 500 holds it; either is left null when its source is ``None``."""
    next_report: dict[str, date] = {}
    for event in earnings or []:
        known = next_report.get(event.symbol)
        if known is None or event.date < known:
            next_report[event.symbol] = event.date
    return [
        candidate.model_copy(
            update={
                "next_earnings": next_report.get(candidate.symbol),
                "sp500": None if sp500 is None else candidate.symbol in sp500,
            }
        )
        for candidate in candidates
    ]


EVENTS_SHORTLIST: int = 60
"""Candidates whose own news, filings, and signals are wanted: one Finnhub request for the
news and one keyless EDGAR request each, cached and shared with the stock page, and three
Finnhub requests for the signals; :func:`app.api.v1.endpoints.picks.plan_requests` cuts
the list to what fits the time the person will wait."""


def likeliest_stocks(
    candidates: Sequence[PickCandidate], first: Collection[str] = ()
) -> list[PickCandidate]:
    """Every stock among ``candidates``, in the order their own data is fetched: those in
    ``first`` (the tickers the person added, which no lens ranks), then the likeliest to
    be picked, those that led on the most measures, then the largest. ETFs are left out,
    since their news is the market's and they have no analysts or insiders."""
    stocks = [candidate for candidate in candidates if candidate.asset_type == "stock"]
    # The first pass over the whole screener, when one was made, ranked them on every
    # figure for the profile, which says more than how many single measures each led.
    return sorted(
        stocks,
        key=lambda c: (
            c.symbol not in first,
            c.first_pass_rank is None,
            c.first_pass_rank or 0,
            -len(c.lenses),
            -(c.market_cap or 0.0),
            c.symbol,
        ),
    )


def events_shortlist(
    candidates: Sequence[PickCandidate],
    count: int = EVENTS_SHORTLIST,
    first: Collection[str] = (),
    most: int = MAX_CANDIDATE_EVENTS,
) -> list[PickCandidate]:
    """The stocks whose news is worth fetching: the first of :func:`likeliest_stocks`, at
    most ``most``."""
    return likeliest_stocks(candidates, first)[: min(count, most)]


HEADLINES_PER_CANDIDATE: int = 20
"""Most headlines given for one candidate or holding."""

FEWEST_HEADLINES: int = 6
"""Fewest headlines given for each one whose news was fetched, however many there are."""

HEADLINE_BUDGET: int = 480
"""Company headlines given to Claude in all, shared evenly among the stocks whose news was
fetched: 10 holdings get 20 each, 30 picks candidates 16, 40 holdings 12, 60 picks
candidates 8, and 100 holdings 6. The articles are already fetched (one request per
company, or one shared feed), so a larger share costs tokens, about 70 a headline, not
requests."""


def headlines_each(stocks: int) -> int:
    """Headlines each of ``stocks`` gets: an even share of :data:`HEADLINE_BUDGET`, from
    :data:`FEWEST_HEADLINES` to :data:`HEADLINES_PER_CANDIDATE`."""
    if stocks <= 0:
        return HEADLINES_PER_CANDIDATE
    return max(FEWEST_HEADLINES, min(HEADLINES_PER_CANDIDATE, HEADLINE_BUDGET // stocks))


CANDIDATE_SUMMARY_CHARS: int = 200
"""Length a candidate headline's summary is cut to."""

FILINGS_PER_CANDIDATE: int = 8
"""Most SEC filings given for one candidate."""

QUIET_FORMS: tuple[str, ...] = ("424B", "FWP", "SC 13G", "13F", "S-8", "11-K", "CORRESP", "UPLOAD")
"""Forms that seldom bear on a pick, such as a prospectus supplement or a passive holder's
notice, left out to keep the list short."""


def _cut(text: str | None) -> str | None:
    if text is None or len(text) <= CANDIDATE_SUMMARY_CHARS:
        return text
    return text[:CANDIDATE_SUMMARY_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


def candidate_events(
    symbol: str,
    articles: list[NewsArticle] | None,
    filings: list[SecFiling] | None,
    now: datetime,
    headlines_kept: int = HEADLINES_PER_CANDIDATE,
    name: str | None = None,
    focus: NewsFocus | None = None,
) -> CandidateEvents:
    """One candidate's news, its headlines that matter most first chosen then shown
    newest first, and its filings, without the forms in :data:`QUIET_FORMS`. ``None``
    means the source could not be read. ``name`` is the company's, which tells articles
    about it from those that only mention it, and ``focus`` weighs the headlines for the
    holding period (:func:`app.stats.evidence.news_focus`)."""
    headlines: list[NewsHeadline] = []
    company = company_names(symbol, name)
    if articles is not None:
        # Market research ads and another company's stories are no news of this one.
        articles, company = company_articles(articles, company)
    own = (
        None
        if articles is None
        else sum(company_focus(a, company) >= ABOUT_COMPANY for a in articles)
    )
    if articles:
        ranked = sorted(
            articles,
            key=lambda article: company_headline_importance(article, company, now, focus),
            reverse=True,
        )
        # The most important good and bad stories are kept even when they rank lower.
        labels = [article_label(article) for article in ranked]
        positions = balance_sentiment(labels, headlines_kept)
        # What is read is chosen by rank: one article an event, before any second.
        scored = events_first([ranked[position] for position in positions], company)
        headlines = [
            NewsHeadline(
                published_at=article.published_at,
                source=article.source,
                headline=article.headline,
                summary=_cut(article.summary),
                sentiment=article_label(article),
            ).linked(article.url, rank)
            for rank, article in sorted(
                enumerate(scored), key=lambda item: item[1].published_at, reverse=True
            )
        ]
    kept = [
        CandidateFiling(form=filing.form, filed=filing.filed, items=filing.items)
        for filing in filings or []
        if not filing.form.upper().startswith(QUIET_FORMS)
    ][:FILINGS_PER_CANDIDATE]
    return CandidateEvents(
        symbol=symbol,
        news_articles=own,
        headlines=headlines,
        filings=kept,
    )


def screener_facts(stock: ScreenedStock) -> ScreenerFacts:
    """What Claude is given of a security the screener holds, before its sector ranks,
    earnings date, and index membership are added."""
    return ScreenerFacts(**stock.model_dump(include=set(ScreenerFacts.model_fields)))


BUY_CHANGE_MONTHS: int = 3
"""Months back the change in analysts' buy share is measured from."""


def signal_facts(
    recommendations: list[RecommendationMonth] | None,
    surprises: list[EarningsSurprise] | None,
    trades: list[InsiderTrade] | None,
) -> dict[str, float | int | None]:
    """The signal columns of one stock (:data:`app.ai.picks.SIGNAL_COLUMNS`) from its
    analysts' rating counts (newest first), earnings surprises (newest first), and open-market
    insider trades; a part passed as ``None`` could not be fetched and stays empty."""
    facts: dict[str, float | int | None] = {}
    if recommendations:
        latest = recommendations[0]

        def buy_share(month: RecommendationMonth) -> float | None:
            total = month.strong_buy + month.buy + month.hold + month.sell + month.strong_sell
            return None if total == 0 else (month.strong_buy + month.buy) / total

        facts["analyst_buy"] = latest.strong_buy + latest.buy
        facts["analyst_hold"] = latest.hold
        facts["analyst_sell"] = latest.sell + latest.strong_sell
        if len(recommendations) > BUY_CHANGE_MONTHS:
            now, before = buy_share(latest), buy_share(recommendations[BUY_CHANGE_MONTHS])
            if now is not None and before is not None:
                facts["analyst_buy_change"] = round(now - before, 4)
    if surprises:
        facts["eps_surprise"] = surprises[0].surprise_percent
        recent = [q for q in surprises[:4] if q.surprise is not None]
        if recent:
            facts["eps_beats"] = sum(1 for q in recent if (q.surprise or 0.0) > 0)
    if trades is not None:
        bought = [trade for trade in trades if trade.code == "P"]
        sold = [trade for trade in trades if trade.code == "S"]
        facts["insider_net_value"] = round(sum(trade.value or 0.0 for trade in [*bought, *sold]), 2)
        # Purchases have predicted returns where sales, mostly for taxes or diversifying,
        # have not, so they are shown apart, with how many insiders bought.
        facts["insider_buy_value"] = round(sum(abs(trade.value or 0.0) for trade in bought), 2)
        facts["insider_sell_value"] = round(sum(abs(trade.value or 0.0) for trade in sold), 2)
        facts["insider_buyers"] = len({trade.name.strip().lower() for trade in bought})
    return facts


def with_signal_facts(
    rows: Sequence[Facts], signals: dict[str, dict[str, float | int | None]]
) -> list[Facts]:
    """``rows`` with each one's signal columns filled from ``signals``, by symbol."""
    return [
        row.model_copy(update=signals[row.symbol]) if row.symbol in signals else row for row in rows
    ]


def with_months(rows: Sequence[Facts], months: Mapping[str, Mapping[str, float]]) -> list[Facts]:
    """``rows`` with the figures of ``months`` where they have none of their own."""
    return [
        row.model_copy(
            update={
                name: value
                for name, value in months.get(row.symbol, {}).items()
                if getattr(row, name) is None
            }
        )
        for row in rows
    ]


def taking_turns(ranked: Sequence[Sequence[str]]) -> list[str]:
    """The symbols of several ranked lists, each list's first, then each one's second, and
    so on, each symbol once: so when only the first few get their own news, every account
    reviewed together gets its largest holdings covered, not just the largest account."""
    order: list[str] = []
    seen: set[str] = set()
    for turn in range(max((len(symbols) for symbols in ranked), default=0)):
        for symbols in ranked:
            if turn < len(symbols) and symbols[turn] not in seen:
                seen.add(symbols[turn])
                order.append(symbols[turn])
    return order
