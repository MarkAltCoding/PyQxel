"""Screening metrics for one stock: liquidity, momentum, risk, valuation, and factor betas.

Every metric is computed from data the refresh job has already downloaded, so the whole
universe can be scored without further requests.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from app.models.factors import FactorName
from app.models.fundamentals import Financials, FlowItem
from app.models.screener import ProviderScreenMetrics, ScreenMetrics
from app.stats.factors import fit_factor_model
from app.stats.quality import quality_metrics
from app.stats.valuation import is_current, value_company
from app.stats.volatility import InsufficientDataError

MONTH_DAYS: int = 21
QUARTER_DAYS: int = 63
HALF_YEAR_DAYS: int = 126
YEAR_DAYS: int = 252
"""Trading days in a month, a quarter, half a year, and a year."""

DOLLAR_VOLUME_DAYS: int = 63
"""Trading days the average dollar volume covers: about three months."""


BETA_FIELDS: dict[FactorName, str] = {
    "Mkt-RF": "beta_market",
    "SMB": "beta_size",
    "HML": "beta_value",
    "Mom": "beta_momentum",
}
"""The Carhart factors and the metric holding each beta."""


@dataclass(frozen=True)
class Liquidity:
    """A stock's latest price and how much of it trades."""

    price: float
    avg_dollar_volume: float


def liquidity(prices: pd.DataFrame) -> Liquidity | None:
    """The latest close and average dollar volume of ``Close`` and ``Volume`` columns."""
    closes = prices["Close"].dropna()
    if closes.empty:
        return None
    recent = prices.tail(DOLLAR_VOLUME_DAYS)
    dollar_volume = float((recent["Close"] * recent["Volume"]).mean())
    if not math.isfinite(dollar_volume):
        return None
    return Liquidity(price=float(closes.iloc[-1]), avg_dollar_volume=dollar_volume)


def _return(closes: pd.Series, start_days_ago: int, end_days_ago: int = 0) -> float | None:
    """Return from ``start_days_ago`` to ``end_days_ago`` trading days before the last close."""
    if len(closes) <= start_days_ago:
        return None
    start = float(closes.iloc[-1 - start_days_ago])
    end = float(closes.iloc[-1 - end_days_ago])
    return end / start - 1.0 if start > 0 else None


STALE_CLOSES: timedelta = timedelta(days=5)
"""How far before the screener's date a price history may end and still give its month."""

WEEK_DAYS: int = 5
"""Trading days in a week."""


def price_metrics(closes: pd.Series) -> dict[str, float | None]:
    """Returns, momentum, nearness to the year's high, volatility, drawdown, and the
    largest recent one-day gain of daily ``closes``, oldest first."""
    year = closes.tail(YEAR_DAYS + 1)
    returns = year.pct_change().dropna()
    volatility = float(returns.std(ddof=1) * math.sqrt(YEAR_DAYS)) if len(returns) > 20 else None
    drawdown = float((year / year.cummax() - 1.0).min()) if len(year) > 1 else None
    high = float(closes.tail(YEAR_DAYS).max()) if len(closes) >= YEAR_DAYS else None
    month = returns.tail(MONTH_DAYS)
    return {
        "return_1w": _return(closes, WEEK_DAYS),
        "return_1m": _return(closes, MONTH_DAYS),
        "return_3m": _return(closes, QUARTER_DAYS),
        "return_6m": _return(closes, HALF_YEAR_DAYS),
        "momentum_12_1": _return(closes, YEAR_DAYS, MONTH_DAYS),
        "high_52w_ratio": _near_high(float(closes.iloc[-1]), high) if len(closes) else None,
        "volatility": volatility,
        "max_drawdown": None if drawdown is None else min(drawdown, 0.0),
        "max_daily_return_1m": float(month.max()) if len(month) >= MONTH_DAYS else None,
    }


