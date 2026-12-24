"""A company's key metrics (valuation, margins, returns, growth, dividends, and the
52-week range) from Finnhub and, where it cannot give them, the user's other keys.

Finnhub's free basic financials come first (:func:`app.data.finnhub.fetch_company_metrics`),
with its peers. Without a Finnhub key, or when its plan refuses the company, the metrics
come from:

- Financial Modeling Prep's ``key-metrics-ttm`` and ``ratios-ttm``, which its free plan
  answers for its sample of large companies (tested December 9, 2026) and a paid plan for
  every company;
- EODHD's fundamentals (``Highlights``, ``Valuation``, and ``Technicals``), a paid plan's;
- Alpha Vantage's company overview, a paid plan's.

None of them lists peers, so ``peers`` is empty: the peer table takes FMP's own list and the
screener's. A plan's refusal is remembered for the key for a day, so a free key spends at
most one request a day finding out. The paid plans' answers are written from each
provider's documentation and untested against paid keys.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

import httpx2

from app.data import finnhub
from app.data.fetcher import (
    ask_order,
    DataFetchError,
    ProviderLimitError,
    ProviderNotConfiguredError,
    ProviderPlanError,
    SymbolNotFoundError,
    alpha_vantage_get,
    alpha_vantage_key,
    alpha_vantage_number,
    alpha_vantage_symbol,
    eodhd_key,
    eodhd_symbol,
    finnhub_key,
    fmp_key,
    symbol_kind,
)
from app.data.foreign import foreign_currencies
from app.data.kept import eodhd_json, fmp_json
from app.models.metrics import CompanyMetrics, KeyMetrics, MetricsProvider

logger = logging.getLogger(__name__)

METRICS_TTL_SECONDS: float = 6 * 60 * 60
"""How long another key's metrics are reused, as Finnhub's are."""
METRICS_PROVIDERS: tuple[MetricsProvider, ...] = ("finnhub", "fmp", "eodhd", "alpha_vantage")
"""The providers that give key metrics, in the order they are asked on free plans. Finnhub
stays first on any: its answer has the most figures, and the company's peers."""


