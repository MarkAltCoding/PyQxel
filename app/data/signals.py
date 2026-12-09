"""A stock's signals (analysts' ratings and price target, earnings results and dates, and
insiders' trades) from every key that can give them.

Finnhub comes first, since its free plan gives every part but the price target for any
US company. Each part Finnhub cannot give (no Finnhub key, its plan refuses, or the request
fails) is asked of the user's other keys, cheapest first, each part on its own:

- Analysts' ratings: Financial Modeling Prep's monthly counts (``grades-historical``; its
  free plan answers for its sample of large companies, tested December 9, 2026), then the
  current counts in EODHD's fundamentals (``AnalystRatings``, a paid plan) or Alpha
  Vantage's company overview (a paid plan).
- Earnings results: FMP's last five reports (``earnings``, free for the sample), then Alpha
  Vantage's quarterly earnings (``EARNINGS``, free for any US company, tested December 9,
  2026), then EODHD's earnings calendar (a paid plan).
- The next report: the same FMP answer, then Alpha Vantage's earnings calendar for the
  company (``EARNINGS_CALENDAR``, free), then EODHD's.
- Insiders' trades: FMP's (``insider-trading/search``, a paid plan), then EODHD's
  (``insider-transactions``, a paid plan), then Alpha Vantage's (``INSIDER_TRANSACTIONS``,
  free), which gives no transaction code, so a trade is counted as a purchase or a sale
  by whether shares were acquired or disposed of at a price.
- The price target, which only a paid Finnhub plan gives: FMP's consensus
  (``price-target-consensus``, free for the sample), then EODHD's fundamentals, then Alpha
  Vantage's overview (paid plans).

Insider sentiment, Finnhub's own measure, has no stand-in. A plan's refusal is remembered
for the key by each provider's request helper, so a free key spends at most one request a
day finding out. What the paid plans give is written from each provider's documentation
and untested against paid keys. Answers are kept for :data:`TTL_SECONDS`, under a hash of
the key, so they are served only to the key's owner.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any, TypeVar

import httpx2

from app.core.cache import cache_get, cache_set
from app.core.clock import market_today
from app.core.text import listed
from app.data import finnhub
from app.data.fetcher import (
    PROVIDER_NAMES,
    DataFetchError,
    ProviderNotConfiguredError,
    ProviderPlanError,
    alpha_vantage_get,
    alpha_vantage_key,
    alpha_vantage_number,
    alpha_vantage_symbol,
    eodhd_get,
    eodhd_key,
    eodhd_symbol,
    finnhub_key,
    fmp_get,
    fmp_key,
    key_scope,
    symbol_kind,
)
from app.models.signals import (
    EarningsDate,
    EarningsSurprise,
    InsiderTrade,
    MarketSignals,
    PriceTarget,
    RecommendationMonth,
    SignalsProvider,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

TTL_SECONDS: float = finnhub.SIGNALS_TTL_SECONDS
"""How long each provider's answer is reused, as Finnhub's are."""
FMP_EARNINGS_LIMIT: int = 5
"""Reports asked of FMP's earnings: the most its free plan allows (a sixth was refused,
December 9, 2026), the next one and the last four."""
EODHD_EARNINGS_DAYS: int = 400
"""Days back EODHD's earnings calendar is asked for, enough for the last four quarters."""
AV_HOURS: dict[str, str] = {"pre-market": "bmo", "post-market": "amc"}
"""Alpha Vantage's time of day of a report, as Finnhub's hour codes."""
EODHD_HOURS: dict[str, str] = {"beforemarket": "bmo", "aftermarket": "amc"}
"""EODHD's time of day of a report, lowercased, as Finnhub's hour codes."""

NO_SIGNALS_KEY: str = (
    "Analyst ratings, earnings, and insider trades come from your own market data keys: add "
    "a Finnhub key (its free plan gives them for any US company), or a Financial Modeling "
    "Prep or Alpha Vantage key, in Settings."
)

PART_PROVIDERS: dict[str, tuple[SignalsProvider, ...]] = {
    "analyst ratings": ("finnhub", "fmp", "eodhd", "alpha_vantage"),
    "earnings results": ("finnhub", "fmp", "alpha_vantage", "eodhd"),
    "the earnings calendar": ("finnhub", "fmp", "alpha_vantage", "eodhd"),
    "insider trades": ("finnhub", "fmp", "eodhd", "alpha_vantage"),
    "insider sentiment": ("finnhub",),
}
"""The providers that can give each part, in the order they are asked."""

