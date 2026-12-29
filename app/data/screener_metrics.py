"""Market data for a user's own screener, fetched on that user's keys by their nightly
refresh.

Finnhub's free basic financials give every listed stock's market cap, valuation, margins,
growth, and 13- and 26-week returns, one request per stock. Price-history columns (momentum,
volatility, drawdown, factor betas) need daily prices, fetched through
:func:`app.data.fetcher.fetch_price_history` on whichever price-history key the user has,
cheapest first. Free plans allow only some stocks a night, so the largest are fetched
first and the pass stops once the keys' limits are reached.

What the user sees in their universe comes from their own licensed keys and the SEC's
public data.
"""

import asyncio
import logging
import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any, Literal, TypeVar

import httpx2
import pandas as pd

from app.core.text import tidy_name
from app.data.fetcher import (
    HTTP_TIMEOUT_SECONDS,
    FINNHUB_FREE_PER_MINUTE,
    DataFetchError,
    ask_order,
    FinnhubRateLimitError,
    ProviderLimitError,
    ProviderNotConfiguredError,
    SUFFIX_CURRENCIES,
    eodhd_get,
    fetch_price_history,
    finnhub_key,
    fmp_get,
    finnhub_symbol,
    finnhub_counted_ahead,
    finnhub_get,
    finnhub_requests_per_minute,
    recall_finnhub_limit,
    refusals_from_memory,
    tiingo_get,
    tiingo_symbol,
)
from app.core.credentials import current_provider_keys, use_provider_keys
from app.data.exchange_rates import fetch_exchange_rates
from app.data.universe import NON_COMMON_NAME, RequestPacer
from app.models.screener import ProviderScreenMetrics

logger = logging.getLogger(__name__)

FINNHUB_NIGHTLY_SHARE: float = 0.85
"""The share of the key's per-minute limit the nightly refresh sends: 51 a minute on the
free plan's 60, 765 on a paid plan's 900. A paid plan's refresh is that much faster, and so
cheaper, since a refresh is paid for by its time on the server. Until Finnhub's first
answer reports the key's limit, the refresh sends at the free plan's pace."""

FINNHUB_THROTTLED_SHARE: float = 0.7
"""What the pace is cut to, as a share, each time Finnhub answers that the limit was
reached anyway, as a plan whose fundamentals allow less than its market data might."""

FINNHUB_WORKERS: int = 16
"""Finnhub requests in flight at once, enough for a paid plan's pace; the pacer keeps them
within the minute's limit, so on the free plan most of them wait."""

FINNHUB_REFUSED_MINUTES: int = 30
"""How many minutes a nightly refresh waits out Finnhub's limit while it refuses every
request. A stock refused at the minute's limit is asked again the next minute, as often as
it takes; the limit resets each minute, so half an hour of nothing but refusals means one
that cannot be waited out (the key spent elsewhere, or a daily cap), and only then is a
stock still refused left out, with a warning naming it."""

HISTORY_WORKERS: int = 6
"""Price histories asked of one key at a time; its pace in :data:`HISTORY_PER_MINUTE`
keeps them within its plan's limit a minute."""

HISTORY_PER_MINUTE: dict[str, int] = {
    "tiingo": 150,
    "fmp": 250,
    "eodhd": 800,
    "alpha_vantage": 60,
}
"""Price histories asked of each key a minute, under the lowest paid plan's limit, so a
paid key is never cut off for the night by asking too fast: Tiingo's Power plan allows
10,000 an hour (166 a minute), FMP's Starter 300 a minute, every EODHD plan 1,000, and
Alpha Vantage's smallest premium plan 75. A free plan's daily or hourly limit stops its
key long before its pace matters."""

HISTORY_GIVE_UP_AFTER: int = 25
"""Price histories that may fail in a row before the pass stops, taking the user's
price-history keys to have reached their plans' limits for the night."""