def _number(value: object) -> float | None:
    """``value`` as a float, reading the providers' strings (``"None"``, ``"-"``)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return alpha_vantage_number(value)


def _positive(value: object) -> float | None:
    number = _number(value)
    return number if number is not None and number > 0 else None


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _first_row(payload: Any) -> dict[str, Any]:
    rows = payload if isinstance(payload, list) else [payload]
    return next((row for row in rows if isinstance(row, dict)), {})


def fmp_metrics(metrics_payload: Any, ratios_payload: Any) -> KeyMetrics:
    """Key metrics from FMP's ``key-metrics-ttm`` and ``ratios-ttm`` answers, whose rates
    are decimals already."""
    m, r = _first_row(metrics_payload), _first_row(ratios_payload)
    return KeyMetrics(
        market_cap=_positive(m.get("marketCap")),
        enterprise_value=_positive(m.get("enterpriseValueTTM")),
        pe_ttm=_positive(r.get("priceToEarningsRatioTTM")),
        peg_ttm=_number(r.get("priceToEarningsGrowthRatioTTM")),
        ps_ttm=_positive(r.get("priceToSalesRatioTTM")),
        pb=_positive(r.get("priceToBookRatioTTM")),
        ev_ebitda_ttm=_number(m.get("evToEBITDATTM")),
        ev_revenue_ttm=_positive(m.get("evToSalesTTM")),
        price_to_fcf_ttm=_number(r.get("priceToFreeCashFlowRatioTTM")),
        dividend_yield=_number(r.get("dividendYieldTTM")),
        dividend_per_share_ttm=_number(r.get("dividendPerShareTTM")),
        payout_ratio_ttm=_number(r.get("dividendPayoutRatioTTM")),
        gross_margin_ttm=_number(r.get("grossProfitMarginTTM")),
        operating_margin_ttm=_number(r.get("operatingProfitMarginTTM")),
        net_margin_ttm=_number(r.get("netProfitMarginTTM")),
        roe_ttm=_number(m.get("returnOnEquityTTM")),
        roa_ttm=_number(m.get("returnOnAssetsTTM")),
        roi_ttm=_number(m.get("returnOnInvestedCapitalTTM")),
        eps_ttm=_number(r.get("netIncomePerShareTTM")),
        book_value_per_share=_number(r.get("bookValuePerShareTTM")),
        current_ratio=_positive(r.get("currentRatioTTM")),
        quick_ratio=_positive(r.get("quickRatioTTM")),
        debt_to_equity=_number(r.get("debtToEquityRatioTTM")),
        # FMP answers 0 for a company that reports no interest expense (Apple), which
        # would read as a company that cannot pay its interest.
        interest_coverage_ttm=_number(r.get("interestCoverageRatioTTM")) or None,
    )


def eodhd_metrics(payload: Any) -> KeyMetrics:
    """Key metrics from EODHD's fundamentals filtered to ``Highlights``, ``Valuation``, and
    ``Technicals``, whose rates are decimals (a dividend yield of 0.0045 is 0.45%)."""
    data = payload if isinstance(payload, dict) else {}
    h, v, t = (data.get(name) or {} for name in ("Highlights", "Valuation", "Technicals"))
    h, v, t = (part if isinstance(part, dict) else {} for part in (h, v, t))
    return KeyMetrics(
        week_52_high=_positive(t.get("52WeekHigh")),
        week_52_low=_positive(t.get("52WeekLow")),
        beta=_number(t.get("Beta")),
        market_cap=_positive(h.get("MarketCapitalization")),
        enterprise_value=_positive(v.get("EnterpriseValue")),
        pe_ttm=_positive(v.get("TrailingPE") or h.get("PERatio")),
        forward_pe=_positive(v.get("ForwardPE")),
        peg_ttm=_number(h.get("PEGRatio")),
        ps_ttm=_positive(v.get("PriceSalesTTM")),
        pb=_positive(v.get("PriceBookMRQ")),
        ev_ebitda_ttm=_number(v.get("EnterpriseValueEbitda")),
        ev_revenue_ttm=_positive(v.get("EnterpriseValueRevenue")),
        dividend_yield=_number(h.get("DividendYield")),
        dividend_per_share_ttm=_number(h.get("DividendShare")),
        operating_margin_ttm=_number(h.get("OperatingMarginTTM")),
        net_margin_ttm=_number(h.get("ProfitMargin")),
        roe_ttm=_number(h.get("ReturnOnEquityTTM")),
        roa_ttm=_number(h.get("ReturnOnAssetsTTM")),
        revenue_growth_ttm=_number(h.get("QuarterlyRevenueGrowthYOY")),
        eps_growth_ttm=_number(h.get("QuarterlyEarningsGrowthYOY")),
        eps_ttm=_number(h.get("EarningsShare")),
        book_value_per_share=_number(h.get("BookValue")),
    )


def alpha_vantage_metrics(overview: dict[str, Any]) -> KeyMetrics:
    """Key metrics from Alpha Vantage's company overview, whose rates are decimals."""
    return KeyMetrics(
        week_52_high=_positive(overview.get("52WeekHigh")),
        week_52_low=_positive(overview.get("52WeekLow")),
        beta=_number(overview.get("Beta")),
        market_cap=_positive(overview.get("MarketCapitalization")),
        pe_ttm=_positive(overview.get("TrailingPE") or overview.get("PERatio")),
        forward_pe=_positive(overview.get("ForwardPE")),
        peg_ttm=_number(overview.get("PEGRatio")),
        ps_ttm=_positive(overview.get("PriceToSalesRatioTTM")),
        pb=_positive(overview.get("PriceToBookRatio")),
        ev_ebitda_ttm=_number(overview.get("EVToEBITDA")),
        ev_revenue_ttm=_positive(overview.get("EVToRevenue")),
        dividend_yield=_number(overview.get("DividendYield")),
        dividend_per_share_ttm=_number(overview.get("DividendPerShare")),
        operating_margin_ttm=_number(overview.get("OperatingMarginTTM")),
        net_margin_ttm=_number(overview.get("ProfitMargin")),
        roe_ttm=_number(overview.get("ReturnOnEquityTTM")),
        roa_ttm=_number(overview.get("ReturnOnAssetsTTM")),
        revenue_growth_ttm=_number(overview.get("QuarterlyRevenueGrowthYOY")),
        eps_growth_ttm=_number(overview.get("QuarterlyEarningsGrowthYOY")),
        eps_ttm=_number(overview.get("EPS")),
        book_value_per_share=_number(overview.get("BookValue")),
    )