SIGNALS_PROVIDERS: tuple[SignalsProvider, ...] = ("finnhub", "fmp", "alpha_vantage", "eodhd")
"""The providers that give signals, in the order Settings lists them
(``web/src/lib/keyCoverage.ts``): Finnhub's free plan first, then FMP's and Alpha Vantage's
free parts, then EODHD's paid ones."""

Attempt = tuple[SignalsProvider, Callable[[], Awaitable[Any]]]


def _number(value: object) -> float | None:
    """``value`` as a float, reading Alpha Vantage's strings; ``None`` when missing."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return alpha_vantage_number(value)


def _positive(value: object) -> float | None:
    number = _number(value)
    return number if number is not None and number > 0 else None


def _count(value: object) -> int:
    number = _number(value)
    return int(number) if number is not None and number > 0 else 0


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


_pending: dict[str, "asyncio.Future[Any]"] = {}
"""Requests in flight by cache key, so parts asking for the same answer at once (FMP's
earnings for the results and the next report, EODHD's fundamentals for the ratings and the
target) share one request."""


async def _kept(
    name: str,
    api_key: str,
    fetch: Callable[[], Awaitable[T]],
    dump: Callable[[T], Any],
    load: Callable[[Any], T],
) -> T:
    """``fetch()``'s answer, kept in Redis for :data:`TTL_SECONDS` under ``name`` and the
    key's hash, and shared with any caller asking for it while it is fetched."""
    key = f"signals:{name}{key_scope(api_key)}"
    text = await cache_get(key)
    if text is not None:
        try:
            return load(json.loads(text))
        except ValueError, TypeError:
            logger.warning("Ignoring an unreadable cached %s answer.", name)
    pending = _pending.get(key)
    if pending is None:

        async def fetch_and_keep() -> T:
            found = await fetch()
            await cache_set(key, json.dumps(dump(found)), TTL_SECONDS)
            return found

        pending = asyncio.ensure_future(fetch_and_keep())
        _pending[key] = pending
        pending.add_done_callback(lambda _: _pending.pop(key, None))
    result: T = await asyncio.shield(pending)
    return result


async def _fmp_json(path: str, params: dict[str, str], api_key: str) -> Any:
    """An FMP answer, kept for :data:`TTL_SECONDS`."""
    query = ":".join(f"{name}={value}" for name, value in sorted(params.items()))

    async def fetch() -> Any:
        return await fmp_get(path, params, api_key, None)

    return await _kept(f"fmp:{path}:{query}", api_key, fetch, lambda found: found, lambda raw: raw)


async def _eodhd_json(path: str, params: dict[str, str], api_key: str) -> Any:
    """An EODHD answer, kept for :data:`TTL_SECONDS`."""
    query = ":".join(f"{name}={value}" for name, value in sorted(params.items()))

    async def fetch() -> Any:
        return await eodhd_get(path, params, api_key)

    return await _kept(
        f"eodhd:{path}:{query}", api_key, fetch, lambda found: found, lambda raw: raw
    )


def _rows(payload: Any) -> list[dict[str, Any]]:
    return [row for row in payload if isinstance(row, dict)] if isinstance(payload, list) else []


# Financial Modeling Prep


async def fmp_recommendations(symbol: str, api_key: str) -> list[RecommendationMonth]:
    """Monthly counts of analysts' ratings from FMP, newest first."""
    payload = await _fmp_json(
        "grades-historical",
        {"symbol": symbol, "limit": str(finnhub.RECOMMENDATION_MONTHS)},
        api_key,
    )
    months = []
    for row in _rows(payload):
        period = _day(row.get("date"))
        if period is None:
            continue
        months.append(
            RecommendationMonth(
                period=period.replace(day=1),
                strong_buy=_count(row.get("analystRatingsStrongBuy")),
                buy=_count(row.get("analystRatingsBuy")),
                hold=_count(row.get("analystRatingsHold")),
                sell=_count(row.get("analystRatingsSell")),
                strong_sell=_count(row.get("analystRatingsStrongSell")),
            )
        )
    months.sort(key=lambda month: month.period, reverse=True)
    return [month for month in months if month.total > 0][: finnhub.RECOMMENDATION_MONTHS]