PERCENT, MILLIONS, PLAIN = 0.01, 1e6, 1.0
FIELDS: dict[str, tuple[str, float]] = {
    "market_cap": ("marketCapitalization", MILLIONS),
    "pe_ratio": ("peTTM", PLAIN),
    "forward_pe": ("forwardPE", PLAIN),
    "price_to_sales": ("psTTM", PLAIN),
    "ev_to_ebitda": ("evEbitdaTTM", PLAIN),
    "gross_margin": ("grossMarginTTM", PERCENT),
    "operating_margin": ("operatingMarginTTM", PERCENT),
    "net_margin": ("netProfitMarginTTM", PERCENT),
    "return_on_equity": ("roeTTM", PERCENT),
    "revenue_growth": ("revenueGrowthTTMYoy", PERCENT),
    "earnings_growth": ("epsGrowthTTMYoy", PERCENT),
    "return_3m": ("13WeekPriceReturnDaily", PERCENT),
    "return_6m": ("26WeekPriceReturnDaily", PERCENT),
    "return_1w": ("5DayPriceReturnDaily", PERCENT),
    "return_52w": ("52WeekPriceReturnDaily", PERCENT),
    "week_52_high": ("52WeekHigh", PLAIN),
    "volatility_3m": ("3MonthADReturnStd", PERCENT),
    "beta": ("beta", PLAIN),
    "average_volume": ("3MonthAverageTradingVolume", MILLIONS),
}
"""The Finnhub basic financials field each :class:`ProviderScreenMetrics` field comes
from, and the factor converting it: Finnhub gives ratios in percent and totals in
millions."""


ETF_EXCHANGES: dict[str, str] = {
    "ARCX": "NYSE Arca",
    "BATS": "Cboe BZX",
    "XNAS": "Nasdaq",
    "XNYS": "NYSE",
    "XASE": "NYSE American",
}
"""Exchanges whose ETFs are screened, by the market identifier code Finnhub gives, and the
name shown; ETFs traded over the counter are not."""

SYMBOL_LIST_TIMEOUT_SECONDS: float = 120.0
"""Time allowed for Finnhub's list of every US symbol, about 7 MB."""


@dataclass(frozen=True)
class EtfListing:
    """An exchange-traded fund listed on a US exchange, from Finnhub's symbol list."""

    symbol: str
    name: str
    exchange: str


def parse_etf_listings(rows: Any) -> list[EtfListing]:
    """The exchange-listed ETFs in Finnhub's list of US symbols, whose ``type`` is ``ETP``
    (exchange-traded products: ETFs, and the exchange-traded notes beside them)."""
    found: dict[str, EtfListing] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("type") != "ETP":
            continue
        symbol = str(row.get("symbol") or "").strip().upper()
        exchange = ETF_EXCHANGES.get(str(row.get("mic") or ""))
        if not symbol or exchange is None or not symbol.isalpha() or len(symbol) > 5:
            continue
        name = tidy_name(str(row.get("description") or symbol).strip())
        found[symbol] = EtfListing(symbol=symbol, name=name, exchange=exchange)
    return sorted(found.values(), key=lambda listing: listing.symbol)


NON_COMMON_TYPES: frozenset[str] = frozenset(
    {"Preference", "Preferred", "PFD", "Unit", "Right", "Warrant", "Equity WRT", "Receipt"}
)
"""Finnhub's security types for listings that are not common shares."""

NON_COMMON_DESCRIPTION: re.Pattern[str] = re.compile(
    r"\bpfd\b|\bpref\b|depositary|\bdep\b|convertible", re.IGNORECASE
)
"""Words in Finnhub's description of a listing, beyond :data:`NON_COMMON_NAME`, that mark
preferred or depositary shares, as Finnhub abbreviates them."""


def parse_non_common(rows: Any) -> set[str]:
    """The symbols in Finnhub's list of US symbols that are not common shares: preferreds
    (such as Alphabet's depositary shares GOOGM, under the company's own name in the
    SEC's list), units, rights, and warrants, by their type or their description. An
    ADR of common shares counts as common."""
    found: set[str] = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol") or "").strip().upper()
        kind = str(row.get("type") or "")
        description = str(row.get("description") or "")
        if symbol and (
            kind in NON_COMMON_TYPES
            or NON_COMMON_NAME.search(description)
            or NON_COMMON_DESCRIPTION.search(description)
        ):
            # The SEC writes share classes with a dash, Finnhub with a dot.
            found.add(symbol.replace(".", "-"))
    return found


