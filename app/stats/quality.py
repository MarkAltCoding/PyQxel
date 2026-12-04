"""Quality and steadiness figures from a company's financial statements, for the screener.

Each comes from the company's SEC filings (:class:`~app.models.fundamentals.Financials`),
so it is public data needing no key:

* Five years' average earnings per share, on today's share count, and the P/E on those
  average earnings: a fiscal year's EPS as first filed is not adjusted for later stock
  splits, so the average net income over today's shares stands in for it.
* How much earnings swing from year to year: the standard deviation of the last five
  fiscal years' net income over their average.
* Return on invested capital (ROIC): operating profit after tax over the debt and equity
  invested in the business, less its cash.
* Net debt to EBITDA: how many years of operating earnings would pay off the debt
  beyond the cash on hand.
* The Piotroski F-score: nine yes-or-no tests of profitability, debt and liquidity, and
  efficiency, each improving on the year before scoring a point.
"""

import math
import statistics
from collections.abc import Sequence
from datetime import date

from app.models.fundamentals import AnnualValue, BalanceItem, Financials, FlowItem

STATUTORY_TAX_RATE: float = 0.21
"""The US federal corporate tax rate, used for ROIC when the company's own effective rate
cannot be worked out or is outside :data:`TAX_RATE_RANGE`."""

TAX_RATE_RANGE: tuple[float, float] = (0.0, 0.5)
"""Effective tax rates taken as the company's own; one outside comes from a one-off."""

MIN_YEARS: int = 3
"""Fiscal years of net income needed for an average or a swing to mean anything."""

AVERAGE_YEARS: int = 5
"""Fiscal years averaged."""

MIN_F_SCORE_TESTS: int = 7
"""Of the F-score's nine tests, those that must be measurable for a score; one or two
that are not (a company that reports no gross profit) are scaled out."""

NO_DILUTION_SLACK: float = 1.005
"""Share count growth within this factor in a year counts as no new shares: stock awards
to employees add a little every year without the company raising money."""


def _years(item: FlowItem | None) -> list[AnnualValue]:
    """``item``'s fiscal years, oldest first."""
    return [] if item is None else item.fiscal_years


def _ttm(item: FlowItem | None) -> float | None:
    """``item``'s trailing-twelve-month figure."""
    return None if item is None else item.ttm


def _now(item: BalanceItem | None) -> float | None:
    """A balance sheet item's latest value."""
    return None if item is None else item.value


def _before(item: BalanceItem | None) -> float | None:
    """A balance sheet item's value about a year earlier."""
    return None if item is None else item.year_ago


def average_earnings(financials: Financials) -> float | None:
    """Average net income over the last :data:`AVERAGE_YEARS` fiscal years, in the
    statements' currency; null with fewer than :data:`MIN_YEARS`."""
    years = _years(financials.net_income)[-AVERAGE_YEARS:]
    if len(years) < MIN_YEARS:
        return None
    return statistics.fmean(year.value for year in years)


def average_eps(financials: Financials, exchange_rate: float | None) -> float | None:
    """Average net income over five fiscal years per share outstanding today, in US
    dollars at ``exchange_rate`` (dollars per unit of the statements' currency)."""
    average = average_earnings(financials)
    shares = _now(financials.shares_outstanding)
    if average is None or exchange_rate is None or not shares or shares <= 0:
        return None
    return average * exchange_rate / shares


def average_pe(
    financials: Financials, market_cap: float, exchange_rate: float | None
) -> float | None:
    """Market cap over five years' average net income; null when that average is a loss."""
    average = average_earnings(financials)
    if average is None or average <= 0 or exchange_rate is None or market_cap <= 0:
        return None
    return market_cap / (average * exchange_rate)


def earnings_variability(financials: Financials) -> float | None:
    """How much net income swings from year to year: the standard deviation of the last
    five fiscal years' over their average (0.2 = earnings typically 20% off their
    average). Null when the average is a loss or near nothing, where the ratio means
    nothing, or with fewer than :data:`MIN_YEARS` years."""
    values = [year.value for year in _years(financials.net_income)[-AVERAGE_YEARS:]]
    if len(values) < MIN_YEARS:
        return None
    mean = statistics.fmean(values)
    if mean <= 0:
        return None
    return statistics.pstdev(values) / mean


def _tax_rate(financials: Financials) -> float:
    """The company's effective tax rate over the last twelve months, else the statutory
    rate."""
    tax, income = _ttm(financials.income_tax), _ttm(financials.net_income)
    if tax is None or income is None or income + tax <= 0:
        return STATUTORY_TAX_RATE
    rate = tax / (income + tax)
    low, high = TAX_RATE_RANGE
    return rate if low <= rate <= high else STATUTORY_TAX_RATE


def _invested(debt: float | None, equity: float | None, cash: float | None) -> float | None:
    """Debt plus equity less cash: the capital the business itself uses."""
    if equity is None:
        return None
    return (debt or 0.0) + equity - (cash or 0.0)


