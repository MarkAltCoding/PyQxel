"""Analyst recommendations, earnings, insider trading, key metrics, peers, and symbol search
from Finnhub, on the user's own key.

Finnhub's free plan covers each of these for US companies, as checked against a free key
in October 2026: monthly analyst rating counts, the last four quarters' earnings
surprises, three months of the upcoming earnings calendar, insider transactions filed on
SEC Form 4 and the monthly insider sentiment built from them, basic financials (key
metrics), peers, and symbol search. It does not cover price history, price targets,
estimates, dividends, or international listings. They change at most daily, so answers are kept
for :data:`SIGNALS_TTL_SECONDS` in memory and in Redis, under the provider's name, and
only served to users who query Finnhub themselves.

Each part is fetched on its own, and one Finnhub cannot supply, such as a calendar a plan
does not cover, is left out with a notice rather than failing the rest.
"""

import asyncio
import json
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, TypeVar

import httpx2

from app.core.cache import cache_get, cache_set
from app.core.credentials import current_provider_keys
from app.data.exchange_rates import fetch_exchange_rate
from app.data.foreign import foreign_currencies
from app.data.fetcher import (
    FINNHUB_FREE_PER_MINUTE,
    finnhub_minute_limit,
    key_scope,
    finnhub_abroad_hint,
    EXCHANGE_NAMES,
    SUFFIX_CURRENCIES,
    DataFetchError,
    FinnhubRateLimitError,
    ProviderNotConfiguredError,
    ProviderPlanError,
    SymbolNotFoundError,
    finnhub_get,
    finnhub_key,
    finnhub_symbol,
    symbol_kind,
    symbol_suffix,
)
from app.models.metrics import CompanyMetrics, KeyMetrics
from app.models.screener import SearchMatch
from app.models.signals import (
    PriceTarget,
    EarningsDate,
    EarningsSurprise,
    InsiderSentimentMonth,
    InsiderTrade,
    MarketSignals,
    RecommendationMonth,
)

logger = logging.getLogger(__name__)

SIGNALS_TTL_SECONDS: float = 6 * 60 * 60
"""How long each Finnhub answer is reused."""
MEMORY_SIZE: int = 512
"""Answers kept in process memory, for deployments without Redis."""
RECOMMENDATION_MONTHS: int = 6
"""Months of analyst ratings kept."""
EARNINGS_LOOKAHEAD_DAYS: int = 90
"""Days ahead the earnings calendar is searched, enough to reach the next quarter's report."""
INSIDER_DAYS: int = 90
"""Days of insider transactions summarized."""
OPEN_MARKET_CODES: frozenset[str] = frozenset({"P", "S"})
"""Form 4 codes of open-market purchases and sales."""
INSIDER_SENTIMENT_MONTHS: int = 12
"""Months of insider sentiment kept."""
SEARCH_TTL_SECONDS: float = 24 * 60 * 60
"""How long a symbol search's answer is reused."""
PEERS_TTL_SECONDS: float = SEARCH_TTL_SECONDS
"""How long a company's peer list is reused: a day, since Finnhub's lists rarely change
and a long picks run or review may ask for hundreds of them."""

CURRENCY_CODE: re.Pattern[str] = re.compile(r"[A-Z]{3}")
"""A currency's ISO code, which the web app formats amounts with."""