async def fetch_non_common() -> set[str]:
    """The US listings Finnhub describes as something other than common shares, on the
    user's key: one request.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
        DataFetchError: If Finnhub fails.
    """
    api_key = finnhub_key()
    if api_key is None:
        raise ProviderNotConfiguredError("The nightly refresh needs your Finnhub key.")
    async with httpx2.AsyncClient(
        timeout=SYMBOL_LIST_TIMEOUT_SECONDS, follow_redirects=True
    ) as client:
        rows = await finnhub_get("stock/symbol", {"exchange": "US"}, api_key, client)
    return parse_non_common(rows)


async def fetch_etf_listings() -> list[EtfListing]:
    """Every ETF on a US exchange, from Finnhub's free list of US symbols on the user's
    key: one request.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
        DataFetchError: If Finnhub fails.
    """
    api_key = finnhub_key()
    if api_key is None:
        raise ProviderNotConfiguredError("The nightly refresh needs your Finnhub key.")
    async with httpx2.AsyncClient(
        timeout=SYMBOL_LIST_TIMEOUT_SECONDS, follow_redirects=True
    ) as client:
        rows = await finnhub_get("stock/symbol", {"exchange": "US"}, api_key, client)
    return parse_etf_listings(rows)


def _number(value: object) -> float | None:
    """``value`` as a finite float, or ``None``."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def year_drawdown(values: Mapping[str, Any]) -> float | None:
    """The fall from Finnhub's 52-week high to its 52-week low, as a negative fraction,
    when the low came after the high: then it is the year's deepest drawdown (from
    intraday prices, so a little deeper than over closes). ``None`` when the low came
    first, since a deeper fall may then lie between other highs and lows, or when either
    price or date is missing."""
    high, low = _number(values.get("52WeekHigh")), _number(values.get("52WeekLow"))
    try:
        high_on = date.fromisoformat(str(values.get("52WeekHighDate")))
        low_on = date.fromisoformat(str(values.get("52WeekLowDate")))
    except ValueError:
        return None
    if high is None or low is None or high <= 0 or low <= 0 or low_on <= high_on:
        return None
    return min(low / high - 1.0, 0.0)


def parse_screen_metrics(payload: Any) -> ProviderScreenMetrics | None:
    """Read Finnhub's basic financials; ``None`` when they hold no market cap."""
    values = payload.get("metric") if isinstance(payload, dict) else None
    if not isinstance(values, dict):
        return None
    fields: dict[str, float] = {}
    for name, (source, factor) in FIELDS.items():
        number = _number(values.get(source))
        if number is not None:
            fields[name] = number * factor
    price_to_fcf = _number(values.get("pfcfShareTTM"))
    if price_to_fcf is not None and price_to_fcf > 0:
        fields["fcf_yield"] = 1 / price_to_fcf
    if (drawdown := year_drawdown(values)) is not None:
        fields["drawdown_52w"] = drawdown
    if fields.get("market_cap", 0.0) <= 0:
        return None
    answered = payload.get("symbol")
    home = str(answered) if isinstance(answered, str) and "." in answered else None
    return ProviderScreenMetrics.model_validate(fields | {"home_listing": home})


def home_currency(listing: str) -> str | None:
    """The currency of a listing abroad, e.g. TWD for 2330.TW, from its suffix; ``None``
    for a suffix :data:`SUFFIX_CURRENCIES` does not know."""
    return SUFFIX_CURRENCIES.get(listing.rsplit(".", 1)[-1].upper())


def in_dollars(
    metrics: ProviderScreenMetrics, rates: Mapping[str, float]
) -> ProviderScreenMetrics | None:
    """``metrics`` with a market cap in US dollars.

    For a foreign company's US listing, Finnhub answers with its home market's figures: the
    market cap in the home currency (TSM's in Taiwan dollars, a thousand times too large
    if read as dollars) and the volume in home shares, which are not the US listing's
    (one TSM ADR is five shares in Taipei). The market cap is converted at ``rates`` (US
    dollars per unit) and the volume dropped, so the dollar volume comes from the US
    listing's own prices. Ratios, margins, growth, and returns need no conversion.

    Returns:
        The metrics, or ``None`` when the home currency or its rate is unknown, since a
        market cap in the wrong currency would rank and filter the stock wrongly.
    """
    if metrics.home_listing is None:
        return metrics
    currency = home_currency(metrics.home_listing)
    rate = None if currency is None else rates.get(currency)
    if rate is None or metrics.market_cap is None:
        logger.info("No dollar rate for %s's market cap; it is left out.", metrics.home_listing)
        return None
    return metrics.model_copy(
        update={"market_cap": metrics.market_cap * rate, "average_volume": None}
    )