async def _fmp_earnings_rows(symbol: str, api_key: str) -> list[dict[str, Any]]:
    return _rows(
        await _fmp_json("earnings", {"symbol": symbol, "limit": str(FMP_EARNINGS_LIMIT)}, api_key)
    )


def _surprise(
    period: date,
    actual: float | None,
    estimate: float | None,
    year: int | None = None,
    quarter: int | None = None,
) -> EarningsSurprise:
    """A quarter's reported against estimated EPS, with the surprise worked out."""
    surprise = None if actual is None or estimate is None else actual - estimate
    percent = (
        None if surprise is None or estimate is None or estimate == 0 else surprise / abs(estimate)
    )
    return EarningsSurprise(
        period=period,
        year=year,
        quarter=quarter,
        actual=actual,
        estimate=estimate,
        surprise=surprise,
        surprise_percent=percent,
    )


async def fmp_earnings(symbol: str, api_key: str) -> list[EarningsSurprise]:
    """Reported against estimated EPS for FMP's last reports, newest first: FMP gives the
    day each was reported, not the quarter."""
    quarters = []
    for row in await _fmp_earnings_rows(symbol, api_key):
        day, actual = _day(row.get("date")), _number(row.get("epsActual"))
        if day is None or actual is None:
            continue
        quarters.append(_surprise(day, actual, _number(row.get("epsEstimated"))))
    return sorted(quarters, key=lambda quarter: quarter.period, reverse=True)


async def fmp_next_earnings(symbol: str, today: date, api_key: str) -> EarningsDate | None:
    """FMP's next scheduled report within the lookahead, from the same answer as
    :func:`fmp_earnings`."""
    end = today + timedelta(days=finnhub.EARNINGS_LOOKAHEAD_DAYS)
    upcoming = []
    for row in await _fmp_earnings_rows(symbol, api_key):
        day = _day(row.get("date"))
        if day is None or not today <= day <= end or _number(row.get("epsActual")) is not None:
            continue
        upcoming.append(
            EarningsDate(
                date=day,
                eps_estimate=_number(row.get("epsEstimated")),
                revenue_estimate=_number(row.get("revenueEstimated")),
            )
        )
    return min(upcoming, key=lambda entry: entry.date, default=None)


async def fmp_price_target(symbol: str, api_key: str) -> PriceTarget | None:
    """FMP's consensus of analysts' price targets."""
    rows = _rows(await _fmp_json("price-target-consensus", {"symbol": symbol}, api_key))
    if not rows:
        return None
    row = rows[0]
    target = PriceTarget(
        mean=_positive(row.get("targetConsensus")),
        median=_positive(row.get("targetMedian")),
        high=_positive(row.get("targetHigh")),
        low=_positive(row.get("targetLow")),
    )
    return target if target.mean is not None or target.median is not None else None


def _trade(
    name: object,
    day: date | None,
    filed: date | None,
    code: str,
    shares: float | None,
    price: float | None,
    start: date,
) -> InsiderTrade | None:
    """An open-market trade within the window, with shares signed by ``code``."""
    if day is None or day < start or code not in finnhub.OPEN_MARKET_CODES or not shares:
        return None
    signed = abs(shares) if code == "P" else -abs(shares)
    price = price if price is not None and price > 0 else None
    return InsiderTrade(
        name=str(name or "").strip().title() or "Unnamed insider",
        transaction_date=day,
        filing_date=filed,
        code=code,
        shares=signed,
        price=price,
        value=None if price is None else signed * price,
    )


async def fmp_insider_trades(symbol: str, today: date, api_key: str) -> list[InsiderTrade]:
    """Open-market insider purchases and sales from FMP over the window, newest first.
    Its ``transactionType`` starts with the Form 4 code (``P-Purchase``, ``S-Sale``)."""
    start = today - timedelta(days=finnhub.INSIDER_DAYS)
    payload = await _fmp_json(
        "insider-trading/search", {"symbol": symbol, "page": "0", "limit": "100"}, api_key
    )
    trades = []
    for row in _rows(payload):
        code = str(row.get("transactionType") or "")[:1].upper()
        trade = _trade(
            row.get("reportingName"),
            _day(row.get("transactionDate")),
            _day(row.get("filingDate")),
            code,
            _number(row.get("securitiesTransacted")),
            _number(row.get("price")),
            start,
        )
        if trade is not None:
            trades.append(trade)
    return sorted(trades, key=lambda trade: trade.transaction_date, reverse=True)


# EODHD