def return_on_invested_capital(financials: Financials) -> float | None:
    """Operating income over the last twelve months after tax, over the average of the
    latest and year-earlier invested capital (debt plus equity less cash), or the latest
    alone. Null without operating income, as for banks and insurers, or when invested
    capital is zero or negative."""
    operating = _ttm(financials.operating_income)
    if operating is None:
        return None
    now = _invested(
        _now(financials.total_debt),
        _now(financials.stockholders_equity),
        _now(financials.cash),
    )
    if now is None or now <= 0:
        return None
    before = _invested(
        _before(financials.total_debt),
        _before(financials.stockholders_equity),
        _before(financials.cash),
    )
    capital = (now + before) / 2 if before is not None and before > 0 else now
    return operating * (1 - _tax_rate(financials)) / capital


def net_debt_to_ebitda(financials: Financials) -> float | None:
    """Debt less cash over EBITDA for the last twelve months; negative when cash exceeds
    debt. Null when EBITDA is zero or negative, or the debt is not reported in a
    recognized form."""
    ebitda = _ttm(financials.ebitda)
    debt = _now(financials.total_debt)
    if ebitda is None or ebitda <= 0 or debt is None:
        return None
    return (debt - (_now(financials.cash) or 0.0)) / ebitda


def _last_two(*items: FlowItem | None) -> list[tuple[float, ...]] | None:
    """The two latest fiscal years all of ``items`` report, oldest first, each as their
    values in order; ``None`` without two such years."""
    by_end = [{year.fiscal_year_end: year.value for year in _years(item)} for item in items]
    common: set[date] = set(by_end[0]).intersection(*by_end[1:]) if by_end else set()
    ends = sorted(common)[-2:]
    if len(ends) < 2:
        return None
    return [tuple(values[end] for values in by_end) for end in ends]


def _ratio(top: float | None, bottom: float | None) -> float | None:
    """``top`` over ``bottom``, when both are known and ``bottom`` is positive."""
    if top is None or bottom is None or bottom <= 0:
        return None
    return top / bottom


def _gt(a: float | None, b: float | None) -> bool | None:
    """Whether ``a`` exceeds ``b``; ``None`` when either is unknown."""
    if a is None or b is None or not (math.isfinite(a) and math.isfinite(b)):
        return None
    return a > b


def f_score_tests(financials: Financials) -> list[bool | None]:
    """The Piotroski F-score's nine tests, each ``True`` (a point), ``False``, or ``None``
    when it cannot be measured: profits, cash flow, a rising return on assets, cash flow
    above profits, falling leverage, a rising current ratio, no new shares, a rising
    gross margin, and rising asset turnover. Balance sheet items compare the latest with
    a year earlier; income items, the last two fiscal years."""
    assets, assets_before = _now(financials.total_assets), _before(financials.total_assets)
    income = _ttm(financials.net_income)
    cash_flow = _ttm(financials.operating_cash_flow)
    years = _last_two(financials.net_income)
    roa_now = _ratio(years[1][0], assets) if years else None
    roa_before = _ratio(years[0][0], assets_before) if years else None
    debt, debt_before = _now(financials.total_debt), _before(financials.total_debt)
    leverage_now = _ratio(debt, assets)
    leverage_before = _ratio(debt_before, assets_before)
    current_now = _ratio(_now(financials.current_assets), _now(financials.current_liabilities))
    current_before = _ratio(
        _before(financials.current_assets), _before(financials.current_liabilities)
    )
    shares, shares_before = (
        _now(financials.shares_outstanding),
        _before(financials.shares_outstanding),
    )
    margins = _last_two(financials.gross_profit, financials.revenue)
    sales = _last_two(financials.revenue)
    return [
        None if income is None else income > 0,
        None if cash_flow is None else cash_flow > 0,
        _gt(roa_now, roa_before),
        _gt(cash_flow, income),
        # Less debt for the assets than a year before; no debt either year counts too.
        (True if debt == 0 and debt_before == 0 else _gt(leverage_before, leverage_now)),
        _gt(current_now, current_before),
        (
            None
            if shares is None or shares_before is None or shares_before <= 0
            else shares <= shares_before * NO_DILUTION_SLACK
        ),
        _gt(*(_ratio(gross, revenue) for gross, revenue in reversed(margins))) if margins else None,
        _gt(_ratio(sales[1][0], assets), _ratio(sales[0][0], assets_before)) if sales else None,
    ]


def piotroski_f_score(financials: Financials) -> float | None:
    """The Piotroski F-score from 0 to 9, points for each of :func:`f_score_tests` passed.
    When one or two tests cannot be measured, the points are scaled to nine and rounded;
    with fewer than :data:`MIN_F_SCORE_TESTS` measurable, there is no score."""
    return f_score(f_score_tests(financials))


def f_score(tests: Sequence[bool | None]) -> float | None:
    """The score of ``tests``, as :func:`piotroski_f_score` gives it."""
    known = [test for test in tests if test is not None]
    if len(known) < MIN_F_SCORE_TESTS:
        return None
    return float(round(sum(known) * len(tests) / len(known)))


def quality_metrics(
    financials: Financials, market_cap: float | None, exchange_rate: float | None
) -> dict[str, float | None]:
    """Every figure of this module for the screener, by its column name."""
    return {
        "eps_5y_avg": average_eps(financials, exchange_rate),
        "pe_5y_avg": (
            None if market_cap is None else average_pe(financials, market_cap, exchange_rate)
        ),
        "earnings_variability": earnings_variability(financials),
        "roic": return_on_invested_capital(financials),
        "net_debt_to_ebitda": net_debt_to_ebitda(financials),
        "piotroski_f_score": piotroski_f_score(financials),
    }