T = TypeVar("T")


FINNHUB_COUNTED_TOGETHER: int = 10
"""How many requests a refresh paced through the minute counts against it at a time: few
enough to leave the rest of the minute to the user's own pages."""


async def _paced_finnhub(
    symbols: Iterable[str],
    path: str,
    params: dict[str, str],
    parse: Callable[[Any], T | None],
) -> dict[str, T]:
    """Ask Finnhub's ``path`` about each of ``symbols`` on the user's key, paced at
    :data:`FINNHUB_NIGHTLY_SHARE` of the key's limit as Finnhub reports it, keeping what
    ``parse`` reads from each answer. A stock refused at the minute's limit waits for the
    limit to reset and is asked again, as often as it takes, unless Finnhub has refused
    every request for :data:`FINNHUB_REFUSED_MINUTES`. Stocks Finnhub does not cover, or
    fails on, are left out.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
    """
    api_key = finnhub_key()
    if api_key is None:
        raise ProviderNotConfiguredError("The nightly refresh needs your Finnhub key.")
    queue: asyncio.Queue[str] = asyncio.Queue()
    for symbol in symbols:
        queue.put_nowait(symbol)
    asking = queue.qsize()
    await recall_finnhub_limit(api_key)
    pacer = RequestPacer(finnhub_requests_per_minute(api_key, FINNHUB_NIGHTLY_SHARE))
    # The most this refresh sends a minute, lowered each time Finnhub says it was too many.
    ceiling: float = float("inf")
    found: dict[str, T] = {}
    loop = asyncio.get_running_loop()
    # When Finnhub last answered anything but a refusal at its limit, on the loop's clock.
    last_answer = loop.time()

    def follow_plan() -> None:
        """Set the pace from the key's limit as Finnhub last reported it."""
        rate = min(finnhub_requests_per_minute(api_key, FINNHUB_NIGHTLY_SHARE), ceiling)
        if rate != pacer.per_minute:
            pacer.set_rate(max(int(rate), 1))

    async def one(symbol: str, client: httpx2.AsyncClient) -> None:
        nonlocal ceiling, last_answer
        query = {"symbol": finnhub_symbol(symbol)} | params
        while True:
            follow_plan()
            await pacer.wait()
            try:
                with refusals_from_memory():
                    payload = await finnhub_get(path, query, api_key, client)
            except FinnhubRateLimitError as exc:
                ceiling = throttled_ceiling(round(pacer.per_minute))
                if loop.time() - last_answer >= FINNHUB_REFUSED_MINUTES * 60:
                    logger.warning(
                        "Finnhub refused every request for %d minutes; %s is left out.",
                        FINNHUB_REFUSED_MINUTES,
                        symbol,
                    )
                    return
                # The minute's limit resets: wait for it, then ask again.
                await asyncio.sleep(exc.retry_after or 60)
                continue
            except ProviderNotConfiguredError:
                raise
            except DataFetchError as exc:
                last_answer = loop.time()
                logger.debug("No Finnhub %s for %s: %s", path, symbol, exc)
                return
            last_answer = loop.time()
            parsed = parse(payload)
            if parsed is not None:
                found[symbol] = parsed
            return

    async def worker(client: httpx2.AsyncClient) -> None:
        while not queue.empty():
            await one(queue.get_nowait(), client)

    async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS) as client:
        with finnhub_counted_ahead(api_key, asking, FINNHUB_COUNTED_TOGETHER):
            await asyncio.gather(*(worker(client) for _ in range(FINNHUB_WORKERS)))
    return found


def parse_etf_metrics(payload: Any) -> ProviderScreenMetrics | None:
    """Read Finnhub's basic financials of an ETF: its returns, volatility, beta, volume, and
    52-week high, which it gives for ETFs as for stocks, with no market cap or company
    figures. ``None`` without an average volume, since then it cannot be judged liquid."""
    values = payload.get("metric") if isinstance(payload, dict) else None
    if not isinstance(values, dict):
        return None
    fields: dict[str, float] = {}
    for name in (
        "return_3m",
        "return_6m",
        "return_52w",
        "volatility_3m",
        "beta",
        "average_volume",
    ):
        source, factor = FIELDS[name]
        number = _number(values.get(source))
        if number is not None:
            fields[name] = number * factor
    high = _number(values.get("52WeekHigh"))
    if high is not None and high > 0:
        fields["week_52_high"] = high
    if (drawdown := year_drawdown(values)) is not None:
        fields["drawdown_52w"] = drawdown
    if fields.get("average_volume", 0.0) <= 0:
        return None
    return ProviderScreenMetrics.model_validate(fields)


