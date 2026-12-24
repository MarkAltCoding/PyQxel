"""Tests for Finnhub as a market data provider and as the source of analyst ratings,
earnings, and insider trades.

Finnhub is reached through a mock transport, so no test touches the network.
"""

from collections.abc import Callable, Iterable, Iterator
from datetime import date, timedelta
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.v1.endpoints import search as search_route
from app.api.v1.endpoints import signals as signals_route
from app.core.credentials import ProviderKeys, use_provider_keys
from app.data import fetcher, finnhub, usage
from app.data.fetcher import (
    DataFetchError,
    FinnhubRateLimitError,
    ProviderNotConfiguredError,
    ProviderPlanError,
    SymbolNotFoundError,
    available_providers,
    fetch_price_history,
    fetch_quote,
    fetch_ticker_info,
    finnhub_free_covers,
    finnhub_get,
)
from app.data.finnhub import fetch_company_metrics, fetch_signals, search_symbols
from app.data.sec_edgar import CompanyNotFoundError
from app.main import app
from app.models.fundamentals import Financials
from app.models.screener import SearchMatch
from app.models.signals import InsiderTrade, MarketSignals
from app.models.stock import TickerInfo
from app.stats.signals import signals_context, summarize_insiders, summarize_signals
from tests.financials import flow, sample_financials

KEY = "fh-user-key"
TODAY = date(2026, 10, 22)

Answer = Callable[[httpx2.Request], httpx2.Response]

QUOTE = {"c": 150.0, "d": 1.5, "dp": 1.0, "h": 151.0, "l": 148.0, "o": 149.0, "pc": 148.5, "t": 1}
PROFILE = {
    "name": "Apple Inc",
    "currency": "USD",
    "exchange": "NASDAQ NMS - GLOBAL MARKET",
    "finnhubIndustry": "Technology",
    "marketCapitalization": 3_000_000.0,
    "ticker": "AAPL",
}
RECOMMENDATIONS = [
    {"period": "2026-09-01", "strongBuy": 9, "buy": 20, "hold": 6, "sell": 1, "strongSell": 0},
    {"period": "2026-10-01", "strongBuy": 10, "buy": 21, "hold": 5, "sell": 1, "strongSell": 0},
]
EARNINGS = [
    {"period": "2026-06-30", "actual": 1.6, "estimate": 1.5, "surprise": 0.1,
     "surprisePercent": 6.6667, "year": 2026, "quarter": 3},
    {"period": "2026-03-31", "actual": 1.4, "estimate": 1.5, "surprise": -0.1,
     "surprisePercent": -6.6667, "year": 2026, "quarter": 2},
]  # fmt: skip
CALENDAR = {
    "earningsCalendar": [
        {"date": "2026-10-30", "hour": "amc", "epsEstimate": 1.7, "revenueEstimate": 1.2e11,
         "quarter": 4, "year": 2026, "symbol": "AAPL"},
    ]
}  # fmt: skip
INSIDERS = {
    "data": [
        {"name": "Cook Timothy", "change": -50_000, "transactionDate": "2026-10-01",
         "filingDate": "2026-10-03", "transactionCode": "S", "transactionPrice": 150.0},
        {"name": "DOE JANE", "change": 1_000, "transactionDate": "2026-09-15",
         "transactionCode": "P", "transactionPrice": 140.0},
        {"name": "Grant Person", "change": 9_000, "transactionDate": "2026-09-10",
         "transactionCode": "A", "transactionPrice": 0},
        {"name": "Old Seller", "change": -10, "transactionDate": "2026-01-01",
         "transactionCode": "S", "transactionPrice": 100.0},
    ],
    "symbol": "AAPL",
}  # fmt: skip

SENTIMENT = {
    "data": [
        {"symbol": "AAPL", "year": 2026, "month": 8, "change": -5000, "mspr": -40.5},
        {"symbol": "AAPL", "year": 2026, "month": 9, "change": 1200, "mspr": 25.0},
    ],
    "symbol": "AAPL",
}
METRIC = {
    "metric": {
        "52WeekHigh": 348.15, "52WeekHighDate": "2026-10-13", "52WeekLow": 243.42,
        "52WeekLowDate": "2026-01-20", "beta": 1.1, "peTTM": 39.0, "forwardPE": 31.2,
        "grossMarginTTM": 48.65, "dividendYieldIndicatedAnnual": 0.5, "epsTTM": 6.4,
        "dividendIndicatedAnnual": 1.04,
        "marketCapitalization": 5030228.5, "10DayAverageTradingVolume": 39.4,
        "totalDebt/totalEquityQuarterly": 0.78, "evEbitdaTTM": None,
    },
    "metricType": "all",
    "series": {},
    "symbol": "AAPL",
}  # fmt: skip
SEARCH = {
    "count": 3,
    "result": [
        {"description": "APPLE INC", "displaySymbol": "AAPL", "symbol": "AAPL",
         "type": "Common Stock"},
        {"description": "Berkshire Hathaway Inc", "displaySymbol": "BRK.B", "symbol": "BRK.B",
         "type": "Common Stock"},
        {"description": "SPDR S&P 500 ETF Trust", "displaySymbol": "SPY", "symbol": "SPY",
         "type": "ETP"},
    ],
}  # fmt: skip