async def _eodhd_ratings(symbol: str, api_key: str) -> dict[str, Any]:
    payload = await _eodhd_json(
        f"fundamentals/{eodhd_symbol(symbol)}", {"filter": "AnalystRatings"}, api_key
    )
    return payload if isinstance(payload, dict) else {}


async def eodhd_recommendations(
    symbol: str, today: date, api_key: str
) -> list[RecommendationMonth]:
    """The current counts of analysts' ratings in EODHD's fundamentals, as this month's."""
    ratings = await _eodhd_ratings(symbol, api_key)
    month = RecommendationMonth(
        period=today.replace(day=1),
        strong_buy=_count(ratings.get("StrongBuy")),
        buy=_count(ratings.get("Buy")),
        hold=_count(ratings.get("Hold")),
        sell=_count(ratings.get("Sell")),
        strong_sell=_count(ratings.get("StrongSell")),
    )
    return [month] if month.total > 0 else []


async def eodhd_price_target(symbol: str, api_key: str) -> PriceTarget | None:
    """The analysts' target price in EODHD's fundamentals."""
    ratings = await _eodhd_ratings(symbol, api_key)
    mean = _positive(ratings.get("TargetPrice"))
    return None if mean is None else PriceTarget(mean=mean)


async def _eodhd_earnings_rows(symbol: str, today: date, api_key: str) -> list[dict[str, Any]]:
    start = today - timedelta(days=EODHD_EARNINGS_DAYS)
    end = today + timedelta(days=finnhub.EARNINGS_LOOKAHEAD_DAYS)
    payload = await _eodhd_json(
        "calendar/earnings",
        {"symbols": eodhd_symbol(symbol), "from": start.isoformat(), "to": end.isoformat()},
        api_key,
    )
    return _rows(payload.get("earnings") if isinstance(payload, dict) else None)


async def eodhd_earnings(symbol: str, today: date, api_key: str) -> list[EarningsSurprise]:
    """Reported against estimated EPS for the last year's quarters from EODHD's earnings
    calendar, newest first."""
    quarters = []
    for row in await _eodhd_earnings_rows(symbol, today, api_key):
        period, actual = _day(row.get("date")), _number(row.get("actual"))
        reported = _day(row.get("report_date"))
        if period is None or actual is None or (reported is not None and reported > today):
            continue
        quarters.append(_surprise(period, actual, _number(row.get("estimate"))))
    return sorted(quarters, key=lambda quarter: quarter.period, reverse=True)


async def eodhd_next_earnings(symbol: str, today: date, api_key: str) -> EarningsDate | None:
    """The next scheduled report in EODHD's earnings calendar."""
    upcoming = []
    for row in await _eodhd_earnings_rows(symbol, today, api_key):
        day = _day(row.get("report_date"))
        if day is None or day < today or _number(row.get("actual")) is not None:
            continue
        hour = str(row.get("before_after_market") or "").replace(" ", "").lower()
        upcoming.append(
            EarningsDate(
                date=day,
                hour=EODHD_HOURS.get(hour),
                eps_estimate=_number(row.get("estimate")),
            )
        )
    return min(upcoming, key=lambda entry: entry.date, default=None)


async def eodhd_insider_trades(symbol: str, today: date, api_key: str) -> list[InsiderTrade]:
    """Open-market insider purchases and sales from EODHD over the window, newest first."""
    start = today - timedelta(days=finnhub.INSIDER_DAYS)
    payload = await _eodhd_json(
        "insider-transactions",
        {
            "code": eodhd_symbol(symbol),
            "from": start.isoformat(),
            "to": today.isoformat(),
            "limit": "500",
        },
        api_key,
    )
    trades = []
    for row in _rows(payload):
        trade = _trade(
            row.get("ownerName"),
            _day(row.get("transactionDate")),
            _day(row.get("reportDate") or row.get("date")),
            str(row.get("transactionCode") or "").upper(),
            _number(row.get("transactionAmount")),
            _number(row.get("transactionPrice")),
            start,
        )
        if trade is not None:
            trades.append(trade)
    return sorted(trades, key=lambda trade: trade.transaction_date, reverse=True)


# Alpha Vantage


async def _av_overview(symbol: str, api_key: str) -> dict[str, Any]:
    return await alpha_vantage_get("OVERVIEW", {"symbol": alpha_vantage_symbol(symbol)}, api_key)