async def fetch_etf_metrics(symbols: Iterable[str]) -> dict[str, ProviderScreenMetrics]:
    """Finnhub's metrics for each of the ETFs ``symbols`` it has them for, on the user's
    key, one request each.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
    """
    return await _paced_finnhub(symbols, "stock/metric", {"metric": "all"}, parse_etf_metrics)


async def fetch_screen_metrics(symbols: Iterable[str]) -> dict[str, ProviderScreenMetrics]:
    """Finnhub's metrics for each of ``symbols`` it has them for, on the user's key; about
    80 minutes for 4,000 stocks.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
    """
    found = await _paced_finnhub(symbols, "stock/metric", {"metric": "all"}, parse_screen_metrics)
    return await all_in_dollars(found)


async def all_in_dollars(
    found: Mapping[str, ProviderScreenMetrics],
) -> dict[str, ProviderScreenMetrics]:
    """Each of ``found``, metrics by the symbol asked about, with its market cap in US
    dollars (:func:`in_dollars`), fetching each home currency's rate once. Those whose
    currency has no rate are left out."""
    asked: dict[str, ProviderScreenMetrics] = {}
    for symbol, metrics in found.items():
        # A US share class such as BRK.B comes back as asked; only another listing is abroad.
        same = metrics.home_listing == finnhub_symbol(symbol)
        asked[symbol] = metrics.model_copy(update={"home_listing": None}) if same else metrics
    currencies = {
        currency
        for metrics in asked.values()
        if metrics.home_listing and (currency := home_currency(metrics.home_listing))
    }
    rates = await fetch_exchange_rates(currencies - {"USD"}) if currencies else {}
    rates["USD"] = 1.0
    converted = {symbol: in_dollars(metrics, rates) for symbol, metrics in asked.items()}
    return {symbol: metrics for symbol, metrics in converted.items() if metrics is not None}


FINNHUB_BURST_PER_SECOND: int = 25
"""The most Finnhub requests a burst starts in a second, under Finnhub's limit of 30 a
second on every plan, so a minute's allowance goes out in seconds without passing it."""

MetricKind = Literal["stock", "etf"]
"""Whether a burst asks for a stock's basic financials or an ETF's."""


@dataclass(frozen=True)
class FinnhubBurst:
    """What one burst of basic-financials requests found."""

    found: dict[str, ProviderScreenMetrics]
    """Metrics by symbol, for those Finnhub had them for, read but not yet in dollars."""
    done: list[str]
    """The symbols answered (with metrics or not), or given up on after being refused at
    the limit in :data:`FINNHUB_REFUSED_MINUTES` bursts: none is asked again."""
    retry: list[str]
    """The symbols Finnhub refused at the minute's limit, to ask again next burst."""
    throttled: bool
    """Whether Finnhub answered that the minute's limit was reached, so the burst stopped
    early and later bursts send fewer."""