PERCENT, MILLIONS, PLAIN = 0.01, 1e6, 1.0
METRIC_FIELDS: dict[str, tuple[str, float]] = {
    "week_52_high": ("52WeekHigh", PLAIN),
    "week_52_low": ("52WeekLow", PLAIN),
    "return_52_week": ("52WeekPriceReturnDaily", PERCENT),
    "return_ytd": ("yearToDatePriceReturnDaily", PERCENT),
    "relative_to_sp500_52_week": ("priceRelativeToS&P50052Week", PERCENT),
    "beta": ("beta", PLAIN),
    "average_volume_10_day": ("10DayAverageTradingVolume", MILLIONS),
    "average_volume_3_month": ("3MonthAverageTradingVolume", MILLIONS),
    "market_cap": ("marketCapitalization", MILLIONS),
    "enterprise_value": ("enterpriseValue", MILLIONS),
    "pe_ttm": ("peTTM", PLAIN),
    "forward_pe": ("forwardPE", PLAIN),
    "peg_ttm": ("pegTTM", PLAIN),
    "ps_ttm": ("psTTM", PLAIN),
    "pb": ("pb", PLAIN),
    "ev_ebitda_ttm": ("evEbitdaTTM", PLAIN),
    "ev_revenue_ttm": ("evRevenueTTM", PLAIN),
    "price_to_fcf_ttm": ("pfcfShareTTM", PLAIN),
    "dividend_per_share_ttm": ("dividendPerShareTTM", PLAIN),
    "payout_ratio_ttm": ("payoutRatioTTM", PERCENT),
    "dividend_growth_5y": ("dividendGrowthRate5Y", PERCENT),
    "gross_margin_ttm": ("grossMarginTTM", PERCENT),
    "operating_margin_ttm": ("operatingMarginTTM", PERCENT),
    "net_margin_ttm": ("netProfitMarginTTM", PERCENT),
    "roe_ttm": ("roeTTM", PERCENT),
    "roa_ttm": ("roaTTM", PERCENT),
    "roi_ttm": ("roiTTM", PERCENT),
    "revenue_growth_ttm": ("revenueGrowthTTMYoy", PERCENT),
    "eps_growth_ttm": ("epsGrowthTTMYoy", PERCENT),
    "revenue_growth_5y": ("revenueGrowth5Y", PERCENT),
    "eps_growth_5y": ("epsGrowth5Y", PERCENT),
    "eps_ttm": ("epsTTM", PLAIN),
    "book_value_per_share": ("bookValuePerShareQuarterly", PLAIN),
    "current_ratio": ("currentRatioQuarterly", PLAIN),
    "quick_ratio": ("quickRatioQuarterly", PLAIN),
    "debt_to_equity": ("totalDebt/totalEquityQuarterly", PLAIN),
    "interest_coverage_ttm": ("netInterestCoverageTTM", PLAIN),
}
"""The Finnhub basic financials field each :class:`KeyMetrics` field is read from, and the
factor that converts it: Finnhub gives ratios in percent and totals in millions."""

_memory: "OrderedDict[str, tuple[float, str]]" = OrderedDict()
"""Cache key -> (time fetched, JSON answer)."""

T = TypeVar("T")


def clear_signals_memory() -> None:
    """Forget the Finnhub answers kept in process memory."""
    _memory.clear()


def _api_key() -> str:
    api_key = finnhub_key()
    if api_key is None:
        raise ProviderNotConfiguredError(
            "Analyst ratings, earnings, and insider trades come from Finnhub on your own "
            "key: add it in Settings."
        )
    return api_key


def _cache_key(path: str, params: dict[str, str], api_key: str | None) -> str:
    """Where an answer to ``path`` with ``params`` is cached, tied to the key that asked
    (:func:`app.data.fetcher.key_scope`)."""
    query = ":".join(f"{k}={v}" for k, v in sorted(params.items()))
    return f"finnhub:{path}:{query}{key_scope(api_key)}"


async def is_cached(path: str, params: dict[str, str], ttl: float = SIGNALS_TTL_SECONDS) -> bool:
    """Whether :func:`cached_get` would answer ``path`` with ``params`` without a request."""
    found = current_provider_keys().finnhub
    key = _cache_key(path, params, None if found is None else found.get_secret_value())
    entry = _memory.get(key)
    if entry and time.monotonic() - entry[0] < ttl:
        return True
    return await cache_get(key) is not None