def month_figures(closes: pd.Series, as_of: date | None) -> dict[str, float]:
    """The last month's figures a provider without price history cannot give
    (``return_1m`` and ``max_daily_return_1m``), from daily ``closes`` indexed by date,
    oldest first, up to ``as_of``, the day the screener's other figures are from; empty
    when the closes stop more than a few days before it, or are too few."""
    found = closes.dropna()
    if as_of is not None:
        found = found[found.index <= pd.Timestamp(as_of)]
        if found.empty or pd.Timestamp(found.index[-1]).date() < as_of - STALE_CLOSES:
            return {}
    figures = price_metrics(found) if len(found) else {}
    return {
        name: value
        for name in ("return_1m", "max_daily_return_1m")
        if (value := _finite(figures.get(name))) is not None
    }


def _near_high(price: float | None, high: float | None) -> float | None:
    """``price`` over the year's ``high``, at most 1 (a price above a stale high is at it);
    ``None`` when either is unknown or not positive."""
    if price is None or high is None or price <= 0 or high <= 0:
        return None
    return min(price / high, 1.0)


def _provider_history(provider: ProviderScreenMetrics, price: float) -> dict[str, float | None]:
    """What a provider's figures give in place of a price history: its 52-week return for
    12-1 momentum (which also counts the latest month), its three-month volatility for the
    year's, its beta for the market beta, its 5-day return, the price over its 52-week
    high (an intraday high, so a little lower than over the highest close), and the fall
    from that high to the 52-week low where the low came after it, the year's deepest.
    A one-month return has no stand-in: the provider's month-to-date return is another
    window."""
    return {
        "momentum_12_1": provider.return_52w,
        "volatility": provider.volatility_3m,
        "beta_market": provider.beta,
        "return_1w": provider.return_1w,
        "high_52w_ratio": _near_high(price, provider.week_52_high),
        "max_drawdown": provider.drawdown_52w,
    }


def factor_betas(closes: pd.Series, factors: pd.DataFrame) -> dict[str, float | None]:
    """Carhart betas and R-squared over the last year; null when too few days overlap."""
    empty: dict[str, float | None] = {field: None for field in BETA_FIELDS.values()}
    try:
        fit = fit_factor_model(closes.tail(YEAR_DAYS + 1), factors, "carhart4")
    except InsufficientDataError:
        return empty | {"factor_r_squared": None}
    betas: dict[str, float | None] = {
        BETA_FIELDS[exposure.factor]: exposure.estimate for exposure in fit.exposures
    }
    return empty | betas | {"factor_r_squared": fit.r_squared}


def _ttm_growth(item: FlowItem | None) -> float | None:
    """Year-on-year growth of an item's TTM figure."""
    return None if item is None else item.ttm_growth


QUALITY_FIELDS: tuple[str, ...] = (
    "eps_5y_avg",
    "pe_5y_avg",
    "earnings_variability",
    "roic",
    "net_debt_to_ebitda",
    "piotroski_f_score",
)
"""The quality and steadiness figures, from the SEC financials alone (:mod:`app.stats.quality`)."""


def fundamental_metrics(
    financials: Financials | None,
    price: float,
    market_cap: float,
    today: date,
    exchange_rates: dict[str, float] | None = None,
) -> dict[str, float | None]:
    """Valuation, margins, returns, and growth from ``financials`` at ``market_cap``.

    ``exchange_rates`` gives US dollars per unit of each currency statements may be in;
    without a rate for theirs, the multiples comparing them with market cap are null.
    """
    fields = [
        "pe_ratio",
        "price_to_sales",
        "ev_to_ebitda",
        "fcf_yield",
        "gross_margin",
        "operating_margin",
        "net_margin",
        "return_on_equity",
    ]
    empty: dict[str, float | None] = {field: None for field in fields}
    empty |= {"revenue_growth": None, "earnings_growth": None}
    empty |= {field: None for field in QUALITY_FIELDS}
    if financials is None or not is_current(financials, today):
        return empty
    rate = (exchange_rates or {}).get(financials.currency)
    valuation = value_company(financials, price, market_cap, "USD", rate)
    ratios: dict[str, float | None] = (
        empty if valuation is None else {field: getattr(valuation, field) for field in fields}
    )
    dollars = 1.0 if financials.currency.upper() == "USD" else rate
    return (
        ratios
        | {
            "revenue_growth": _ttm_growth(financials.revenue),
            "earnings_growth": _ttm_growth(financials.net_income),
        }
        | quality_metrics(financials, market_cap, dollars)
    )