async def fetch_metrics_burst(
    symbols: Sequence[str], kind: MetricKind, allowance: int, retries: Mapping[str, int]
) -> FinnhubBurst:
    """Ask Finnhub's basic financials about the first ``allowance`` of ``symbols``, on the
    user's key: one minute's share of a nightly refresh run in bursts.

    The requests start no faster than :data:`FINNHUB_BURST_PER_SECOND`, up to
    :data:`FINNHUB_WORKERS` at once, in the order given. When Finnhub answers that the
    minute's limit was reached anyway, no further request is sent: the symbol refused is
    put back to ask first in the next burst, a minute later, as the refresh run whole waits
    a minute, as often as it takes. Only when ``retries`` shows it was refused in
    :data:`FINNHUB_REFUSED_MINUTES` bursts already, each the first request of its minute,
    so that Finnhub refused every request for that long, is it left out, with a warning. A
    stock Finnhub does not cover, or fails on, is left out.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
    """
    api_key = finnhub_key()
    if api_key is None:
        raise ProviderNotConfiguredError("The nightly refresh needs your Finnhub key.")
    parse = parse_screen_metrics if kind == "stock" else parse_etf_metrics
    queue: asyncio.Queue[str] = asyncio.Queue()
    for symbol in symbols[: max(allowance, 0)]:
        queue.put_nowait(symbol)
    asking = queue.qsize()
    pacer = RequestPacer(FINNHUB_BURST_PER_SECOND * 60)
    found: dict[str, ProviderScreenMetrics] = {}
    done: list[str] = []
    retry: list[str] = []
    throttled = False

    async def one(symbol: str, client: httpx2.AsyncClient) -> None:
        nonlocal throttled
        await pacer.wait()
        if throttled:
            # Not sent: it waits in the queue for the next burst.
            return
        try:
            query = {"symbol": finnhub_symbol(symbol), "metric": "all"}
            with refusals_from_memory():
                payload = await finnhub_get("stock/metric", query, api_key, client)
        except FinnhubRateLimitError:
            throttled = True
            if retries.get(symbol, 0) >= FINNHUB_REFUSED_MINUTES - 1:
                logger.warning(
                    "Finnhub refused every request for %d minutes; %s is left out.",
                    FINNHUB_REFUSED_MINUTES,
                    symbol,
                )
                done.append(symbol)
            else:
                retry.append(symbol)
            return
        except ProviderNotConfiguredError:
            raise
        except DataFetchError as exc:
            logger.debug("No Finnhub metrics for %s: %s", symbol, exc)
            done.append(symbol)
            return
        parsed = parse(payload)
        if parsed is not None:
            found[symbol] = parsed
        done.append(symbol)

    async def worker(client: httpx2.AsyncClient) -> None:
        while not throttled and not queue.empty():
            await one(queue.get_nowait(), client)

    async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS) as client:
        with finnhub_counted_ahead(api_key, asking, asking):
            await asyncio.gather(*(worker(client) for _ in range(FINNHUB_WORKERS)))
    return FinnhubBurst(found=found, done=done, retry=retry, throttled=throttled)


def throttled_ceiling(rate: int) -> int:
    """The most a burst sends after Finnhub refused one sent at ``rate`` a minute: cut to
    :data:`FINNHUB_THROTTLED_SHARE` of it, but never below the free plan's pace, as for a
    refresh run whole."""
    slowest = math.floor(FINNHUB_FREE_PER_MINUTE * FINNHUB_NIGHTLY_SHARE)
    return max(slowest, math.floor(rate * FINNHUB_THROTTLED_SHARE))


def parse_quote_price(payload: Any) -> float | None:
    """The current price in a Finnhub quote; ``None`` for its all-zero answer."""
    price = _number(payload.get("c")) if isinstance(payload, dict) else None
    return price if price is not None and price > 0 else None


async def fetch_quote_prices(symbols: Iterable[str]) -> dict[str, float]:
    """The current price of each of ``symbols``, from Finnhub quotes on the user's key.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
    """
    return await _paced_finnhub(symbols, "quote", {}, parse_quote_price)


SNAPSHOT_MAX_AGE: timedelta = timedelta(days=5)
"""How old Tiingo's latest session may be for its snapshot to be used: older, as when
Tiingo has stopped updating, it is left out and Finnhub's quotes give every price."""


async def fetch_last_prices() -> dict[str, float]:
    """The latest price of every US stock and ETF Tiingo has one for, from its IEX
    snapshot on the user's Tiingo key, by the symbol as Tiingo names it
    (:func:`app.data.fetcher.tiingo_symbol`); empty without a Tiingo key or when Tiingo
    does not answer.

    The snapshot is one request (about 1 MB compressed) and names no ticker, so it counts
    toward none of the different symbols a free plan allows a month. Tiingo's last price is
    the session's close once the market has closed. Only symbols that traded in the latest
    session Tiingo has are kept, so no price is older than a Finnhub quote's would be.
    """
    api_key = current_provider_keys().tiingo
    if api_key is None:
        return {}
    try:
        payload = await tiingo_get("iex/", {}, api_key.get_secret_value())
    except DataFetchError as exc:
        logger.warning("Tiingo's price snapshot is left out: %s", exc)
        return {}
    return parse_last_prices(payload, datetime.now().astimezone())