PRICE_TARGET = {
    "lastUpdated": "2026-12-05 00:00:00",
    "numberAnalysts": 41,
    "symbol": "AAPL",
    "targetHigh": 400.0,
    "targetLow": 240.0,
    "targetMean": 330.5,
    "targetMedian": 335.0,
}
"""Finnhub's documented sample of a paid plan's price target; untested against a paid key."""

ROUTES: dict[str, Any] = {
    "stock/insider-sentiment": SENTIMENT,
    "stock/price-target": PRICE_TARGET,
    "stock/metric": METRIC,
    "stock/peers": ["AAPL", "DELL", "HPQ"],
    "search": SEARCH,
    "quote": QUOTE,
    "stock/profile2": PROFILE,
    "stock/recommendation": RECOMMENDATIONS,
    "stock/earnings": EARNINGS,
    "calendar/earnings": CALENDAR,
    "stock/insider-transactions": INSIDERS,
}


def _finnhub(
    overrides: dict[str, Answer] | None = None,
) -> tuple[httpx2.AsyncClient, list[httpx2.Request]]:
    """A client routed to a fake Finnhub serving :data:`ROUTES`, and the requests it saw."""
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        path = request.url.path.removeprefix("/api/v1/")
        if overrides and path in overrides:
            return overrides[path](request)
        return httpx2.Response(200, json=ROUTES[path])

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler)), requests


def _paths(requests: list[httpx2.Request]) -> list[str]:
    return [request.url.path.removeprefix("/api/v1/") for request in requests]