def _finite(value: float | None) -> float | None:
    """``value``, or ``None`` when it is NaN or infinite."""
    return value if value is not None and math.isfinite(value) else None


def screen_metrics(
    prices: pd.DataFrame,
    market_cap: float,
    financials: Financials | None,
    factors: pd.DataFrame | None,
    today: date,
    exchange_rates: dict[str, float] | None = None,
) -> ScreenMetrics | None:
    """Every screening metric of one stock, or ``None`` without a usable price history.

    Args:
        prices: Daily adjusted ``Close`` and ``Volume``, oldest first, covering at least
            the last year for momentum and betas.
        market_cap: Market capitalization in US dollars.
        financials: The company's normalized financials, if any.
        factors: Daily Carhart factor returns with ``RF``; betas are null without them.
        today: The refresh date, for judging whether the financials are current.
        exchange_rates: US dollars per unit of each currency the financials may be in.
    """
    trading = liquidity(prices)
    if trading is None:
        return None
    closes = prices["Close"].dropna()
    metrics: dict[str, float | None] = price_metrics(closes)
    metrics |= fundamental_metrics(financials, trading.price, market_cap, today, exchange_rates)
    if factors is not None:
        metrics |= factor_betas(closes, factors)
    return ScreenMetrics(
        price=trading.price,
        market_cap=market_cap,
        avg_dollar_volume=trading.avg_dollar_volume,
        **{name: _finite(value) for name, value in metrics.items()},
    )


PROVIDER_FIELDS: tuple[str, ...] = (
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
    "return_3m",
    "return_6m",
)
"""Metrics a provider's basic financials report, used where the SEC's financials give none."""

SEC_LEFT_BLANK: tuple[str, ...] = ("ev_to_ebitda", "fcf_yield")
"""Metrics a company's SEC financials, once they value it, leave empty on purpose, which a
provider's figure must not fill: the company reports no operating income, depreciation,
or capital expenditure, as banks and insurers do not, and for them EBITDA and free cash
flow mean nothing. Finnhub's figures for banks fill them anyway, giving JPMorgan a free cash flow
yield of 18%."""


def forward_metrics(forward_pe: float | None, price: float) -> dict[str, float | None]:
    """The forward P/E and the forward EPS it implies at ``price``, both null without a
    positive forward P/E (no estimate, or an expected loss)."""
    if forward_pe is None or not math.isfinite(forward_pe) or forward_pe <= 0:
        return {"forward_pe": None, "forward_eps": None}
    return {"forward_pe": forward_pe, "forward_eps": price / forward_pe}