def parse_last_prices(payload: Any, now: datetime) -> dict[str, float]:
    """The prices in Tiingo's IEX snapshot from its latest session, by Tiingo's symbol;
    empty when that session is more than :data:`SNAPSHOT_MAX_AGE` before ``now``."""
    if not isinstance(payload, list):
        return {}
    dated: list[tuple[date, str, float]] = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        price = _number(row.get("tngoLast"))
        ticker, stamp = row.get("ticker"), row.get("timestamp")
        if price is None or price <= 0 or not isinstance(ticker, str) or not isinstance(stamp, str):
            continue
        try:
            day = datetime.fromisoformat(stamp).date()
        except ValueError:
            continue
        dated.append((day, tiingo_symbol(ticker), price))
    latest = max((day for day, _, _ in dated), default=None)
    if latest is None or latest < (now - SNAPSHOT_MAX_AGE).date():
        return {}
    return {ticker: price for day, ticker, price in dated if day == latest}


FMP_EXCHANGES: tuple[str, ...] = ("NASDAQ", "NYSE", "AMEX")
"""The US exchanges whose every quote a paid FMP plan gives in one request each."""


def parse_eodhd_bulk(payload: Any, now: datetime) -> dict[str, float]:
    """The closes in EODHD's bulk answer for a US exchange's latest day, by Tiingo's symbol;
    empty when that day is more than :data:`SNAPSHOT_MAX_AGE` before ``now``."""
    dated: list[tuple[date, str, float]] = []
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            continue
        price, code = _number(row.get("close")), row.get("code")
        try:
            day = date.fromisoformat(str(row.get("date") or "")[:10])
        except ValueError:
            continue
        if price is None or price <= 0 or not isinstance(code, str) or not code:
            continue
        dated.append((day, tiingo_symbol(code), price))
    latest = max((day for day, _, _ in dated), default=None)
    if latest is None or latest < (now - SNAPSHOT_MAX_AGE).date():
        return {}
    return {ticker: price for day, ticker, price in dated if day == latest}


def parse_fmp_exchange_quotes(payload: Any) -> dict[str, float]:
    """The prices in FMP's quotes of a whole exchange, by Tiingo's symbol."""
    prices: dict[str, float] = {}
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            continue
        price, symbol = _number(row.get("price")), row.get("symbol")
        if price is not None and price > 0 and isinstance(symbol, str) and symbol:
            prices[tiingo_symbol(symbol)] = price
    return prices


async def fetch_bulk_last_prices() -> dict[str, float]:
    """The latest price of every US stock and ETF from a paid EODHD or FMP plan, where
    Tiingo's snapshot is not had: EODHD's bulk end-of-day prices for the US (one request,
    which its free plan refuses with "Bulk requests are prohibited for free users",
    December 9, 2026), else FMP's quotes of each US exchange (one request each, a paid
    plan's). A refusal is remembered for the key for a day. Written from each provider's
    documentation and untested against paid keys; empty when neither answers."""
    keys = current_provider_keys()
    now = datetime.now().astimezone()
    if keys.eodhd is not None:
        try:
            payload = await eodhd_get("eod-bulk-last-day/US", {}, keys.eodhd.get_secret_value())
            if found := parse_eodhd_bulk(payload, now):
                return found
        except DataFetchError as exc:
            logger.info("EODHD's bulk prices are left out: %s", exc)
    if keys.fmp is not None:
        prices: dict[str, float] = {}
        for exchange in FMP_EXCHANGES:
            try:
                payload = await fmp_get(
                    "batch-exchange-quote",
                    {"exchange": exchange, "short": "true"},
                    keys.fmp.get_secret_value(),
                    None,
                )
            except DataFetchError as exc:
                logger.info("FMP's quotes of %s are left out: %s", exchange, exc)
                break
            prices |= parse_fmp_exchange_quotes(payload)
        return prices
    return {}