@pytest.fixture(autouse=True)
def finnhub_only(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Act as a user with only a Finnhub key."""
    fetcher.clear_alpha_vantage_memory()
    finnhub.clear_signals_memory()
    use_provider_keys(ProviderKeys(finnhub=SecretStr(KEY)))
    yield
    use_provider_keys(ProviderKeys())
    finnhub.clear_signals_memory()


# The client.


@pytest.mark.asyncio
async def test_key_travels_in_a_header() -> None:
    """The key is sent as a header, never in the URL."""
    client, requests = _finnhub()

    await finnhub_get("quote", {"symbol": "AAPL"}, KEY, client)

    assert requests[0].headers["X-Finnhub-Token"] == KEY
    assert KEY not in str(requests[0].url)


@pytest.mark.asyncio
async def test_plan_refusal_is_remembered_for_the_symbol() -> None:
    """After a 403, the same request is refused at once; other symbols are still asked."""
    client, requests = _finnhub({"quote": lambda request: httpx2.Response(403)})

    for symbol in ("SAP.DE", "SAP.DE", "BMW.DE"):
        with pytest.raises(ProviderPlanError):
            await finnhub_get("quote", {"symbol": symbol}, KEY, client)

    assert [r.url.params["symbol"] for r in requests] == ["SAP.DE", "BMW.DE"]


@pytest.mark.asyncio
async def test_a_premium_endpoint_refused_for_one_us_stock_is_not_asked_for_another() -> None:
    """A free plan refuses paid endpoints for every symbol, so one refusal of a US stock's
    candles saves the requests for the rest; abroad, it is remembered per symbol."""
    client, requests = _finnhub({"stock/candle": lambda request: httpx2.Response(403)})

    for symbol in ("AAPL", "MSFT", "SAP.DE", "BMW.DE"):
        with pytest.raises(ProviderPlanError):
            await finnhub_get("stock/candle", {"symbol": symbol}, KEY, client)

    assert [r.url.params["symbol"] for r in requests] == ["AAPL", "SAP.DE", "BMW.DE"]


@pytest.mark.asyncio
async def test_rate_limit_pauses_the_key() -> None:
    """After a 429, Finnhub is not asked again for a minute."""
    client, requests = _finnhub(
        {"quote": lambda request: httpx2.Response(429, headers={"retry-after": "7"})}
    )

    with pytest.raises(FinnhubRateLimitError) as first:
        await finnhub_get("quote", {"symbol": "AAPL"}, KEY, client)
    with pytest.raises(FinnhubRateLimitError):
        await finnhub_get("quote", {"symbol": "MSFT"}, KEY, client)

    assert first.value.retry_after == 7
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_requests_beyond_the_minutes_budget_are_not_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The key's per-minute budget is kept, so the free plan's limit is never hit."""
    monkeypatch.setattr(fetcher, "FINNHUB_REQUESTS_PER_MINUTE", 2)
    client, requests = _finnhub()

    await finnhub_get("quote", {"symbol": "AAPL"}, KEY, client)
    await finnhub_get("quote", {"symbol": "MSFT"}, KEY, client)
    with pytest.raises(FinnhubRateLimitError):
        await finnhub_get("quote", {"symbol": "NVDA"}, KEY, client)

    assert len(requests) == 2


@pytest.mark.asyncio
async def test_a_paid_plans_limit_sets_the_keys_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Once Finnhub's headers report a paid plan's 900 a minute, the key may send most of
    that, not the free plan's 55; the nightly refresh's share is lower still."""
    monkeypatch.setattr(usage, "_reported", {})
    assert fetcher.finnhub_requests_per_minute(KEY) == 55
    client, _ = _finnhub(
        {
            "quote": lambda request: httpx2.Response(
                200, json=ROUTES["quote"], headers={"X-Ratelimit-Limit": "900"}
            )
        }
    )

    await finnhub_get("quote", {"symbol": "AAPL"}, KEY, client)

    assert fetcher.finnhub_minute_limit(KEY) == 900
    assert fetcher.finnhub_requests_per_minute(KEY) == 828
    assert fetcher.finnhub_requests_per_minute(KEY, 0.85) == 765
    assert fetcher.finnhub_minute_limit("another-key") is None


@pytest.mark.asyncio
async def test_rejected_key_is_reported() -> None:
    """A 401 means the key is wrong, which the user must fix."""
    client, _ = _finnhub({"quote": lambda request: httpx2.Response(401)})

    with pytest.raises(ProviderNotConfiguredError, match="Finnhub rejected"):
        await finnhub_get("quote", {"symbol": "AAPL"}, KEY, client)


# Quotes and ticker info.


@pytest.mark.parametrize(
    ("symbol", "covered"),
    [("AAPL", True), ("BRK-B", True), ("SAP.DE", False), ("^GSPC", False), ("EURUSD=X", False)],
)
def test_free_plan_covers_us_listings_only(symbol: str, covered: bool) -> None:
    """Indices and listings with an exchange suffix are outside the free plan."""
    assert finnhub_free_covers(symbol) is covered


def test_finnhub_comes_first_for_us_quotes_only() -> None:
    """Finnhub leads US quotes, follows FMP for info, and trails for foreign listings."""
    use_provider_keys(
        ProviderKeys(fmp=SecretStr("fmp"), alpha_vantage=SecretStr("av"), finnhub=SecretStr(KEY))
    )

    def order(kind: Any, symbol: str) -> list[str]:
        return [provider for provider, _ in available_providers(kind, symbol)]

    assert order("quote", "AAPL") == ["finnhub", "fmp", "alpha_vantage"]
    assert order("info", "AAPL") == ["fmp", "finnhub", "alpha_vantage"]
    assert order("quote", "SAP.DE") == ["fmp", "alpha_vantage", "finnhub"]
    # Finnhub's candles need a paid plan, so it is tried last for history.
    assert order("history", "AAPL") == ["fmp", "alpha_vantage", "finnhub"]


def test_each_kind_of_data_tries_every_key_cheapest_first() -> None:
    """With all five keys, each kind of data and symbol follows docs/data-sources.md."""
    use_provider_keys(
        ProviderKeys(
            tiingo=SecretStr("tiingo"),
            fmp=SecretStr("fmp"),
            eodhd=SecretStr("eodhd"),
            alpha_vantage=SecretStr("av"),
            finnhub=SecretStr(KEY),
        )
    )

    def order(kind: Any, symbol: str) -> list[str]:
        return [provider for provider, _ in available_providers(kind, symbol)]

    assert order("history", "VOO") == ["tiingo", "fmp", "eodhd", "alpha_vantage", "finnhub"]
    assert order("history", "^GSPC") == ["eodhd", "fmp"]
    assert order("history", "SHEL.L") == ["eodhd", "alpha_vantage", "fmp", "finnhub"]
    assert order("intraday", "AAPL") == ["tiingo", "eodhd", "fmp", "alpha_vantage", "finnhub"]
    assert order("quote", "AAPL") == ["finnhub", "tiingo", "fmp", "eodhd", "alpha_vantage"]
    assert order("info", "AAPL") == ["fmp", "finnhub", "tiingo", "alpha_vantage", "eodhd"]
    assert order("fx", "EURUSD") == ["fmp", "tiingo", "eodhd", "alpha_vantage"]


@pytest.mark.asyncio
async def test_quote_from_finnhub() -> None:
    """A Finnhub quote has the price, previous close, and day's range."""
    client, _ = _finnhub()

    quote = await fetch_quote("aapl", client)

    assert (quote.source, quote.price, quote.previous_close) == ("finnhub", 150.0, 148.5)
    assert quote.change == pytest.approx(1.5)
    assert (quote.day_high, quote.day_low) == (151.0, 148.0)


@pytest.mark.asyncio
async def test_unknown_symbol_quote_is_not_found() -> None:
    """Finnhub's all-zero answer for an unknown symbol is a 404, not a price of zero."""
    zeros = {"c": 0, "d": None, "dp": None, "h": 0, "l": 0, "o": 0, "pc": 0, "t": 0}
    client, _ = _finnhub({"quote": lambda request: httpx2.Response(200, json=zeros)})

    with pytest.raises(SymbolNotFoundError):
        await fetch_quote("ZZZZQ", client)


@pytest.mark.asyncio
async def test_ticker_info_from_finnhub() -> None:
    """With only a Finnhub key, info comes from its profile and quote."""
    client, _ = _finnhub()

    info = await fetch_ticker_info("AAPL", client)

    assert info.source == "finnhub"
    assert (info.name, info.currency, info.industry, info.price) == (
        "Apple Inc",
        "USD",
        "Technology",
        150.0,
    )
    assert info.market_cap == 3e12


@pytest.mark.asyncio
async def test_finnhub_fills_info_fmp_leaves_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fields FMP leaves empty are filled from Finnhub's profile and named."""
    use_provider_keys(ProviderKeys(fmp=SecretStr("fmp"), finnhub=SecretStr(KEY)))

    async def sparse_fmp(symbol: str, api_key: str, client: Any) -> TickerInfo:
        return TickerInfo(symbol=symbol, name="Apple", currency="USD", price=150.0, source="fmp")

    monkeypatch.setattr(fetcher, "_fmp_info", sparse_fmp)
    client, _ = _finnhub()

    info = await fetch_ticker_info("AAPL", client)

    assert info.source == "fmp" and info.name == "Apple"
    assert (info.industry, info.market_cap) == ("Technology", 3e12)
    assert info.filled_fields == ["exchange", "industry", "market_cap"]


@pytest.mark.asyncio
async def test_market_cap_is_not_filled_across_currencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A market cap in another currency than the listing's is left empty."""
    use_provider_keys(ProviderKeys(fmp=SecretStr("fmp"), finnhub=SecretStr(KEY)))

    async def sparse_fmp(symbol: str, api_key: str, client: Any) -> TickerInfo:
        return TickerInfo(symbol=symbol, currency="EUR", source="fmp")

    monkeypatch.setattr(fetcher, "_fmp_info", sparse_fmp)
    client, _ = _finnhub()

    info = await fetch_ticker_info("AAPL", client)

    assert info.market_cap is None and "market_cap" not in info.filled_fields


@pytest.mark.asyncio
async def test_price_history_names_the_keys_that_would_cover_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finnhub's free plan refuses candles, so a Finnhub-only user is told which keys to
    add, cheapest first."""

    async def refused(*args: Any) -> None:
        raise ProviderPlanError("Your Finnhub plan does not cover this request.")

    monkeypatch.setattr(fetcher, "_finnhub_history", refused)
    with pytest.raises(ProviderPlanError, match="Tiingo, Financial Modeling Prep, EODHD, or Alpha"):
        await fetch_price_history("AAPL", period="1y", interval="1d")


# Signals.


@pytest.mark.asyncio
async def test_signals_read_every_part() -> None:
    """Ratings, earnings, the next report, and open-market insider trades are read."""
    client, _ = _finnhub()

    signals = summarize_signals(await fetch_signals("aapl", TODAY, client))

    assert [month.period for month in signals.recommendations] == [
        date(2026, 10, 1),
        date(2026, 9, 1),
    ]
    assert signals.recommendations[0].buy == 21
    assert signals.earnings[0].surprise_percent == pytest.approx(0.066667)
    assert signals.next_earnings is not None
    assert (signals.next_earnings.date, signals.next_earnings.hour) == (date(2026, 10, 30), "amc")
    assert [trade.code for trade in signals.insider_trades] == ["S", "P"]
    assert signals.insider_trades[1].name == "Doe Jane"
    assert signals.insiders is not None
    assert (signals.insiders.purchases, signals.insiders.sales) == (1, 1)
    assert signals.insiders.net_value == pytest.approx(140_000 - 7_500_000)
    assert [(m.month, m.mspr) for m in signals.insider_sentiment] == [
        (date(2026, 9, 1), 25.0),
        (date(2026, 8, 1), -40.5),
    ]
    assert signals.notice is None


@pytest.mark.asyncio
async def test_a_refused_part_is_left_out_with_a_notice() -> None:
    """A part the plan does not cover leaves the others intact."""
    client, _ = _finnhub({"calendar/earnings": lambda request: httpx2.Response(403)})

    signals = await fetch_signals("AAPL", TODAY, client)

    assert signals.next_earnings is None
    assert signals.recommendations and signals.earnings
    assert signals.notice == "Left out: your Finnhub plan does not cover the earnings calendar."


@pytest.mark.asyncio
async def test_signals_are_reused() -> None:
    """A second request is answered from memory."""
    client, requests = _finnhub()

    await fetch_signals("AAPL", TODAY, client)
    await fetch_signals("AAPL", TODAY, client)

    assert len(requests) == 6


@pytest.mark.asyncio
async def test_a_paid_plans_price_target_joins_the_signals_and_the_reports_context() -> None:
    client, requests = _finnhub()

    signals = await fetch_signals("AAPL", TODAY, client)

    target = signals.price_target
    assert target is not None and (target.mean, target.median) == (330.5, 335.0)
    assert (target.low, target.high, target.analysts) == (240.0, 400.0, 41)
    assert str(target.updated) == "2026-12-05"
    assert signals_context(summarize_signals(signals)).price_target == target


@pytest.mark.asyncio
async def test_a_free_plan_is_not_asked_for_a_price_target_and_shows_no_notice() -> None:
    """A key Finnhub reports at the free plan's 60 a minute is not asked at all; one whose
    plan is not yet known is asked once, and its refusal leaves no notice."""
    refused = {"stock/price-target": lambda request: httpx2.Response(403)}
    client, requests = _finnhub(refused)
    signals = await fetch_signals("AAPL", TODAY, client)
    assert signals.price_target is None and signals.notice is None
    assert _paths(requests).count("stock/price-target") == 1

    finnhub.clear_signals_memory()
    fetcher.clear_alpha_vantage_memory()
    fetcher.note_finnhub_limit(KEY, 60)
    client, requests = _finnhub(refused)
    await fetch_signals("AAPL", TODAY, client)
    assert "stock/price-target" not in _paths(requests)


@pytest.mark.asyncio
async def test_signals_need_a_key() -> None:
    """Without a Finnhub key nothing is requested."""
    use_provider_keys(ProviderKeys())
    client, requests = _finnhub()

    with pytest.raises(ProviderNotConfiguredError):
        await fetch_signals("AAPL", TODAY, client)

    assert requests == []


def test_insider_summary_counts_people_and_value() -> None:
    """Purchases and sales are totaled, and a trade without a price adds shares only."""
    trades = [
        InsiderTrade(name="A", transaction_date=TODAY, code="P", shares=100, price=10, value=1000),
        InsiderTrade(name="A", transaction_date=TODAY, code="P", shares=50, price=None),
        InsiderTrade(name="B", transaction_date=TODAY, code="S", shares=-40, price=20, value=-800),
    ]

    summary = summarize_insiders(trades, TODAY - timedelta(days=90), TODAY)

    assert (summary.purchases, summary.insiders_buying, summary.sales) == (2, 1, 1)
    assert (summary.shares_bought, summary.shares_sold) == (150, 40)
    assert (summary.value_bought, summary.value_sold, summary.net_value) == (1000, 800, 200)


# Metrics, peers, and search.


@pytest.mark.asyncio
async def test_metrics_convert_percents_and_millions() -> None:
    """Ratios become decimals, totals units, and the company is left out of its peers."""
    client, _ = _finnhub()

    result = await fetch_company_metrics("aapl", client)
    metrics = result.metrics

    assert (metrics.week_52_high, metrics.week_52_high_date) == (348.15, date(2026, 10, 13))
    assert (metrics.pe_ttm, metrics.forward_pe, metrics.beta) == (39.0, 31.2, 1.1)
    assert metrics.gross_margin_ttm == pytest.approx(0.4865)
    # The indicated $1.04 over the $249.60 the P/E is on, not Finnhub's stale 0.5%.
    assert metrics.dividend_yield == pytest.approx(1.04 / 249.6)
    assert metrics.market_cap == pytest.approx(5.0302285e12)
    assert metrics.average_volume_10_day == pytest.approx(39.4e6)
    assert metrics.debt_to_equity == 0.78
    assert metrics.ev_ebitda_ttm is None
    assert result.peers == ["DELL", "HPQ"]


@pytest.mark.asyncio
async def test_a_us_listings_home_market_metrics_are_in_dollars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Asked about TSM, Finnhub answers with Taipei's listing in Taiwan dollars: the totals
    are converted, and the figures per home share, which are not the ADR's, left out. A peer
    in a report, asked for its metrics alone, is read the same way."""
    home = {
        "metric": {
            "marketCapitalization": 59_255_464,
            "enterpriseValue": 56_617_083,
            "52WeekHigh": 2590,
            "3MonthAverageTradingVolume": 31.0,
            "peTTM": 23.3,
            "epsTTM": 98.25,
            "bookValuePerShareQuarterly": 269.85,
        },
        "symbol": "2330.TW",
    }

    async def rate(currency: str, quote: str = "USD") -> float:
        assert (currency, quote) == ("TWD", "USD")
        return 0.031

    monkeypatch.setattr(finnhub, "fetch_exchange_rate", rate)
    _foreign(monkeypatch, {"TSM": "TWD"})
    client, _ = _finnhub({"stock/metric": lambda request: httpx2.Response(200, json=home)})

    metrics = (await fetch_company_metrics("TSM", client)).metrics

    assert metrics.market_cap == pytest.approx(59_255_464e6 * 0.031)
    assert metrics.enterprise_value == pytest.approx(56_617_083e6 * 0.031)
    assert metrics.week_52_high is None and metrics.average_volume_3_month is None
    assert metrics.eps_ttm is None and metrics.book_value_per_share is None
    assert metrics.pe_ttm == 23.3
    assert await finnhub.fetch_key_metrics("TSM", client) == metrics


def _foreign(monkeypatch: pytest.MonkeyPatch, currencies: dict[str, str]) -> None:
    """Have the stored filings say these companies are foreign, and what each reports in."""

    async def found(symbols: Iterable[str]) -> dict[str, str]:
        return {symbol: currencies[symbol] for symbol in symbols if symbol in currencies}

    monkeypatch.setattr(finnhub, "foreign_currencies", found)


@pytest.mark.asyncio
async def test_a_londoners_pence_and_pounds_are_not_read_as_dollars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HSBC trades in London and reports in dollars. Finnhub gives its market cap in pounds,
    its enterprise value in dollars, and its dividend in pence, which over a price worked
    out from dollars read as a yield of 367%."""
    london = {
        "metric": {
            "marketCapitalization": 205_362.5,
            "enterpriseValue": 634_775.2,
            "epsTTM": 2.3393,
            "peTTM": 6.4904,
            "dividendIndicatedAnnual": 55.67,
            "dividendPerShareTTM": 0.8326,
            "currentDividendYieldTTM": 5.505,
        },
        "symbol": "HSBA.L",
    }

    async def rate(currency: str, quote: str = "USD") -> float:
        assert (currency, quote) == ("GBP", "USD")
        return 1.276

    monkeypatch.setattr(finnhub, "fetch_exchange_rate", rate)
    _foreign(monkeypatch, {"HSBC": "USD"})
    client, _ = _finnhub({"stock/metric": lambda request: httpx2.Response(200, json=london)})

    metrics = (await fetch_company_metrics("HSBC", client)).metrics

    assert metrics.dividend_yield == pytest.approx(0.05505)
    assert metrics.market_cap == pytest.approx(205_362.5e6 * 1.276)
    # The statements' currency is not the listing's, so the total cannot be trusted.
    assert metrics.enterprise_value is None
    assert metrics.dividend_per_share_ttm is None


@pytest.mark.asyncio
async def test_a_foreign_company_listed_only_in_the_us_mixes_currencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kaspi.kz's market cap and price range are in dollars, and its enterprise value and
    figures per share in tenge."""
    payload = {
        "metric": {
            "marketCapitalization": 16_743.98,
            "enterpriseValue": 8_327_190.1,
            "52WeekHigh": 109.94,
            "epsTTM": 5600.1,
            "peTTM": 7.25,
            "dividendIndicatedAnnual": 5.7084,
            "dividendPerShareTTM": 2703.1,
            "currentDividendYieldTTM": 6.6117,
        },
        "symbol": "KSPI",
    }

    async def rate(currency: str, quote: str = "USD") -> float:
        assert (currency, quote) == ("KZT", "USD")
        return 0.002

    monkeypatch.setattr(finnhub, "fetch_exchange_rate", rate)
    _foreign(monkeypatch, {"KSPI": "KZT"})
    client, _ = _finnhub({"stock/metric": lambda request: httpx2.Response(200, json=payload)})

    metrics = (await fetch_company_metrics("KSPI", client)).metrics

    assert metrics.market_cap == pytest.approx(16_743.98e6)
    assert metrics.week_52_high == 109.94
    assert metrics.enterprise_value == pytest.approx(8_327_190.1e6 * 0.002)
    assert metrics.eps_ttm is None and metrics.dividend_per_share_ttm is None
    assert metrics.dividend_yield == pytest.approx(0.066117)


@pytest.mark.asyncio
async def test_a_foreign_companys_eps_names_its_currency(monkeypatch: pytest.MonkeyPatch) -> None:
    """Infosys reports to the SEC in dollars, and Finnhub's estimates for it are in rupees:
    its profile there says so. A US company costs no such request."""
    rows = {"earningsCalendar": [{"date": "2026-10-30", "epsEstimate": 19.07}]}
    client, requests = _finnhub(
        {
            "calendar/earnings": lambda request: httpx2.Response(200, json=rows),
            "stock/profile2": lambda request: httpx2.Response(
                200, json={"currency": "INR", "estimateCurrency": "INR"}
            ),
        }
    )
    _foreign(monkeypatch, {"INFY": "USD"})

    signals = await fetch_signals("INFY", TODAY, client)

    assert signals.next_earnings is not None and signals.next_earnings.currency == "INR"
    assert signals.earnings and {quarter.currency for quarter in signals.earnings} == {"INR"}

    requests.clear()
    signals = await fetch_signals("AAPL", TODAY, client)

    assert {quarter.currency for quarter in signals.earnings} == {None}
    assert not [r for r in requests if r.url.path.endswith("profile2")]


@pytest.mark.asyncio
async def test_unknown_symbol_has_no_metrics() -> None:
    """Finnhub's empty metrics for an unknown symbol are a not-found error."""
    empty = {"metric": {}, "metricType": "all", "series": {}, "symbol": "ZZZZQ"}
    client, _ = _finnhub({"stock/metric": lambda request: httpx2.Response(200, json=empty)})

    with pytest.raises(SymbolNotFoundError):
        await fetch_company_metrics("ZZZZQ", client)


@pytest.mark.asyncio
async def test_metrics_survive_missing_peers() -> None:
    """Peers the plan refuses leave the metrics intact."""
    client, _ = _finnhub({"stock/peers": lambda request: httpx2.Response(403)})

    result = await fetch_company_metrics("AAPL", client)

    assert result.peers == [] and result.metrics.beta == 1.1


@pytest.mark.asyncio
async def test_foreign_listing_metrics_are_a_plan_error() -> None:
    """The free plan refuses metrics for listings outside the US."""
    client, _ = _finnhub({"stock/metric": lambda request: httpx2.Response(403)})

    with pytest.raises(ProviderPlanError):
        await fetch_company_metrics("SAP.DE", client)


@pytest.mark.asyncio
async def test_search_reads_us_listings() -> None:
    """Matches keep their type, take the app's dash for share classes, and read well."""
    client, requests = _finnhub()

    matches = await search_symbols("apple", 10, client)

    assert requests[0].url.params["exchange"] == "US"
    assert [(m.symbol, m.name, m.kind, m.source) for m in matches] == [
        ("AAPL", "Apple Inc", "Common Stock", "finnhub"),
        ("BRK-B", "Berkshire Hathaway Inc", "Common Stock", "finnhub"),
        ("SPY", "SPDR S&P 500 ETF Trust", "ETP", "finnhub"),
    ]


# The routes.

client = TestClient(app)


def test_route_returns_signals(user: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """The route totals insider trades and leaves the fetch window out."""

    async def fake(symbol: str, today: date) -> MarketSignals:
        return MarketSignals(
            symbol=symbol.upper(),
            recommendations=[],
            earnings=[],
            insider_trades=[
                InsiderTrade(name="A", transaction_date=today, code="P", shares=10, value=100)
            ],
            insider_window=(today - timedelta(days=90), today),
        )

    monkeypatch.setattr(signals_route, "fetch_signals", fake)

    body = client.get("/api/v1/stocks/AAPL/signals").json()

    assert body["insiders"]["purchases"] == 1
    assert "insider_window" not in body


def test_route_without_key_is_403(user: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a Finnhub key the route says to add one."""

    async def fake(symbol: str, today: date) -> MarketSignals:
        raise ProviderNotConfiguredError("Add a Finnhub key.")

    monkeypatch.setattr(signals_route, "fetch_signals", fake)

    response = client.get("/api/v1/stocks/AAPL/signals")

    assert response.status_code == 403


def test_metrics_route(user: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """The metrics route serves Finnhub's metrics and maps a refusal to 402."""
    from app.api.v1.endpoints import metrics as metrics_route
    from app.models.metrics import CompanyMetrics, KeyMetrics

    async def fake(symbol: str) -> CompanyMetrics:
        if symbol == "SAP.DE":
            raise ProviderPlanError("Not on your plan.")
        return CompanyMetrics(symbol=symbol, metrics=KeyMetrics(beta=1.2), peers=["MSFT"])

    async def no_history(symbol: str, period: str = "1y", interval: str = "1d") -> object:
        raise DataFetchError("No price history in this test.")

    monkeypatch.setattr(metrics_route, "fetch_company_metrics", fake)
    monkeypatch.setattr(metrics_route, "fetch_financials", _no_filings)
    # Without Finnhub's 52-week range the route asks for prices, which must stay offline.
    monkeypatch.setattr(metrics_route, "fetch_price_history", no_history)

    ok = client.get("/api/v1/stocks/AAPL/metrics")
    refused = client.get("/api/v1/stocks/SAP.DE/metrics")

    assert ok.json()["metrics"]["beta"] == 1.2 and ok.json()["peers"] == ["MSFT"]
    assert refused.status_code == 402


def test_a_us_listings_52_week_range_comes_from_its_own_prices(
    user: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without Finnhub's range, as for an ADR described by its home listing, the range is
    the US listing's own, in dollars per ADR."""
    import pandas as pd

    from app.api.v1.endpoints import metrics as metrics_route
    from app.models.metrics import CompanyMetrics, KeyMetrics

    async def fake(symbol: str) -> CompanyMetrics:
        return CompanyMetrics(symbol=symbol, metrics=KeyMetrics(pe_ttm=23.3), peers=[])

    async def history(symbol: str, period: str = "1y", interval: str = "1d") -> pd.DataFrame:
        days = pd.date_range("2026-01-02", periods=3, freq="B")
        return pd.DataFrame(
            {"High": [310.0, 330.0, 320.0], "Low": [290.0, 300.0, 305.0], "Close": [300, 320, 318]},
            index=days,
        )

    monkeypatch.setattr(metrics_route, "fetch_company_metrics", fake)
    monkeypatch.setattr(metrics_route, "fetch_price_history", history)
    monkeypatch.setattr(metrics_route, "fetch_financials", _no_filings)

    metrics = client.get("/api/v1/stocks/TSM/metrics").json()["metrics"]

    assert (metrics["week_52_low"], metrics["week_52_high"]) == (290.0, 330.0)


def test_missing_volume_and_enterprise_value_are_worked_out(
    user: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key that gives no average volume or enterprise value has them filled in: the
    volume from three months of daily prices, the value as market cap plus debt less cash
    from the filings."""
    import pandas as pd

    from app.api.v1.endpoints import metrics as metrics_route
    from app.models.metrics import CompanyMetrics, KeyMetrics

    async def fake(symbol: str) -> CompanyMetrics:
        found = KeyMetrics(week_52_high=330.0, week_52_low=200.0, market_cap=1000.0)
        return CompanyMetrics(symbol=symbol, metrics=found, peers=[])

    async def history(symbol: str, period: str = "1y", interval: str = "1d") -> pd.DataFrame:
        days = pd.date_range("2026-01-02", periods=100, freq="B")
        volume = [1_000.0] * 37 + [2_000.0] * 63
        return pd.DataFrame({"Close": [300.0] * 100, "Volume": volume}, index=days)

    async def filed(symbol: str) -> Financials:
        return sample_financials()

    monkeypatch.setattr(metrics_route, "fetch_company_metrics", fake)
    monkeypatch.setattr(metrics_route, "fetch_price_history", history)
    monkeypatch.setattr(metrics_route, "fetch_financials", filed)

    metrics = client.get("/api/v1/stocks/AAPL/metrics").json()["metrics"]

    assert metrics["average_volume_3_month"] == 2_000.0
    assert metrics["enterprise_value"] == 1_050.0  # 1,000 + 100 of debt - 50 of cash


async def _no_filings(symbol: str) -> object:
    raise CompanyNotFoundError(f"No SEC registrant has {symbol}.")


def test_a_banks_metrics_take_the_filed_revenue_growth(
    user: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finnhub's revenue growth for banks is far off (JPMorgan's read 109% in a year its
    filings show 13%), and a bank has no free cash flow: the filed growth replaces
    Finnhub's, and its price to free cash flow is left out. Finnhub's other figures stay."""
    from app.api.v1.endpoints import metrics as metrics_route
    from app.models.metrics import CompanyMetrics, KeyMetrics

    async def fake(symbol: str) -> CompanyMetrics:
        found = KeyMetrics(
            week_52_high=330.0,
            week_52_low=200.0,
            pe_ttm=12.5,
            revenue_growth_ttm=1.09,
            price_to_fcf_ttm=5.4,
            revenue_growth_5y=0.077,
        )
        return CompanyMetrics(symbol=symbol, metrics=found, peers=[])

    async def filed(symbol: str) -> Financials:
        if symbol == "AAPL":
            return sample_financials(revenue=flow("Revenues", 400.0, growth=0.15))
        return sample_financials(
            revenue=flow("RevenuesNetOfInterestExpense", 400.0, growth=0.13),
            capital_expenditure=None,
            free_cash_flow=None,
        )

    monkeypatch.setattr(metrics_route, "fetch_company_metrics", fake)
    monkeypatch.setattr(metrics_route, "fetch_financials", filed)

    bank = client.get("/api/v1/stocks/JPM/metrics").json()["metrics"]
    company = client.get("/api/v1/stocks/AAPL/metrics").json()["metrics"]

    assert bank["revenue_growth_ttm"] == pytest.approx(0.13)
    assert bank["price_to_fcf_ttm"] is None
    assert (bank["pe_ttm"], bank["revenue_growth_5y"]) == (12.5, 0.077)
    assert company["revenue_growth_ttm"] == pytest.approx(0.15)
    assert company["price_to_fcf_ttm"] == 5.4


def test_search_adds_finnhub_matches_after_the_universe(
    user: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finnhub fills the list after the universe's matches, without repeating them."""

    async def universe(
        session: object, query: str, limit: int, details: bool = True
    ) -> list[SearchMatch]:
        return [SearchMatch(symbol="AAPL", name="Apple Inc.", exchange="NASDAQ", market_cap=3e12)]

    async def finnhub_search(query: str, limit: int) -> list[SearchMatch]:
        return [
            SearchMatch(symbol="AAPL", name="Apple Inc", source="finnhub"),
            SearchMatch(symbol="APLE", name="Apple Hospitality", kind="REIT", source="finnhub"),
        ]

    monkeypatch.setattr(search_route, "search_stocks", universe)
    monkeypatch.setattr(search_route, "search_symbols", finnhub_search)
    # The test account has no Finnhub key of its own.
    monkeypatch.setattr(search_route, "finnhub_key", lambda: KEY)

    body = client.get("/api/v1/search", params={"q": "apple"}).json()

    assert [(item["symbol"], item["source"]) for item in body["items"]] == [
        ("AAPL", "universe"),
        ("APLE", "finnhub"),
    ]


def test_search_without_finnhub_key_uses_the_universe_only(
    user: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a key, Finnhub is not asked."""

    async def universe(
        session: object, query: str, limit: int, details: bool = True
    ) -> list[SearchMatch]:
        return []

    async def finnhub_search(query: str, limit: int) -> list[SearchMatch]:
        raise AssertionError("Finnhub was asked without a key")

    monkeypatch.setattr(search_route, "search_stocks", universe)
    monkeypatch.setattr(search_route, "search_symbols", finnhub_search)

    assert client.get("/api/v1/search", params={"q": "apple"}).json()["items"] == []


def test_a_dividend_yield_falls_back_to_sales_and_then_to_finnhubs_figure() -> None:
    """With no earnings, the price comes from sales; with no price at all, Finnhub's yield."""
    loss_maker = {"peTTM": None, "epsTTM": -1.2, "psTTM": 2.0, "revenuePerShareTTM": 25.0}
    assert finnhub._metrics(
        {"metric": loss_maker | {"dividendIndicatedAnnual": 1.0}}
    ).dividend_yield == pytest.approx(0.02)
    assert finnhub._metrics(
        {"metric": {"dividendYieldIndicatedAnnual": 3.0}}
    ).dividend_yield == pytest.approx(0.03)
    assert finnhub._metrics({"metric": {}}).dividend_yield is None