async def av_recommendations(symbol: str, today: date, api_key: str) -> list[RecommendationMonth]:
    """The current counts of analysts' ratings in Alpha Vantage's company overview (a paid
    plan's), as this month's."""
    overview = await _av_overview(symbol, api_key)
    month = RecommendationMonth(
        period=today.replace(day=1),
        strong_buy=_count(overview.get("AnalystRatingStrongBuy")),
        buy=_count(overview.get("AnalystRatingBuy")),
        hold=_count(overview.get("AnalystRatingHold")),
        sell=_count(overview.get("AnalystRatingSell")),
        strong_sell=_count(overview.get("AnalystRatingStrongSell")),
    )
    return [month] if month.total > 0 else []


async def av_price_target(symbol: str, api_key: str) -> PriceTarget | None:
    """The analysts' target price in Alpha Vantage's company overview (a paid plan's)."""
    mean = _positive((await _av_overview(symbol, api_key)).get("AnalystTargetPrice"))
    return None if mean is None else PriceTarget(mean=mean)


async def av_earnings(symbol: str, api_key: str) -> list[EarningsSurprise]:
    """Reported against estimated EPS for Alpha Vantage's quarters, newest first."""
    payload = await alpha_vantage_get("EARNINGS", {"symbol": alpha_vantage_symbol(symbol)}, api_key)
    quarters = []
    for row in _rows(payload.get("quarterlyEarnings")):
        period, actual = _day(row.get("fiscalDateEnding")), _number(row.get("reportedEPS"))
        if period is None or actual is None:
            continue
        quarters.append(_surprise(period, actual, _number(row.get("estimatedEPS"))))
    quarters.sort(key=lambda quarter: quarter.period, reverse=True)
    return quarters[: 4 * 3]


async def av_next_earnings(symbol: str, today: date, api_key: str) -> EarningsDate | None:
    """The next scheduled report in Alpha Vantage's earnings calendar for the company."""
    payload = await alpha_vantage_get(
        "EARNINGS_CALENDAR",
        {"symbol": alpha_vantage_symbol(symbol), "horizon": "3month"},
        api_key,
    )
    end = today + timedelta(days=finnhub.EARNINGS_LOOKAHEAD_DAYS)
    upcoming = []
    for row in _rows(payload.get("rows")):
        day = _day(row.get("reportDate"))
        if day is None or not today <= day <= end:
            continue
        upcoming.append(
            EarningsDate(
                date=day,
                hour=AV_HOURS.get(str(row.get("timeOfTheDay") or "").strip().lower()),
                eps_estimate=_number(row.get("estimate")),
            )
        )
    return min(upcoming, key=lambda entry: entry.date, default=None)


def av_trades_from(payload: dict[str, Any], today: date) -> list[InsiderTrade]:
    """Insiders' purchases and sales of common stock at a price over the window, from an
    Alpha Vantage ``INSIDER_TRANSACTIONS`` answer, newest first.

    Alpha Vantage gives no Form 4 code, only whether shares were acquired (``A``) or
    disposed of (``D``), so grants (at no price) and other securities are left out, and an
    acquisition the same insider sold on the same day, as when options are exercised and
    sold at once, is left out with that sale, since neither is an open-market trade."""
    start = today - timedelta(days=finnhub.INSIDER_DAYS)
    rows = []
    for row in _rows(payload.get("data")):
        day = _day(row.get("transaction_date"))
        side = str(row.get("acquisition_or_disposal") or "").upper()
        if day is None or day < start or side not in ("A", "D"):
            continue
        if "common" not in str(row.get("security_type") or "").lower():
            continue
        price = _positive(row.get("share_price"))
        if price is None:
            continue
        rows.append((str(row.get("executive") or ""), day, side, _number(row.get("shares")), price))
    sold_same_day = {(name, day) for name, day, side, _, _ in rows if side == "D"}
    bought_same_day = {(name, day) for name, day, side, _, _ in rows if side == "A"}
    exercised = sold_same_day & bought_same_day
    trades = []
    for name, day, side, shares, price in rows:
        if (name, day) in exercised:
            continue
        trade = _trade(name, day, None, "P" if side == "A" else "S", shares, price, start)
        if trade is not None:
            trades.append(trade)
    return sorted(trades, key=lambda trade: trade.transaction_date, reverse=True)