async def cached_get(
    path: str,
    params: dict[str, str],
    client: httpx2.AsyncClient | None,
    ttl: float = SIGNALS_TTL_SECONDS,
) -> Any:
    """A Finnhub answer, reused for ``ttl`` seconds in memory and in Redis, for requests on
    the same key.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
        DataFetchError: As :func:`app.data.fetcher.finnhub_get` raises it.
    """
    api_key = _api_key()
    key = _cache_key(path, params, api_key)
    entry = _memory.get(key)
    text = entry[1] if entry and time.monotonic() - entry[0] < ttl else None
    if text is None:
        text = await cache_get(key)
    if text is not None:
        try:
            return json.loads(text)
        except ValueError:
            logger.warning("Ignoring an unreadable cached Finnhub %s answer.", path)
    payload = await finnhub_get(path, params, api_key, client)
    text = json.dumps(payload)
    _memory[key] = (time.monotonic(), text)
    _memory.move_to_end(key)
    while len(_memory) > MEMORY_SIZE:
        _memory.popitem(last=False)
    await cache_set(key, text, ttl)
    return payload


def _date(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _count(value: object) -> int:
    number = _number(value)
    return max(0, int(number)) if number is not None else 0


def _name(value: object) -> str:
    """An insider's name as filed, in title case when filed in capitals."""
    name = str(value or "").strip() or "Unknown"
    return name.title() if name.isupper() else name


def _strings(payload: Any) -> list[str]:
    return [item for item in payload if isinstance(item, str)] if isinstance(payload, list) else []


def _rows(payload: Any) -> list[dict[str, Any]]:
    return [row for row in payload if isinstance(row, dict)] if isinstance(payload, list) else []


async def fetch_recommendations(
    symbol: str, client: httpx2.AsyncClient | None = None
) -> list[RecommendationMonth]:
    """Monthly counts of analysts' ratings, newest first."""
    payload = await cached_get("stock/recommendation", {"symbol": finnhub_symbol(symbol)}, client)
    months: list[RecommendationMonth] = []
    for row in _rows(payload):
        period = _date(row.get("period"))
        if period is None:
            continue
        months.append(
            RecommendationMonth(
                period=period,
                strong_buy=_count(row.get("strongBuy")),
                buy=_count(row.get("buy")),
                hold=_count(row.get("hold")),
                sell=_count(row.get("sell")),
                strong_sell=_count(row.get("strongSell")),
            )
        )
    months.sort(key=lambda month: month.period, reverse=True)
    return [month for month in months if month.total > 0][:RECOMMENDATION_MONTHS]


async def fetch_earnings_surprises(
    symbol: str, client: httpx2.AsyncClient | None = None
) -> list[EarningsSurprise]:
    """Reported against estimated EPS for recent quarters, newest first."""
    payload = await cached_get("stock/earnings", {"symbol": finnhub_symbol(symbol)}, client)
    quarters: list[EarningsSurprise] = []
    for row in _rows(payload):
        period = _date(row.get("period"))
        if period is None:
            continue
        percent = _number(row.get("surprisePercent"))
        quarters.append(
            EarningsSurprise(
                period=period,
                year=_count(row.get("year")) or None,
                quarter=_count(row.get("quarter")) or None,
                actual=_number(row.get("actual")),
                estimate=_number(row.get("estimate")),
                surprise=_number(row.get("surprise")),
                # Finnhub gives the surprise in percent.
                surprise_percent=None if percent is None else percent / 100,
            )
        )
    return sorted(quarters, key=lambda quarter: quarter.period, reverse=True)


async def fetch_next_earnings(
    symbol: str, today: date, client: httpx2.AsyncClient | None = None
) -> EarningsDate | None:
    """The next scheduled earnings report within :data:`EARNINGS_LOOKAHEAD_DAYS`, if any."""
    end = today + timedelta(days=EARNINGS_LOOKAHEAD_DAYS)
    payload = await cached_get(
        "calendar/earnings",
        {"symbol": finnhub_symbol(symbol), "from": today.isoformat(), "to": end.isoformat()},
        client,
    )
    rows = _rows(payload.get("earningsCalendar") if isinstance(payload, dict) else None)
    upcoming: list[EarningsDate] = []
    for row in rows:
        day = _date(row.get("date"))
        if day is None or day < today:
            continue
        upcoming.append(
            EarningsDate(
                date=day,
                hour=row.get("hour") or None,
                year=_count(row.get("year")) or None,
                quarter=_count(row.get("quarter")) or None,
                eps_estimate=_number(row.get("epsEstimate")),
                revenue_estimate=_number(row.get("revenueEstimate")),
            )
        )
    return min(upcoming, key=lambda entry: entry.date, default=None)


async def fetch_insider_trades(
    symbol: str, today: date, client: httpx2.AsyncClient | None = None
) -> list[InsiderTrade]:
    """Open-market insider purchases and sales over :data:`INSIDER_DAYS`, newest first."""
    start = today - timedelta(days=INSIDER_DAYS)
    payload = await cached_get(
        "stock/insider-transactions",
        {"symbol": finnhub_symbol(symbol), "from": start.isoformat(), "to": today.isoformat()},
        client,
    )
    rows = _rows(payload.get("data") if isinstance(payload, dict) else None)
    trades: list[InsiderTrade] = []
    for row in rows:
        code, day = row.get("transactionCode"), _date(row.get("transactionDate"))
        change = _number(row.get("change"))
        if code not in OPEN_MARKET_CODES or day is None or day < start or not change:
            continue
        if row.get("isDerivative"):
            continue
        price = _number(row.get("transactionPrice"))
        price = price if price is not None and price > 0 else None
        trades.append(
            InsiderTrade(
                name=_name(row.get("name")),
                transaction_date=day,
                filing_date=_date(row.get("filingDate")),
                code=code,
                shares=change,
                price=price,
                value=None if price is None else change * price,
            )
        )
    return sorted(trades, key=lambda trade: trade.transaction_date, reverse=True)


async def fetch_insider_sentiment(
    symbol: str, today: date, client: httpx2.AsyncClient | None = None
) -> list[InsiderSentimentMonth]:
    """Monthly insider sentiment for the last year, newest first."""
    start = today - timedelta(days=366)
    payload = await cached_get(
        "stock/insider-sentiment",
        {"symbol": finnhub_symbol(symbol), "from": start.isoformat(), "to": today.isoformat()},
        client,
    )
    rows = _rows(payload.get("data") if isinstance(payload, dict) else None)
    months: list[InsiderSentimentMonth] = []
    for row in rows:
        year, month, mspr = (
            _count(row.get("year")),
            _count(row.get("month")),
            _number(row.get("mspr")),
        )
        if not year or not 1 <= month <= 12 or mspr is None:
            continue
        months.append(
            InsiderSentimentMonth(
                month=date(year, month, 1),
                mspr=max(-100.0, min(100.0, mspr)),
                net_shares=_number(row.get("change")) or 0.0,
            )
        )
    months.sort(key=lambda entry: entry.month, reverse=True)
    return months[:INSIDER_SENTIMENT_MONTHS]


PART_NAMES: tuple[str, ...] = (
    "analyst ratings",
    "earnings results",
    "the earnings calendar",
    "insider trades",
    "insider sentiment",
)


def _part(name: str, result: T | BaseException) -> tuple[T | None, str | None]:
    """A part's answer, or why Finnhub could not supply it."""
    if isinstance(result, ProviderNotConfiguredError):
        raise result
    if isinstance(result, ProviderPlanError):
        return None, f"your Finnhub plan does not cover {name}"
    if isinstance(result, FinnhubRateLimitError):
        return None, f"{name} hit Finnhub's rate limit"
    if isinstance(result, DataFetchError):
        return None, f"{name} could not be fetched"
    if isinstance(result, BaseException):
        raise result
    return result, None


async def fetch_price_target(
    symbol: str, client: httpx2.AsyncClient | None = None
) -> PriceTarget | None:
    """The analysts' consensus price target, which only a paid Finnhub plan serves;
    ``None`` on a key Finnhub reports to be on its free plan (no request is spent), when the
    plan refuses (remembered for the key for a day), or when no analyst has a target.
    Written from Finnhub's documentation; untested against a paid key."""
    api_key = _api_key()
    if finnhub_minute_limit(api_key) == FINNHUB_FREE_PER_MINUTE:
        return None
    try:
        payload = await cached_get("stock/price-target", {"symbol": finnhub_symbol(symbol)}, client)
    except ProviderPlanError:
        return None
    if not isinstance(payload, dict):
        return None
    if str(payload.get("symbol") or finnhub_symbol(symbol)) != finnhub_symbol(symbol):
        return None  # A foreign company's home listing, whose price is in another currency.
    target = PriceTarget(
        mean=_positive(payload.get("targetMean")),
        median=_positive(payload.get("targetMedian")),
        high=_positive(payload.get("targetHigh")),
        low=_positive(payload.get("targetLow")),
        analysts=_count(payload.get("numberAnalysts")) or None,
        updated=_date(payload.get("lastUpdated")),
    )
    return target if target.mean is not None or target.median is not None else None


def _positive(value: object) -> float | None:
    number = _number(value)
    return number if number is not None and number > 0 else None


@dataclass
class SignalParts:
    """Finnhub's answer for each part of a stock's signals: a part it could not give is
    ``None`` (an empty list is an answer: nothing to report), with the reason in
    ``reasons``, under the part's name in :data:`PART_NAMES`."""

    recommendations: list[RecommendationMonth] | None
    earnings: list[EarningsSurprise] | None
    next_earnings: EarningsDate | None
    next_earnings_known: bool
    insider_trades: list[InsiderTrade] | None
    insider_sentiment: list[InsiderSentimentMonth] | None
    price_target: PriceTarget | None
    reasons: dict[str, str]
    abroad_hint: str | None = None


async def estimates_currency(symbol: str, client: httpx2.AsyncClient | None = None) -> str | None:
    """The currency Finnhub's EPS figures and estimates for a foreign company are in, from
    its profile there (one request, reused as the signals are), else the one it reports in;
    ``None`` for a US company, whose figures are in dollars, which costs no request."""
    symbol = symbol.strip().upper()
    if symbol_kind(symbol) != "us":
        return None
    reports_in = (await foreign_currencies([symbol])).get(symbol)
    if reports_in is None:
        return None
    try:
        profile = await cached_get("stock/profile2", {"symbol": finnhub_symbol(symbol)}, client)
    except DataFetchError as exc:
        logger.info("Finnhub did not say what currency %s's estimates are in: %s", symbol, exc)
        return reports_in
    stated = profile.get("estimateCurrency") if isinstance(profile, dict) else None
    return stated if isinstance(stated, str) and CURRENCY_CODE.fullmatch(stated) else reports_in


async def fetch_signal_parts(
    symbol: str, today: date, client: httpx2.AsyncClient | None = None
) -> SignalParts:
    """Each part of :func:`fetch_signals` as Finnhub answers it, with why a part is missing.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
    """
    symbol = symbol.strip().upper()
    _api_key()
    parts: list[Awaitable[Any]] = [
        fetch_recommendations(symbol, client),
        fetch_earnings_surprises(symbol, client),
        fetch_next_earnings(symbol, today, client),
        fetch_insider_trades(symbol, today, client),
        fetch_insider_sentiment(symbol, today, client),
    ]
    results, target = await asyncio.gather(
        asyncio.gather(*parts, return_exceptions=True),
        fetch_price_target(symbol, client),
        return_exceptions=True,
    )
    if isinstance(results, BaseException):
        raise results
    (recommendations, a), (earnings, b), (next_earnings, c), (trades, d), (sentiment, e) = (
        _part(name, result) for name, result in zip(PART_NAMES, results)
    )
    reasons = {name: reason for name, reason in zip(PART_NAMES, (a, b, c, d, e)) if reason}
    hint = None
    if all(isinstance(result, ProviderPlanError) for result in results):
        # Every part refused for a listing abroad: one reason, not five.
        hint = await finnhub_abroad_hint(symbol, "analyst ratings, earnings, and insider trades")
    if earnings or next_earnings:
        currency = await estimates_currency(symbol, client)
        if currency is not None:
            if earnings is not None:
                earnings = [q.model_copy(update={"currency": currency}) for q in earnings]
            if next_earnings is not None:
                next_earnings = next_earnings.model_copy(update={"currency": currency})
    return SignalParts(
        recommendations=recommendations,
        earnings=earnings,
        next_earnings=next_earnings,
        next_earnings_known=c is None,
        insider_trades=trades,
        insider_sentiment=sentiment,
        price_target=None if isinstance(target, BaseException) else target,
        reasons=reasons,
        abroad_hint=hint,
    )


async def fetch_signals(
    symbol: str, today: date, client: httpx2.AsyncClient | None = None
) -> MarketSignals:
    """Analyst ratings, earnings results and dates, and insider trades for ``symbol``, from
    Finnhub alone (:func:`app.data.signals.fetch_signals` fills its gaps from other keys).

    Every open-market insider trade of the last :data:`INSIDER_DAYS` is listed, and
    ``insiders`` is left for :func:`app.stats.signals.summarize_signals` to total.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
    """
    parts = await fetch_signal_parts(symbol, today, client)
    notice = parts.abroad_hint or (
        f"Left out: {'; '.join(parts.reasons.values())}." if parts.reasons else None
    )
    return MarketSignals(
        symbol=symbol.strip().upper(),
        recommendations=parts.recommendations or [],
        earnings=parts.earnings or [],
        next_earnings=parts.next_earnings,
        insider_trades=parts.insider_trades or [],
        insider_sentiment=parts.insider_sentiment or [],
        price_target=parts.price_target,
        insider_window=(
            None if parts.insider_trades is None else (today - timedelta(days=INSIDER_DAYS), today)
        ),
        notice=notice,
        sources=["finnhub"],
    )


def _metrics(payload: Any) -> KeyMetrics:
    """Read Finnhub's basic financials, converting percents and millions."""
    values = payload.get("metric") if isinstance(payload, dict) else None
    if not isinstance(values, dict):
        values = {}
    fields: dict[str, Any] = {}
    for name, (source, factor) in METRIC_FIELDS.items():
        number = _number(values.get(source))
        if number is not None:
            fields[name] = number * factor
    fields["week_52_high_date"] = _date(values.get("52WeekHighDate"))
    fields["week_52_low_date"] = _date(values.get("52WeekLowDate"))
    fields["dividend_yield"] = _dividend_yield(values)
    return KeyMetrics(**fields)


def _dividend_yield(values: dict[str, Any]) -> float | None:
    """The indicated annual dividend over the share price, as a decimal.

    Finnhub's own ``dividendYieldIndicatedAnnual`` is often months out of date (Coca-Cola's
    read 3.1% at a price that put it near 2.2%, and NVIDIA's missed a raise from 1 to 25
    cents a quarter), so the yield is worked out from the indicated dividend and the price
    Finnhub's current multiples are on: the P/E times the earnings per share or, for a
    company with no earnings, the price-to-sales ratio times the sales per share. Finnhub's
    figure is the fallback when either is missing.
    """
    dividend = _number(values.get("dividendIndicatedAnnual"))
    price = None
    for ratio, per_share in (("peTTM", "epsTTM"), ("psTTM", "revenuePerShareTTM")):
        multiple, amount = _number(values.get(ratio)), _number(values.get(per_share))
        if multiple is not None and amount is not None and multiple > 0 and amount > 0:
            price = multiple * amount
            break
    if dividend is not None and dividend >= 0 and price is not None:
        return dividend / price
    stated = _number(values.get("dividendYieldIndicatedAnnual"))
    return None if stated is None else stated * PERCENT


HOME_SHARE_FIELDS: tuple[str, ...] = (
    "eps_ttm",
    "book_value_per_share",
    "dividend_per_share_ttm",
)
"""Figures per share in the currency a foreign company reports in, which neither a price in
dollars nor one US share can be set against."""

HOME_PRICE_FIELDS: tuple[str, ...] = (
    "week_52_high",
    "week_52_high_date",
    "week_52_low",
    "week_52_low_date",
    "average_volume_10_day",
    "average_volume_3_month",
)
"""Figures of a home listing's own shares, in its currency, which do not describe a US
listing of the company (an ADR may be several shares, and is priced in dollars)."""


async def _dollars_per(currency: str) -> float | None:
    """US dollars per unit of ``currency``, or ``None`` when no rate can be found."""
    if currency == "USD":
        return 1.0
    try:
        return await fetch_exchange_rate(currency, "USD")
    except DataFetchError as exc:
        logger.info("No %s rate for a company's totals: %s", currency, exc)
        return None


async def _in_us_terms(symbol: str, metrics: KeyMetrics, payload: Any) -> KeyMetrics:
    """``metrics``, read from Finnhub's ``payload`` for the US listing ``symbol``, as they
    describe that listing.

    Asked about a foreign company, Finnhub mixes currencies: the market cap is in that of
    the listing it answers with (London's, for AstraZeneca), the enterprise value and the
    figures per share in the one the company reports in, and the indicated dividend in the
    price's own unit, such as pence. So the market cap is converted, the enterprise value
    converted when its currency is certain, the dividend yield taken as Finnhub works it out,
    and the figures per home share left out. Ratios, margins, growth, and returns need no
    conversion. A total whose currency has no rate is left out, rather than shown in the
    wrong currency."""
    answered = payload.get("symbol") if isinstance(payload, dict) else None
    listing = answered if isinstance(answered, str) and answered != finnhub_symbol(symbol) else None
    reports_in = (await foreign_currencies([symbol])).get(symbol)
    if symbol_kind(symbol) != "us" or (listing is None and reports_in in (None, "USD")):
        return metrics
    home = "USD" if listing is None else SUFFIX_CURRENCIES.get(listing.rsplit(".", 1)[-1].upper())
    update: dict[str, Any] = dict.fromkeys(HOME_SHARE_FIELDS)
    if listing is not None:
        update |= dict.fromkeys(HOME_PRICE_FIELDS)
        rate = None if home is None else await _dollars_per(home)
        cap = metrics.market_cap
        update["market_cap"] = None if cap is None or rate is None else cap * rate
    # Finnhub may hold statements in the home currency for a company that reports to the
    # SEC in dollars (Vale's, in reais), so with a listing abroad both must agree.
    certain = reports_in if listing is None or reports_in == home else None
    rate = None if certain is None else await _dollars_per(certain)
    value = metrics.enterprise_value
    update["enterprise_value"] = None if value is None or rate is None else value * rate
    values = payload.get("metric") if isinstance(payload, dict) else None
    update["dividend_yield"] = _stated_yield(values if isinstance(values, dict) else {})
    return metrics.model_copy(update=update)


def _stated_yield(values: dict[str, Any]) -> float | None:
    """The dividend yield Finnhub works out, over the last year or else indicated, as a
    decimal: for a foreign company, whose dividend and price may be in different units."""
    for field in ("currentDividendYieldTTM", "dividendYieldIndicatedAnnual"):
        if (stated := _number(values.get(field))) is not None:
            return stated * PERCENT
    return None


async def fetch_company_metrics(
    symbol: str, client: httpx2.AsyncClient | None = None
) -> CompanyMetrics:
    """``symbol``'s key metrics and peers.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
        ProviderPlanError: If the plan does not cover the company, as for foreign listings.
        SymbolNotFoundError: If Finnhub has no metrics for ``symbol``.
        DataFetchError: If Finnhub fails.
    """
    symbol = symbol.strip().upper()
    params = {"symbol": finnhub_symbol(symbol)}
    results: tuple[Any, Any] = await asyncio.gather(
        cached_get("stock/metric", params | {"metric": "all"}, client),
        cached_get("stock/peers", params, client, ttl=PEERS_TTL_SECONDS),
        return_exceptions=True,
    )
    payload, peers = results
    if isinstance(payload, ProviderPlanError):
        hint = await finnhub_abroad_hint(symbol, "key metrics")
        raise ProviderPlanError(hint) if hint else payload
    if isinstance(payload, BaseException):
        raise payload
    metrics = _metrics(payload)
    if not metrics.model_dump(exclude_none=True):
        raise SymbolNotFoundError(f"Finnhub has no metrics for {symbol!r}.")
    metrics = await _in_us_terms(symbol, metrics, payload)
    if isinstance(peers, ProviderNotConfiguredError):
        raise peers
    if isinstance(peers, DataFetchError):
        logger.info("Finnhub has no peers for %s: %s", symbol, peers)
    elif isinstance(peers, BaseException):
        raise peers
    own = finnhub_symbol(symbol)
    names = [peer for peer in _strings(peers) if peer != own]
    return CompanyMetrics(symbol=symbol, metrics=metrics, peers=names)


async def fetch_finnhub_peers(symbol: str, client: httpx2.AsyncClient | None = None) -> list[str]:
    """The companies Finnhub lists as ``symbol``'s peers, in its order, the stock itself
    left out: one request, sharing :func:`fetch_company_metrics`' cache. They name rivals
    an industry match in the screener can miss.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
        DataFetchError: If Finnhub fails or the plan does not cover the company.
    """
    params = {"symbol": finnhub_symbol(symbol.strip().upper())}
    peers = await cached_get("stock/peers", params, client, ttl=PEERS_TTL_SECONDS)
    return [peer for peer in _strings(peers) if peer != params["symbol"]]


async def fetch_key_metrics(symbol: str, client: httpx2.AsyncClient | None = None) -> KeyMetrics:
    """``symbol``'s key metrics alone, one request: for a peer of the stock a report is
    on. It shares :func:`fetch_company_metrics`' cache, so a stock already looked up costs
    nothing.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
        SymbolNotFoundError: If Finnhub has no metrics for ``symbol``.
        DataFetchError: If Finnhub fails or the plan does not cover the company.
    """
    symbol = symbol.strip().upper()
    payload = await cached_get(
        "stock/metric", {"symbol": finnhub_symbol(symbol), "metric": "all"}, client
    )
    metrics = _metrics(payload)
    if not metrics.model_dump(exclude_none=True):
        raise SymbolNotFoundError(f"Finnhub has no metrics for {symbol!r}.")
    return await _in_us_terms(symbol, metrics, payload)


async def search_symbols(
    query: str, limit: int, client: httpx2.AsyncClient | None = None
) -> list[SearchMatch]:
    """US listings whose symbol or name matches ``query``, as Finnhub finds them.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
        DataFetchError: If Finnhub fails.
    """
    payload = await cached_get(
        "search", {"q": query.strip(), "exchange": "US"}, client, ttl=SEARCH_TTL_SECONDS
    )
    rows = _rows(payload.get("result") if isinstance(payload, dict) else None)
    matches: list[SearchMatch] = []
    for row in rows:
        symbol, name = row.get("symbol"), row.get("description")
        if not isinstance(symbol, str) or not symbol or not isinstance(name, str) or not name:
            continue
        matches.append(
            SearchMatch(
                # Finnhub names share classes with a dot; the app, as Yahoo does, with a
                # dash. A listing abroad keeps its exchange suffix, as SAP.DE.
                symbol=(
                    symbol if symbol_suffix(symbol) in EXCHANGE_NAMES else symbol.replace(".", "-")
                ),
                name=name.title() if name.isupper() else name,
                kind=row.get("type") or None,
                source="finnhub",
            )
        )
    return matches[:limit]