def user_screen_metrics(
    provider: ProviderScreenMetrics,
    prices: pd.DataFrame | None,
    shares_outstanding: float | None,
    financials: Financials | None,
    factors: pd.DataFrame | None,
    today: date,
    exchange_rates: dict[str, float] | None = None,
) -> ScreenMetrics | None:
    """One stock's metrics in a user's own universe, from three sources in turn.

    1. The SEC financials, when current, come first for valuation, margins, and growth,
       valued at the provider's market cap: they are public and keyless, and computed
       the same way as the shared universe's. Finnhub's figures for banks are wrong
       (JPMorgan's revenue "grew" 109% in a year it grew 13%).
    2. The provider's metrics (Finnhub's free basic financials) give the market cap and
       three- and six-month returns, and fill what the SEC left out, except for the metrics in
       :data:`SEC_LEFT_BLANK`. A company without current SEC financials, as a foreign
       one filing only abroad, takes all of them from the provider.
    3. Price history, when the user's keys could fetch it, gives the price-history
       columns (returns, momentum, volatility, drawdown, factor betas), the price and the
       dollar volume, computed as for the shared universe.

    Without price history, the provider's figures stand in for what daily prices give
    (:func:`_provider_history`); the 1-month return, drawdown, largest daily gain, and
    the other betas stay empty. The price is the provider's quote, else the market cap over
    the SEC's shares outstanding, and the dollar volume its average volume at that price,
    so the stock is left out when neither price nor volume is known.

    Returns:
        The metrics, or ``None`` when the stock lacks a market cap, price, or volume.
    """
    market_cap = provider.market_cap
    if market_cap is None or market_cap <= 0:
        return None
    trading = None if prices is None else liquidity(prices)
    history: dict[str, float | None] = {}
    if trading is not None and prices is not None:
        price, dollar_volume = trading.price, trading.avg_dollar_volume
        closes = prices["Close"].dropna()
        history = price_metrics(closes)
        if factors is not None:
            history |= factor_betas(closes, factors)
    else:
        price_or_none = provider.price or (
            market_cap / shares_outstanding if shares_outstanding else None
        )
        if not price_or_none or provider.average_volume is None:
            return None
        price = price_or_none
        dollar_volume = provider.average_volume * price
        history = _provider_history(provider, price)
    sec = fundamental_metrics(financials, price, market_cap, today, exchange_rates)
    sec_valued = sec["pe_ratio"] is not None or sec["price_to_sales"] is not None
    metrics: dict[str, float | None] = dict(sec)
    for field in PROVIDER_FIELDS:
        if metrics.get(field) is None and not (sec_valued and field in SEC_LEFT_BLANK):
            metrics[field] = getattr(provider, field)
    for field, value in history.items():
        if value is not None or field not in metrics:
            metrics[field] = value
    metrics |= forward_metrics(provider.forward_pe, price)
    return ScreenMetrics(
        price=price,
        market_cap=market_cap,
        avg_dollar_volume=dollar_volume,
        **{name: _finite(value) for name, value in metrics.items()},
    )


def etf_screen_metrics(
    provider: ProviderScreenMetrics,
    prices: pd.DataFrame | None,
    factors: pd.DataFrame | None,
) -> ScreenMetrics | None:
    """An ETF's metrics in a user's own universe: those of its price alone, since a fund
    has no market cap, valuation, margins, or growth of its own.

    Price history, when the user's keys could fetch it, gives the price, dollar volume, and
    price-history columns, as for a stock. Without it, the provider's quote gives the
    price and its figures stand in as they do for a stock (see
    :func:`user_screen_metrics`).

    Returns:
        The metrics, with every company figure null, or ``None`` when the price or volume
        is unknown.
    """
    trading = None if prices is None else liquidity(prices)
    history: dict[str, float | None]
    if trading is not None and prices is not None:
        price, dollar_volume = trading.price, trading.avg_dollar_volume
        closes = prices["Close"].dropna()
        history = price_metrics(closes)
        if factors is not None:
            history |= factor_betas(closes, factors)
    else:
        if not provider.price or provider.average_volume is None:
            return None
        price = provider.price
        dollar_volume = provider.average_volume * price
        history = _provider_history(provider, price)
    for name in ("return_3m", "return_6m"):
        if history.get(name) is None:
            history[name] = getattr(provider, name)
    return ScreenMetrics(
        price=price,
        market_cap=None,
        avg_dollar_volume=dollar_volume,
        **{name: _finite(value) for name, value in history.items()},
    )


def market_cap_ranks(
    market_caps: Mapping[str, float], companies: Mapping[str, int | None] | None = None
) -> dict[str, int]:
    """Rank symbols by market cap, largest first, from 1.

    The share classes of one company, those with the same CIK in ``companies``, share
    the rank of its largest class and count once, so Alphabet's GOOGL and GOOG are both
    4th and the next company is 5th. A symbol without a CIK is a company of its own.
    """
    companies = companies or {}
    largest: dict[int | str, float] = {}
    for symbol, value in market_caps.items():
        cik = companies.get(symbol)
        key: int | str = symbol if cik is None else cik
        largest[key] = max(largest.get(key, value), value)
    order = sorted(largest, key=lambda key: -largest[key])
    company_ranks = {key: rank + 1 for rank, key in enumerate(order)}
    return {
        symbol: company_ranks[symbol if (cik := companies.get(symbol)) is None else cik]
        for symbol in market_caps
    }