async def fetch_histories(
    symbols: Iterable[str], start: date, limits: Mapping[Any, int | None] | None = None
) -> dict[str, pd.DataFrame]:
    """Daily ``Close`` and ``Volume`` since ``start`` for as many of ``symbols`` as the
    user's price-history keys allow tonight, in the order given.

    With ``limits``, each price-history key named fetches on its own, cheapest first, up
    to its limit (``None`` for as many as its plan answers), taking the symbols the keys
    before it did not get; one request is counted per symbol tried. Without, the keys
    answer together, cheapest first, for every symbol. Without any price-history key,
    nothing is fetched.
    """
    histories: dict[str, pd.DataFrame] = {}
    wanted = list(symbols)
    if limits is None:
        await _fetch_into(histories, wanted, start, None)
        return histories
    keys = current_provider_keys()
    try:
        for provider, limit in ask_order(list(limits.items()), "history:us"):
            if getattr(keys, provider, None) is None:
                continue
            # This key alone: no other key answers in its turn.
            use_provider_keys(
                replace(
                    keys,
                    tiingo=keys.tiingo if provider == "tiingo" else None,
                    fmp=keys.fmp if provider == "fmp" else None,
                    eodhd=keys.eodhd if provider == "eodhd" else None,
                    alpha_vantage=keys.alpha_vantage if provider == "alpha_vantage" else None,
                    # Finnhub's candles only in its own turn, a paid plan's the user chose,
                    # so another key's misses do not fall to it.
                    finnhub=keys.finnhub if provider == "finnhub" else None,
                )
            )
            left = [symbol for symbol in wanted if symbol not in histories]
            await _fetch_into(histories, left, start, limit, provider)
    finally:
        use_provider_keys(keys)
    return histories


async def _fetch_into(
    histories: dict[str, pd.DataFrame],
    symbols: list[str],
    start: date,
    limit: int | None,
    provider: str | None = None,
) -> None:
    """Add to ``histories`` the histories of ``symbols`` the current keys answer, trying at
    most ``limit`` of them, in order, and stopping once a key's limit for the night is
    reached or :data:`HISTORY_GIVE_UP_AFTER` fail in a row.

    One key on its own (``provider``) is asked :data:`HISTORY_WORKERS` at a time, paced
    under :data:`HISTORY_PER_MINUTE`, so a paid plan's thousands of histories take minutes
    rather than most of an hour; a free plan reaches its limit as soon as before. The keys
    answering together are asked one at a time.
    """
    cutoff = pd.Timestamp(start)
    who = provider or "the price-history keys"
    pace = HISTORY_PER_MINUTE.get(provider) if provider is not None else None
    if provider == "finnhub" and (key := finnhub_key()) is not None:
        # A paid plan's own limit, as Finnhub reports it, shared with nothing else now:
        # the refresh's metrics are done by the time histories are fetched.
        await recall_finnhub_limit(key)
        pace = finnhub_requests_per_minute(key, FINNHUB_NIGHTLY_SHARE)
    pacer = RequestPacer(pace) if pace is not None else None
    taken = failures = 0
    stopped = False

    def stop(message: str, *args: object) -> None:
        nonlocal stopped
        if not stopped:
            logger.info(message, *args)
        stopped = True

    # The symbols this key may try: no more than its limit, claimed in order.
    allowed = len(symbols) if limit is None else min(limit, len(symbols))

    async def fetch_one() -> None:
        nonlocal taken, failures
        # Claimed before any wait, so the symbols are tried in order.
        symbol = symbols[taken]
        taken += 1
        if pacer is not None:
            await pacer.wait()
        if stopped:
            return
        try:
            frame = await fetch_price_history(symbol, "2y", "1d")
        except ProviderNotConfiguredError:
            stop("No key for %s, so it fetches no price histories.", who)
            return
        except ProviderLimitError:
            stop("%s's plan reached its limit for now after %d price histories.", who, taken - 1)
            return
        except DataFetchError as exc:
            failures += 1
            logger.debug("No price history for %s: %s", symbol, exc)
            if failures >= HISTORY_GIVE_UP_AFTER:
                stop(
                    "Price histories on %s failed %d times in a row, so its plan's limit is "
                    "taken to be reached.",
                    who,
                    failures,
                )
            return
        failures = 0
        index = pd.DatetimeIndex(frame.index)
        if index.tz is not None:
            index = index.tz_localize(None)
        window = frame.set_axis(index)[["Close", "Volume"]]
        window = window[window.index >= cutoff]
        if not window.empty:
            histories[symbol] = window

    async def worker() -> None:
        while not stopped and taken < allowed:
            await fetch_one()

    await asyncio.gather(*(worker() for _ in range(HISTORY_WORKERS if pacer is not None else 1)))
    if not stopped and limit is not None and taken >= limit and len(symbols) > limit:
        logger.info("%s reached its limit of %d price histories.", who, limit)