async def av_insider_trades(symbol: str, today: date, api_key: str) -> list[InsiderTrade]:
    """Insiders' trades over the window from Alpha Vantage. Its answer covers every year
    the company has filed (megabytes for a large company), so only the window's trades are
    kept."""

    async def fetch() -> list[InsiderTrade]:
        payload = await alpha_vantage_get(
            "INSIDER_TRANSACTIONS", {"symbol": alpha_vantage_symbol(symbol)}, api_key, keep=False
        )
        return av_trades_from(payload, today)

    return await _kept(
        f"alpha_vantage:insiders:{symbol}:{today.isoformat()}",
        api_key,
        fetch,
        lambda trades: [trade.model_dump(mode="json") for trade in trades],
        lambda raw: [InsiderTrade.model_validate(row) for row in raw],
    )


# Putting the parts together


def _attempts(symbol: str, today: date) -> dict[str, list[Attempt]]:
    """For each part (and ``price target``), the stand-ins the user's keys allow, in order."""
    fmp, eodhd, av = fmp_key(), eodhd_key(), alpha_vantage_key()
    us = symbol_kind(symbol) == "us"
    attempts: dict[str, list[Attempt]] = {name: [] for name in [*PART_PROVIDERS, "price target"]}
    if fmp is not None and us:
        attempts["analyst ratings"].append(("fmp", lambda: fmp_recommendations(symbol, fmp)))
        attempts["earnings results"].append(("fmp", lambda: fmp_earnings(symbol, fmp)))
        attempts["the earnings calendar"].append(
            ("fmp", lambda: fmp_next_earnings(symbol, today, fmp))
        )
        attempts["insider trades"].append(("fmp", lambda: fmp_insider_trades(symbol, today, fmp)))
        attempts["price target"].append(("fmp", lambda: fmp_price_target(symbol, fmp)))
    if av is not None and us:
        attempts["earnings results"].append(("alpha_vantage", lambda: av_earnings(symbol, av)))
        attempts["the earnings calendar"].append(
            ("alpha_vantage", lambda: av_next_earnings(symbol, today, av))
        )
    if eodhd is not None:
        attempts["analyst ratings"].append(
            ("eodhd", lambda: eodhd_recommendations(symbol, today, eodhd))
        )
        attempts["earnings results"].append(("eodhd", lambda: eodhd_earnings(symbol, today, eodhd)))
        attempts["the earnings calendar"].append(
            ("eodhd", lambda: eodhd_next_earnings(symbol, today, eodhd))
        )
        attempts["insider trades"].append(
            ("eodhd", lambda: eodhd_insider_trades(symbol, today, eodhd))
        )
        attempts["price target"].append(("eodhd", lambda: eodhd_price_target(symbol, eodhd)))
    if av is not None and us:
        attempts["analyst ratings"].append(
            ("alpha_vantage", lambda: av_recommendations(symbol, today, av))
        )
        attempts["insider trades"].append(
            ("alpha_vantage", lambda: av_insider_trades(symbol, today, av))
        )
        attempts["price target"].append(("alpha_vantage", lambda: av_price_target(symbol, av)))
    return attempts


async def _first(name: str, attempts: list[Attempt]) -> tuple[Any, SignalsProvider | None, bool]:
    """The first answer with something in it among ``attempts``, else the first empty one,
    with who gave it, and whether any answered at all."""
    empty: tuple[Any, SignalsProvider] | None = None
    for provider, attempt in attempts:
        try:
            found = await attempt()
        except ProviderNotConfiguredError, ProviderPlanError:
            continue
        except DataFetchError as exc:
            logger.info("%s for %s could not be fetched: %s", name, provider, exc)
            continue
        if found:
            return found, provider, True
        if empty is None:
            empty = (found, provider)
    if empty is not None:
        return empty[0], empty[1], True
    return None, None, False


def _missing(name: str, tried: bool) -> str:
    """Why a part is left out: the keys that would give it, or that the user's refused."""
    if tried:
        return f"{name}, which your keys' plans do not give for this stock"
    names = [PROVIDER_NAMES[provider] for provider in PART_PROVIDERS.get(name, ("finnhub",))]
    return f"{name}, which a {listed(names, 'or')} key would give"