async def _fmp(symbol: str, api_key: str) -> KeyMetrics:
    params = {"symbol": symbol.replace("-", ".")}
    metrics, ratios = await asyncio.gather(
        fmp_json("key-metrics-ttm", params, api_key, METRICS_TTL_SECONDS),
        fmp_json("ratios-ttm", params, api_key, METRICS_TTL_SECONDS),
    )
    found = fmp_metrics(metrics, ratios)
    if (await foreign_currencies([symbol])).get(symbol) not in (None, "USD"):
        # FMP reads a foreign company's statements in the currency it reports in.
        found = found.model_copy(
            update=dict.fromkeys((*finnhub.HOME_SHARE_FIELDS, "enterprise_value"))
        )
    return found


async def _eodhd(symbol: str, api_key: str) -> KeyMetrics:
    payload = await eodhd_json(
        f"fundamentals/{eodhd_symbol(symbol)}",
        {"filter": "Highlights,Valuation,Technicals"},
        api_key,
        METRICS_TTL_SECONDS,
    )
    return eodhd_metrics(payload)


async def _alpha_vantage(symbol: str, api_key: str) -> KeyMetrics:
    overview = await alpha_vantage_get(
        "OVERVIEW", {"symbol": alpha_vantage_symbol(symbol)}, api_key
    )
    return alpha_vantage_metrics(overview)


def _stand_ins(symbol: str) -> list[tuple[MetricsProvider, Callable[[], Awaitable[KeyMetrics]]]]:
    """The user's other keys that may give ``symbol``'s metrics, in order: FMP and Alpha
    Vantage list US companies only, EODHD every exchange it covers."""
    us = symbol_kind(symbol) == "us"
    fmp, eodhd, av = fmp_key(), eodhd_key(), alpha_vantage_key()
    found: list[tuple[MetricsProvider, Callable[[], Awaitable[KeyMetrics]]]] = []
    if fmp is not None and us:
        found.append(("fmp", lambda: _fmp(symbol, fmp)))
    if eodhd is not None and symbol_kind(symbol) != "index":
        found.append(("eodhd", lambda: _eodhd(symbol, eodhd)))
    if av is not None and us:
        found.append(("alpha_vantage", lambda: _alpha_vantage(symbol, av)))
    return ask_order(found, "metrics")


async def fetch_company_metrics(
    symbol: str, client: httpx2.AsyncClient | None = None
) -> CompanyMetrics:
    """``symbol``'s key metrics: Finnhub's with its peers, else the first other key's.

    Raises:
        ProviderNotConfiguredError: If no key the user has gives metrics.
        ProviderPlanError: If no key's plan covers the company (Finnhub's refusal, which
            may name the company's US listing, when it was asked).
        SymbolNotFoundError: If no key has metrics for ``symbol``.
        ProviderLimitError: If a key that may have them has used up its requests for now.
        DataFetchError: If Finnhub fails and no other key stands in.
    """
    symbol = symbol.strip().upper()
    stand_ins = _stand_ins(symbol)
    first_error: DataFetchError | None = None
    limited: ProviderLimitError | None = None
    try:
        return await finnhub.fetch_company_metrics(symbol, client)
    except DataFetchError as exc:
        if not stand_ins:
            raise
        if not isinstance(exc, ProviderNotConfiguredError) or finnhub_key():
            first_error = exc
    for provider, fetch in stand_ins:
        try:
            metrics = await fetch()
        except ProviderNotConfiguredError, ProviderPlanError, SymbolNotFoundError:
            continue
        except DataFetchError as exc:
            if limited is None and isinstance(exc, ProviderLimitError):
                limited = exc
            logger.info(
                "Key metrics for %s from %s could not be fetched: %s", symbol, provider, exc
            )
            continue
        if metrics.model_dump(exclude_none=True):
            return CompanyMetrics(symbol=symbol, metrics=metrics, peers=[], source=provider)
    if first_error is not None:
        raise first_error
    if limited is not None:
        raise limited
    if symbol_kind(symbol) != "us":
        raise ProviderPlanError(f"Your keys' plans give no key metrics for {symbol}.")
    raise ProviderPlanError(
        f"Your keys' plans give no key metrics for {symbol}: a free Finnhub key gives them "
        "for any US company."
    )