async def fetch_signals(
    symbol: str, today: date, client: httpx2.AsyncClient | None = None
) -> MarketSignals:
    """Analyst ratings and price target, earnings results and dates, and insider trades
    for ``symbol``, from Finnhub and, part by part, the user's other keys.

    Raises:
        ProviderNotConfiguredError: If the user has none of the keys that give signals, or
            only a Finnhub key that is rejected.
    """
    symbol = symbol.strip().upper()
    attempts = _attempts(symbol, today)
    has_finnhub = finnhub_key() is not None
    if not has_finnhub and not any(attempts.values()):
        raise ProviderNotConfiguredError(NO_SIGNALS_KEY)
    parts: finnhub.SignalParts | None = None
    if has_finnhub:
        try:
            parts = await finnhub.fetch_signal_parts(symbol, today, client)
        except ProviderNotConfiguredError:
            if not any(attempts.values()):
                raise
    sources: list[SignalsProvider] = ["finnhub"] if parts is not None else []
    reasons: dict[str, str] = dict(parts.reasons) if parts is not None else {}
    current: dict[str, Any] = {
        "analyst ratings": None if parts is None else parts.recommendations,
        "earnings results": None if parts is None else parts.earnings,
        "the earnings calendar": None if parts is None else parts.next_earnings,
        "insider trades": None if parts is None else parts.insider_trades,
        "price target": None if parts is None else parts.price_target,
    }
    # Finnhub's answer stands, even an empty one, except a missing price target, which
    # its free plan never gives.
    calendar_known = parts is not None and parts.next_earnings_known
    wanted = [
        name
        for name, value in current.items()
        if value is None and not (name == "the earnings calendar" and calendar_known)
    ]
    found = await asyncio.gather(*(_first(name, attempts[name]) for name in wanted))
    for name, (value, provider, answered) in zip(wanted, found):
        if answered:
            current[name] = value
            reasons.pop(name, None)
            if provider is not None and value and provider not in sources:
                sources.append(provider)
        elif parts is None and name in PART_PROVIDERS:
            reasons[name] = _missing(name, bool(attempts[name]))
    if parts is None:
        reasons["insider sentiment"] = _missing("insider sentiment", False)
    notice = None
    if parts is not None and parts.abroad_hint and len(sources) == 1:
        notice = parts.abroad_hint
    elif reasons:
        notice = f"Left out: {'; '.join(reasons.values())}."
    if (
        "alpha_vantage" in sources
        and current["insider trades"]
        and (parts is None or parts.insider_trades is None)
    ):
        trades_note = (
            "Insider trades from Alpha Vantage, which does not mark how shares were bought or "
            "sold, are those at a price, less options exercised and sold the same day."
        )
        notice = trades_note if notice is None else f"{notice} {trades_note}"
    trades = current["insider trades"]
    return MarketSignals(
        symbol=symbol,
        recommendations=current["analyst ratings"] or [],
        earnings=current["earnings results"] or [],
        next_earnings=current["the earnings calendar"],
        insider_trades=trades or [],
        insider_sentiment=(parts.insider_sentiment if parts is not None else None) or [],
        price_target=current["price target"],
        insider_window=(
            None if trades is None else (today - timedelta(days=finnhub.INSIDER_DAYS), today)
        ),
        notice=notice,
        sources=sources,
    )


def stand_in_requests(symbol: str, finnhub_free: bool | None) -> dict[SignalsProvider, int]:
    """About how many requests the other keys would be sent for ``symbol``'s signals,
    before their caches: for each part Finnhub cannot give, the first key that can.

    Args:
        symbol: The stock.
        finnhub_free: Whether the user's Finnhub key is known to be on the free plan,
            whose missing price target the others are asked for; ``None`` without a
            Finnhub key, when they are asked for every part.
    """
    attempts = _attempts(symbol.strip().upper(), market_today())
    names = list(attempts) if finnhub_free is None else ["price target"] if finnhub_free else []
    # FMP's earnings answer both the results and the next report, as EODHD's calendar
    # does, and EODHD's fundamentals both the ratings and the target.
    shared: dict[tuple[SignalsProvider, str], tuple[SignalsProvider, str]] = {
        ("fmp", "the earnings calendar"): ("fmp", "earnings results"),
        ("eodhd", "the earnings calendar"): ("eodhd", "earnings results"),
        ("eodhd", "price target"): ("eodhd", "analyst ratings"),
    }
    asked: set[tuple[SignalsProvider, str]] = set()
    for name in names:
        if attempts[name]:
            provider = attempts[name][0][0]
            asked.add(shared.get((provider, name), (provider, name)))
    counts: dict[SignalsProvider, int] = {}
    for provider, _ in asked:
        counts[provider] = counts.get(provider, 0) + 1
    return counts
