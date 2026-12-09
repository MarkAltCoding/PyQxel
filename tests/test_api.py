"""Tests for the FastAPI application's routes.

Market data fetchers are replaced with fakes so no test touches the network.
"""

import asyncio
import json
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx2
import numpy as np
import pandas as pd
import pytest
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.ai import cache as analysis_cache
from app.ai.claude import (
    FALLBACK_BETA,
    AINotConfiguredError,
    AIRateLimitError,
    AIRefusalError,
    AIUnavailableError,
    AnalysisError,
)
from app.ai.stock_report import WrittenReport
from app.api.v1.endpoints import backtest, research, stocks
from app.core.config import get_settings
from app.data.fetcher import DataFetchError, ProviderNotConfiguredError, SymbolNotFoundError
from app.data.fundamentals import FinancialsNotFoundError
from app.data.news import NewsFetchError, NewsNotConfiguredError, NewsPlanError, NewsRateLimitError
from app.data.sec_edgar import CompanyNotFoundError, EdgarNotConfiguredError, FilingFetchError
from app.db.screener import PeerGroup
from app.main import __version__, app
from app.models.research import (
    AnalysisContext,
    AnalysisDelta,
    Filing,
    FilingSection,
    InvestmentThesis,
    ModelFallback,
    RiskSummary,
)
from app.models.fundamentals import Financials
from app.models.alternative import (
    AlternativeRecords,
    GovernmentAward,
    LobbyingFiling,
    SecFiling,
)
from app.models.metrics import CompanyMetrics, KeyMetrics
from app.models.news import CompanyNews, NewsArticle
from app.models.signals import EarningsSurprise, InsiderTrade, MarketSignals, RecommendationMonth
from app.models.screener import ScreenedStock
from app.models.stock import TickerInfo
from app.models.volatility import (
    EwmaFit,
    GarchFit,
    GarchParameter,
    VolatilityForecastStep,
    VolatilityPoint,
)
from app.models.volatility import GarchDistribution
from app.stats.garch import ModelFitError
from app.stats.volatility import InsufficientDataError
from tests.financials import sample_financials

client = TestClient(app)


def test_health_returns_ok() -> None:
    """The health check reports status, app name, and version."""
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "app": "PyQxel", "version": __version__}


def test_ticker_info_returns_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ticker route returns the fetcher's snapshot unchanged."""
    snapshot = TickerInfo(symbol="AAPL", name="Apple Inc.", price=190.5, source="fmp")

    async def fake_fetch(symbol: str) -> TickerInfo:
        assert symbol == "aapl"
        return snapshot

    monkeypatch.setattr(stocks, "fetch_ticker_info", fake_fetch)
    response = client.get("/api/v1/stocks/aapl")

    assert response.status_code == 200
    assert response.json() == snapshot.model_dump()


def test_ticker_info_maps_fetch_error_to_502(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provider failures surface as 502 Bad Gateway with the error message."""

    async def failing_fetch(symbol: str) -> TickerInfo:
        raise DataFetchError("Could not fetch info for 'ZZZZ'.")

    monkeypatch.setattr(stocks, "fetch_ticker_info", failing_fetch)
    response = client.get("/api/v1/stocks/ZZZZ")

    assert response.status_code == 502
    assert response.json() == {"detail": "Could not fetch info for 'ZZZZ'."}


def test_ticker_info_maps_unknown_symbol_to_404(monkeypatch: pytest.MonkeyPatch) -> None:
    """A symbol no provider recognizes surfaces as 404 Not Found."""

    async def missing_fetch(symbol: str) -> TickerInfo:
        raise SymbolNotFoundError("Unknown ticker symbol 'ZZZZ'.")

    monkeypatch.setattr(stocks, "fetch_ticker_info", missing_fetch)
    response = client.get("/api/v1/stocks/ZZZZ")

    assert response.status_code == 404
    assert response.json() == {"detail": "Unknown ticker symbol 'ZZZZ'."}


@pytest.mark.parametrize("symbol", ["BAD$SYM", "TOOLONGSYMBOL12345"])
def test_ticker_info_rejects_invalid_symbol(symbol: str) -> None:
    """Symbols with disallowed characters or excessive length are rejected before fetching."""
    response = client.get(f"/api/v1/stocks/{symbol}")

    assert response.status_code == 422


def test_price_history_returns_bars(monkeypatch: pytest.MonkeyPatch) -> None:
    """History is serialized oldest first, with missing non-close values as null."""
    index = pd.DatetimeIndex(["2026-09-24", "2026-09-25"], tz="America/New_York")
    frame = pd.DataFrame(
        {
            "Open": [100.0, math.nan],
            "High": [102.0, 103.0],
            "Low": [99.0, 100.5],
            "Close": [101.0, 102.5],
            "Volume": [1_000_000, 1_200_000],
        },
        index=index,
    )
    calls: list[tuple[str, str, str]] = []

    async def fake_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        calls.append((symbol, period, interval))
        return frame

    monkeypatch.setattr(stocks, "fetch_price_history", fake_history)
    response = client.get("/api/v1/stocks/msft/history", params={"period": "5d", "interval": "1d"})

    assert response.status_code == 200
    assert calls == [("msft", "5d", "1d")]
    body = response.json()
    assert body["symbol"] == "MSFT"
    assert body["period"] == "5d"
    assert body["interval"] == "1d"
    assert [bar["close"] for bar in body["bars"]] == [101.0, 102.5]
    assert body["bars"][1]["open"] is None
    assert body["bars"][0]["volume"] == 1_000_000
    assert body["bars"][0]["timestamp"].startswith("2026-09-24T00:00:00")
    assert body["coverage"] == "full"
    assert body["notice"] is None


def test_price_history_uses_default_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """Omitted query parameters default to one year of daily bars."""
    calls: list[tuple[str, str]] = []

    async def fake_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        calls.append((period, interval))
        return pd.DataFrame(
            {"Open": [1.0], "High": [1.0], "Low": [1.0], "Close": [1.0], "Volume": [0]},
            index=pd.DatetimeIndex(["2026-09-25"]),
        )

    monkeypatch.setattr(stocks, "fetch_price_history", fake_history)
    response = client.get("/api/v1/stocks/SPY/history")

    assert response.status_code == 200
    assert calls == [("1y", "1d")]


def _daily_frame(start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """Build a business-day OHLCV frame from ``start`` to ``end`` with constant prices."""
    index = pd.bdate_range(start.normalize(), end.normalize())
    return pd.DataFrame(
        {"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0, "Volume": 0}, index=index
    )


def _serve_history(monkeypatch: pytest.MonkeyPatch, frame: pd.DataFrame) -> None:
    """Make the history route return ``frame`` for any request."""

    async def fake_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        return frame

    monkeypatch.setattr(stocks, "fetch_price_history", fake_history)


def test_price_history_full_window_has_no_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bars starting at the window start report full coverage."""
    now = pd.Timestamp.now()
    _serve_history(monkeypatch, _daily_frame(now - pd.DateOffset(years=1), now))

    body = client.get("/api/v1/stocks/SPY/history", params={"period": "1y"}).json()

    assert body["coverage"] == "full"
    assert body["notice"] is None


def test_price_history_partial_window_shows_available_bars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A recent listing returns every bar it has, with a notice about the missing span."""
    now = pd.Timestamp.now()
    listed = now - pd.DateOffset(months=2)
    frame = _daily_frame(listed, now)
    _serve_history(monkeypatch, frame)

    response = client.get("/api/v1/stocks/NEWCO/history", params={"period": "1y"})

    assert response.status_code == 200
    body = response.json()
    assert body["coverage"] == "partial"
    assert len(body["bars"]) == len(frame)
    assert f"before {frame.index[0].date()}" in body["notice"]


def test_price_history_empty_window_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A real symbol with no bars in the window returns 200, no bars, and a notice."""
    empty = pd.DataFrame(
        columns=["Open", "High", "Low", "Close", "Volume"], index=pd.DatetimeIndex([])
    )
    _serve_history(monkeypatch, empty)

    response = client.get("/api/v1/stocks/AAPL/history", params={"period": "5d", "interval": "1m"})

    assert response.status_code == 200
    body = response.json()
    assert body["bars"] == []
    assert body["coverage"] == "none"
    assert body["notice"].startswith("No price data exists for AAPL")


@pytest.mark.parametrize("period", ["1d", "5d", "max"])
def test_price_history_open_ended_periods_report_full(
    monkeypatch: pytest.MonkeyPatch, period: str
) -> None:
    """Trading-day and open-ended periods are never flagged as partial."""
    now = pd.Timestamp.now()
    _serve_history(monkeypatch, _daily_frame(now - pd.DateOffset(months=2), now))

    body = client.get("/api/v1/stocks/NEWCO/history", params={"period": period}).json()

    assert body["coverage"] == "full"


def test_price_history_rejects_unknown_period() -> None:
    """Periods the API does not know fail validation."""
    response = client.get("/api/v1/stocks/AAPL/history", params={"period": "7y"})

    assert response.status_code == 422


def test_price_history_maps_fetch_error_to_502(monkeypatch: pytest.MonkeyPatch) -> None:
    """History provider failures surface as 502 Bad Gateway."""

    async def failing_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        raise DataFetchError("No price history returned for 'AAPL'.")

    monkeypatch.setattr(stocks, "fetch_price_history", failing_history)
    response = client.get("/api/v1/stocks/AAPL/history")

    assert response.status_code == 502


def test_price_history_maps_unknown_symbol_to_404(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty history for the requested window surfaces as 404 Not Found."""

    async def missing_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        raise SymbolNotFoundError("No price history found for 'ZZZZ' over '1y'.")

    monkeypatch.setattr(stocks, "fetch_price_history", missing_history)
    response = client.get("/api/v1/stocks/ZZZZ/history")

    assert response.status_code == 404


def _garch_fit(distribution: GarchDistribution = "std") -> GarchFit:
    """Build a small fitted model like ``fit_garch`` returns."""
    return GarchFit(
        distribution=distribution,
        observations=500,
        parameters=[GarchParameter(name="beta1", estimate=0.9, std_error=0.02)],
        persistence=0.97,
        half_life=22.8,
        current_volatility=0.3,
        long_run_volatility=0.25,
        realized_volatility=0.27,
        conditional_volatility=[],
        forecast=[VolatilityForecastStep(step=1, volatility=0.29)],
        log_likelihood=-900.0,
        aic=3.6,
        bic=3.7,
    )


def _serve_volatility(
    monkeypatch: pytest.MonkeyPatch, fit: GarchFit | Exception
) -> list[tuple[pd.Series, int, int, str]]:
    """Serve five years of daily bars and make the GARCH fit return or raise ``fit``."""
    now = pd.Timestamp.now()
    _serve_history(monkeypatch, _daily_frame(now - pd.DateOffset(years=5), now))
    calls: list[tuple[pd.Series, int, int, str]] = []

    async def fake_fit(
        closes: pd.Series, periods_per_year: int, horizon: int, distribution: str
    ) -> GarchFit:
        calls.append((closes, periods_per_year, horizon, distribution))
        if isinstance(fit, Exception):
            raise fit
        return fit

    monkeypatch.setattr(stocks, "fit_garch", fake_fit)
    return calls


def test_volatility_returns_garch_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The volatility route fits close prices and wraps the fit with its window."""
    fit = _garch_fit("norm")
    calls = _serve_volatility(monkeypatch, fit)

    response = client.get(
        "/api/v1/stocks/spy/volatility",
        params={"interval": "1wk", "horizon": 5, "distribution": "norm"},
    )

    assert response.status_code == 200
    closes, periods_per_year, horizon, distribution = calls[0]
    assert closes.name == "Close"
    assert (periods_per_year, horizon, distribution) == (52, 5, "norm")
    body = response.json()
    assert body["symbol"] == "SPY"
    assert body["period"] == "5y"
    assert body["interval"] == "1wk"
    assert body["periods_per_year"] == 52
    assert body["coverage"] == "full"
    assert body["fit"] == fit.model_dump(mode="json")


def test_volatility_uses_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Omitted parameters fit five years of daily bars with Student t errors."""
    calls = _serve_volatility(monkeypatch, _garch_fit())

    body = client.get("/api/v1/stocks/SPY/volatility").json()

    assert calls[0][1:] == (252, 10, "std")
    assert body["period"] == "5y"
    assert body["interval"] == "1d"
    assert body["fit"]["model"] == "garch"


@pytest.mark.parametrize(
    "params",
    [
        {"interval": "1h"},
        {"interval": "1mo"},
        {"period": "3mo"},
        {"horizon": 0},
        {"distribution": "ged"},
        {"model": "arch"},
        {"decay": 1.0},
        {"decay": 0.4},
    ],
)
def test_volatility_rejects_invalid_parameters(params: dict[str, str | int | float]) -> None:
    """Unsupported bars, periods, horizons, distributions, models, and decays fail."""
    response = client.get("/api/v1/stocks/SPY/volatility", params=params)

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("error", "status_code"),
    [
        (InsufficientDataError("GARCH needs at least 480 returns"), 422),
        (ModelFitError("GARCH fit failed"), 422),
    ],
)
def test_volatility_maps_model_errors(
    monkeypatch: pytest.MonkeyPatch, error: Exception, status_code: int
) -> None:
    """Unfittable data surfaces as 422."""
    _serve_volatility(monkeypatch, error)

    response = client.get("/api/v1/stocks/SPY/volatility")

    assert response.status_code == status_code
    assert response.json() == {"detail": str(error)}


def test_volatility_maps_unknown_symbol_to_404(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unknown symbol surfaces as 404 without fitting a model."""

    async def missing_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        raise SymbolNotFoundError("Unknown ticker symbol 'ZZZZ'.")

    monkeypatch.setattr(stocks, "fetch_price_history", missing_history)
    response = client.get("/api/v1/stocks/ZZZZ/volatility")

    assert response.status_code == 404


def _ewma_fit(decay: float = 0.94) -> EwmaFit:
    """Build a small estimate like ``fit_ewma`` returns."""
    return EwmaFit(
        decay=decay,
        observations=120,
        half_life=11.2,
        current_volatility=0.6,
        realized_volatility=0.55,
        conditional_volatility=[],
        forecast=[VolatilityForecastStep(step=1, volatility=0.61)],
    )


def test_volatility_ewma_uses_decay(monkeypatch: pytest.MonkeyPatch) -> None:
    """``model=ewma`` estimates EWMA with the requested decay and never calls GARCH."""
    _serve_volatility(monkeypatch, AssertionError("GARCH must not be called"))
    fit = _ewma_fit(0.97)
    calls: list[tuple[int, int, float]] = []

    def fake_ewma(closes: pd.Series, periods_per_year: int, horizon: int, decay: float) -> EwmaFit:
        calls.append((periods_per_year, horizon, decay))
        return fit

    monkeypatch.setattr(stocks, "fit_ewma", fake_ewma)
    response = client.get(
        "/api/v1/stocks/NEWCO/volatility",
        params={"model": "ewma", "period": "6mo", "decay": 0.97, "horizon": 3},
    )

    assert response.status_code == 200
    assert calls == [(252, 3, 0.97)]
    body = response.json()
    assert body["period"] == "6mo"
    assert body["fit"] == fit.model_dump(mode="json")
    assert body["fit"]["model"] == "ewma"


@pytest.mark.parametrize(("interval", "expected"), [("1d", 0.94), ("1wk", 0.97)])
def test_volatility_ewma_default_decay_depends_on_interval(
    monkeypatch: pytest.MonkeyPatch, interval: str, expected: float
) -> None:
    """EWMA without a decay uses 0.94 for daily bars and 0.97 for weekly bars."""
    _serve_volatility(monkeypatch, _garch_fit())
    decays: list[float] = []

    def fake_ewma(closes: pd.Series, periods_per_year: int, horizon: int, decay: float) -> EwmaFit:
        decays.append(decay)
        return _ewma_fit(decay)

    monkeypatch.setattr(stocks, "fit_ewma", fake_ewma)
    response = client.get(
        "/api/v1/stocks/SPY/volatility", params={"model": "ewma", "interval": interval}
    )

    assert response.status_code == 200
    assert decays == [expected]
    assert response.json()["fit"]["decay"] == expected


def test_volatility_ewma_explicit_decay_overrides_weekly_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A requested decay is used as-is, even for weekly bars."""
    _serve_volatility(monkeypatch, _garch_fit())
    decays: list[float] = []

    def fake_ewma(closes: pd.Series, periods_per_year: int, horizon: int, decay: float) -> EwmaFit:
        decays.append(decay)
        return _ewma_fit(decay)

    monkeypatch.setattr(stocks, "fit_ewma", fake_ewma)
    response = client.get(
        "/api/v1/stocks/SPY/volatility",
        params={"model": "ewma", "interval": "1wk", "decay": 0.9},
    )

    assert response.status_code == 200
    assert decays == [0.9]


def test_volatility_ewma_maps_short_history_to_422(monkeypatch: pytest.MonkeyPatch) -> None:
    """Too few returns for EWMA surface as 422."""
    _serve_volatility(monkeypatch, _garch_fit())

    def short_ewma(closes: pd.Series, periods_per_year: int, horizon: int, decay: float) -> EwmaFit:
        raise InsufficientDataError("EWMA needs at least 30 returns")

    monkeypatch.setattr(stocks, "fit_ewma", short_ewma)
    response = client.get("/api/v1/stocks/SPY/volatility", params={"model": "ewma"})

    assert response.status_code == 422
    assert response.json() == {"detail": "EWMA needs at least 30 returns"}


def test_a_money_market_fund_has_no_volatility_to_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """A money-market fund's 422 says why, rather than asking for more history."""
    _serve_volatility(monkeypatch, _garch_fit())

    def short_ewma(closes: pd.Series, periods_per_year: int, horizon: int, decay: float) -> EwmaFit:
        raise InsufficientDataError("EWMA needs at least 30 returns")

    monkeypatch.setattr(stocks, "fit_ewma", short_ewma)
    response = client.get("/api/v1/stocks/spaxx/volatility", params={"model": "ewma"})

    assert response.status_code == 422
    assert response.json()["detail"].startswith("SPAXX is a money-market fund")


AnalysisCall = tuple[AnalysisContext, str, list[Filing]]


def _analysis_garch_fit() -> GarchFit:
    """A daily fit over four days with a quarter's forecast, as the analysis requests."""
    days = pd.bdate_range("2025-01-06", periods=4)
    return _garch_fit().model_copy(
        update={
            "conditional_volatility": [
                VolatilityPoint(timestamp=day.to_pydatetime(), volatility=volatility)
                for day, volatility in zip(days, [0.2, 0.4, 0.25, 0.3])
            ],
            "forecast": [
                VolatilityForecastStep(step=step, volatility=0.3) for step in range(1, 64)
            ],
        }
    )


def _screened(symbol: str, rank: int, **metrics: Any) -> ScreenedStock:
    """A stock in the screened universe with the given metrics."""
    fields: dict[str, Any] = {
        "symbol": symbol,
        "name": f"{symbol} Inc.",
        "exchange": "NASDAQ",
        "cik": rank,
        "market_cap_source": "provider",
        "market_cap_rank": rank,
        "price": 100.0,
        "market_cap": 1e12 / rank,
        "avg_dollar_volume": 1e8,
        "industry": "Consumer Electronics",
    }
    return ScreenedStock(**(fields | metrics))


ANALYZABLE = TickerInfo(symbol="AAPL", name="Apple Inc.", market_cap=4e12, source="t")
"""A snapshot complete enough that a full analysis carries no notice."""

PEER_GROUP = PeerGroup(
    stock=_screened("AAPL", 1, pe_ratio=30.0),
    market_cap_rank=1,
    kind="industry",
    name="Consumer Electronics",
    peers=[_screened(f"P{i}", i + 2, pe_ratio=10.0 + 4 * i) for i in range(10)],
    universe_size=3832,
    prices_as_of=date(2026, 10, 21),
)

billed_keys: list[str | None] = []
"""The Anthropic key each faked analysis was written with."""


def _serve_analysis(
    monkeypatch: pytest.MonkeyPatch,
    info: TickerInfo | Exception,
    frame: pd.DataFrame | Exception,
    report: InvestmentThesis | RiskSummary | Exception,
    filings: list[Filing] | Exception | None = None,
    factors: pd.DataFrame | Exception | None = None,
    financials: Financials | Exception | None = None,
    garch: GarchFit | Exception | None = None,
    peers: PeerGroup | Exception | None = PEER_GROUP,
    news: CompanyNews | Exception | None = None,
    signals: MarketSignals | Exception | None = None,
) -> list[AnalysisCall]:
    """Fake the fetchers and the research agent; return the agent's recorded calls.

    The EDGAR fetch returns ``filings``, or no filings when omitted. The factor fetch
    returns ``factors``, or by default factors on every date of ``frame``. The financials
    fetch returns ``financials``, or the sample financials when omitted. The GARCH fit
    returns ``garch``, or a small daily fit when omitted, the screener's peer lookup
    returns ``peers``, the news fetch ``news``, or two recent articles when omitted, and
    the signals fetch ``signals``, or a month of ratings and a purchase when omitted.
    """
    calls: list[AnalysisCall] = []

    async def fake_factors(model: str) -> pd.DataFrame:
        assert model == "carhart4"
        if isinstance(factors, Exception):
            raise factors
        if factors is not None:
            return factors
        dates = frame.index if isinstance(frame, pd.DataFrame) else pd.DatetimeIndex([])
        return _factor_table(pd.DatetimeIndex(dates))

    async def fake_info(symbol: str) -> TickerInfo:
        if isinstance(info, Exception):
            raise info
        return info

    async def fake_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        assert interval == "1d"
        if isinstance(frame, Exception):
            raise frame
        return frame

    async def fake_filings(symbol: str) -> list[Filing]:
        if isinstance(filings, Exception):
            raise filings
        return filings or []

    async def fake_financials(symbol: str) -> Financials:
        if isinstance(financials, Exception):
            raise financials
        return financials or sample_financials()

    async def fake_write(
        context: AnalysisContext, kind: str, filings: list[Filing], *, client: AsyncAnthropic
    ) -> tuple[InvestmentThesis | RiskSummary, str]:
        calls.append((context, kind, filings))
        billed_keys.append(client.api_key)
        if isinstance(report, Exception):
            raise report
        return report, "claude-opus-5-5"

    monkeypatch.setattr(research, "fetch_ticker_info", fake_info)
    monkeypatch.setattr(research, "fetch_price_history", fake_history)
    monkeypatch.setattr(research, "fetch_latest_filings", fake_filings)
    monkeypatch.setattr(research, "fetch_factors", fake_factors)

    async def fake_library(model: str) -> pd.DataFrame:
        assert model == "ff5"
        if isinstance(factors, Exception):
            raise factors
        table = await fake_factors("carhart4")
        rng = np.random.default_rng(1)
        five = table.drop(columns=["Mom"])
        five["RMW"] = rng.normal(0, 0.01, len(five))
        five["CMA"] = rng.normal(0, 0.01, len(five))
        return five[["Mkt-RF", "SMB", "HML", "RMW", "CMA", "RF"]]

    monkeypatch.setattr(research, "library_factors", fake_library)

    async def fake_garch(closes: pd.Series, periods_per_year: int, horizon: int) -> GarchFit:
        assert (periods_per_year, horizon) == (252, 63)
        if isinstance(garch, Exception):
            raise garch
        return garch or _analysis_garch_fit()

    async def fake_peers(session: object, symbol: str, universe: object) -> PeerGroup | None:
        if isinstance(peers, Exception):
            raise peers
        return peers

    async def fake_news(symbol: str, days: int = 14) -> CompanyNews:
        if isinstance(news, Exception):
            raise news
        return news or _recent_news(symbol)

    monkeypatch.setattr(research, "fetch_financials_filled", fake_financials)

    async def fake_signals(symbol: str, today: date) -> MarketSignals:
        if isinstance(signals, Exception):
            raise signals
        return signals or _signals(symbol, today)

    monkeypatch.setattr(research, "fetch_company_news", fake_news)
    monkeypatch.setattr(research, "fetch_signals", fake_signals)

    async def no_metrics(symbol: str) -> CompanyMetrics:
        raise ProviderNotConfiguredError("No key gives key metrics.")

    monkeypatch.setattr(research, "fetch_company_metrics", no_metrics)
    monkeypatch.setattr(research, "fit_garch", fake_garch)

    async def a_universe(session: object) -> object:
        return object()  # Stands in for the user's own universe, which fake_peers reads.

    monkeypatch.setattr(research, "visible_universe", a_universe)
    monkeypatch.setattr(research, "peer_group", fake_peers)
    monkeypatch.setattr(research, "write_analysis", fake_write)
    return calls


def _recent_news(symbol: str, stale: bool = False) -> CompanyNews:
    """Two articles about ``symbol`` from the last two days."""
    now = datetime.now(timezone.utc)
    return CompanyNews(
        symbol=symbol.upper(),
        start=now.date() - timedelta(days=13),
        end=now.date(),
        articles=[
            NewsArticle(
                published_at=now - timedelta(hours=hours),
                headline=headline,
                summary=summary,
                source=source,
                url=f"https://news.example.com/{hours}",
            )
            for hours, headline, summary, source in (
                (2, "Apple unveils new chips", "The company showed new processors.", "Reuters"),
                (30, "Apple shares slip", None, "Yahoo"),
            )
        ],
        fetched_at=now - timedelta(minutes=1),
        stale=stale,
    )


def _signals(symbol: str, today: date, notice: str | None = None) -> MarketSignals:
    """A month of analyst ratings, a beaten quarter, and one insider purchase."""
    return MarketSignals(
        symbol=symbol.upper(),
        recommendations=[
            RecommendationMonth(
                period=today.replace(day=1), strong_buy=10, buy=20, hold=5, sell=1, strong_sell=0
            )
        ],
        earnings=[
            EarningsSurprise(
                period=today - timedelta(days=60),
                actual=1.1,
                estimate=1.0,
                surprise=0.1,
                surprise_percent=0.1,
            )
        ],
        insider_trades=[
            InsiderTrade(
                name="Jane Doe",
                transaction_date=today - timedelta(days=5),
                code="P",
                shares=1000,
                price=150.0,
                value=150_000.0,
            )
        ],
        insider_window=(today - timedelta(days=90), today),
        notice=notice,
    )


def _factor_table(dates: pd.DatetimeIndex) -> pd.DataFrame:
    """Carhart factor returns and RF on ``dates``, without time zone."""
    rng = np.random.default_rng(0)
    index = pd.DatetimeIndex(dates).normalize()
    columns = ["Mkt-RF", "SMB", "HML", "Mom"]
    table = pd.DataFrame(rng.normal(0, 0.01, (len(index), 4)), index=index, columns=columns)
    table["RF"] = 0.0001
    return table


def _filing(form: str = "10-K", truncated: bool = False, sections: bool = True) -> Filing:
    """Build a filing with a Risk Factors section, or none."""
    return Filing(
        form=form,  # type: ignore[arg-type]
        accession_number="0000320193-24-000123",
        filed=date(2024, 11, 1),
        period_of_report=date(2024, 9, 28),
        url="https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/aapl.htm",
        sections=(
            [FilingSection(title="Item 1A. Risk Factors", text="Supply risk.", truncated=truncated)]
            if sections
            else []
        ),
    )


def _recent_frame() -> pd.DataFrame:
    """Daily bars covering the last year, rising steadily."""
    now = pd.Timestamp.now()
    frame = _daily_frame(now - pd.DateOffset(years=1), now)
    frame["Close"] = [100.0 + i + (i % 3) for i in range(len(frame))]
    return frame


THESIS = InvestmentThesis(
    headline="Steady uptrend.",
    stance="bullish",
    conviction="low",
    summary="Prices rose.",
    supporting_points=["Positive return."],
    counterpoints=["Short sample."],
    what_would_change_the_view=["A reversal."],
    data_limitations=["No fundamentals."],
)


def test_analysis_returns_report_and_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """The report is returned with the data it was written from."""
    info = TickerInfo(symbol="AAPL", name="Apple Inc.", source="fmp")
    calls = _serve_analysis(monkeypatch, info, _recent_frame(), THESIS)

    response = client.post("/api/v1/stocks/aapl/analysis", json={"kind": "thesis"})

    assert response.status_code == 200
    body = response.json()
    assert body["symbol"] == "AAPL"
    assert body["kind"] == "thesis"
    assert body["model"] == "claude-opus-5-5"
    assert body["report"] == THESIS.model_dump()
    assert body["context"]["ticker"]["name"] == "Apple Inc."
    assert body["context"]["coverage"] == "full"
    assert body["context"]["prices"]["period_return"] > 0
    context, kind, _ = calls[0]
    assert kind == "thesis"
    assert context.period == "1y"


def test_analysis_defaults_without_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no body, a one-year thesis is written."""
    info = TickerInfo(symbol="AAPL", source="fmp")
    calls = _serve_analysis(monkeypatch, info, _recent_frame(), THESIS)

    response = client.post("/api/v1/stocks/AAPL/analysis")

    assert response.status_code == 200
    assert calls[0][0].period == "1y"
    assert calls[0][1] == "thesis"


def test_analysis_rejects_unknown_kind() -> None:
    """Unknown report kinds and periods fail request validation."""
    assert client.post("/api/v1/stocks/AAPL/analysis", json={"kind": "memo"}).status_code == 422
    assert client.post("/api/v1/stocks/AAPL/analysis", json={"period": "1d"}).status_code == 422


def test_analysis_without_snapshot_uses_prices_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed snapshot fetch degrades to a price-only analysis with a notice."""
    calls = _serve_analysis(monkeypatch, DataFetchError("down"), _recent_frame(), THESIS)

    response = client.post("/api/v1/stocks/AAPL/analysis", json={"kind": "thesis"})

    assert response.status_code == 200
    context = calls[0][0]
    assert context.ticker.source == "unavailable"
    assert context.notice is not None and "snapshot" in context.notice


def test_analysis_maps_unknown_symbol_to_404(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unknown symbols are 404s and never reach the model."""
    calls = _serve_analysis(
        monkeypatch,
        SymbolNotFoundError("Unknown ticker symbol 'ZZZZ'."),
        SymbolNotFoundError("Unknown ticker symbol 'ZZZZ'."),
        THESIS,
    )

    response = client.post("/api/v1/stocks/ZZZZ/analysis")

    assert response.status_code == 404
    assert calls == []


def test_analysis_maps_short_history_to_422(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows too short to summarize are 422s and never reach the model."""
    now = pd.Timestamp.now()
    frame = _daily_frame(now - pd.Timedelta(days=10), now)
    calls = _serve_analysis(monkeypatch, TickerInfo(symbol="NEW", source="fmp"), frame, THESIS)

    response = client.post("/api/v1/stocks/NEW/analysis")

    assert response.status_code == 422
    assert calls == []


@pytest.mark.parametrize(
    ("error", "status_code"),
    [
        (AINotConfiguredError("no key"), 403),
        (AIRefusalError("declined"), 422),
        (AIUnavailableError("down"), 502),
        (AnalysisError("truncated"), 502),
    ],
)
def test_analysis_maps_ai_errors(
    monkeypatch: pytest.MonkeyPatch, error: AnalysisError, status_code: int
) -> None:
    """AI failures map to status codes with their message leading the detail."""
    info = TickerInfo(symbol="AAPL", source="fmp")
    _serve_analysis(monkeypatch, info, _recent_frame(), error)

    response = client.post("/api/v1/stocks/AAPL/analysis")

    assert response.status_code == status_code
    assert response.json()["detail"].startswith(str(error))


def test_analysis_rate_limit_sets_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rate limits are 503s that pass on the retry hint."""
    info = TickerInfo(symbol="AAPL", source="fmp")
    _serve_analysis(monkeypatch, info, _recent_frame(), AIRateLimitError("slow down", 12))

    response = client.post("/api/v1/stocks/AAPL/analysis")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "12"


def test_analysis_passes_filings_to_the_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Filing text goes to the agent; the response lists the filings without their text."""
    info = TickerInfo(symbol="AAPL", market_cap=4e12, source="fmp")
    filing = _filing()
    calls = _serve_analysis(monkeypatch, info, _recent_frame(), THESIS, [filing])

    response = client.post("/api/v1/stocks/AAPL/analysis")

    assert response.status_code == 200
    context, _, filings = calls[0]
    assert filings == [filing]
    assert context.notice is None
    listed = response.json()["context"]["filings"]
    assert listed == [
        {
            "form": "10-K",
            "accession_number": filing.accession_number,
            "filed": "2024-11-01",
            "period_of_report": "2024-09-28",
            "url": filing.url,
            "sections": ["Item 1A. Risk Factors"],
            "truncated_sections": [],
        }
    ]
    assert "Supply risk." not in response.text


def test_analysis_notes_truncated_and_unreadable_filings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cut sections are noted, and filings without sections are noted and dropped."""
    info = TickerInfo(symbol="AAPL", source="fmp")
    filings = [_filing(truncated=True), _filing(form="10-Q", sections=False)]
    calls = _serve_analysis(monkeypatch, info, _recent_frame(), THESIS, filings)

    response = client.post("/api/v1/stocks/AAPL/analysis")

    assert response.status_code == 200
    context, _, passed = calls[0]
    assert passed == [filings[0]]
    assert context.filings[0].truncated_sections == ["Item 1A. Risk Factors"]
    assert context.notice is not None
    assert "cut short" in context.notice
    assert "10-Q filed 2024-11-01 could not be located" in context.notice


@pytest.mark.parametrize(
    ("error", "notice"),
    [
        (EdgarNotConfiguredError("unset"), "not configured"),
        (CompanyNotFoundError("none"), "AAPL has no SEC filings"),
        (FilingFetchError("down"), "could not be fetched"),
    ],
)
def test_analysis_without_filings_degrades_with_notice(
    monkeypatch: pytest.MonkeyPatch, error: Exception, notice: str
) -> None:
    """EDGAR failures never fail the request; the report is written from prices."""
    info = TickerInfo(symbol="AAPL", source="fmp")
    calls = _serve_analysis(monkeypatch, info, _recent_frame(), THESIS, error)

    response = client.post("/api/v1/stocks/AAPL/analysis")

    assert response.status_code == 200
    context, _, filings = calls[0]
    assert filings == []
    assert context.filings == []
    assert context.notice is not None and notice in context.notice


def test_analysis_can_skip_filings(monkeypatch: pytest.MonkeyPatch) -> None:
    """``include_filings: false`` never contacts EDGAR."""
    info = TickerInfo(symbol="AAPL", market_cap=4e12, source="fmp")
    calls = _serve_analysis(monkeypatch, info, _recent_frame(), THESIS, [_filing()])
    fetched: list[str] = []

    async def recording_fetch(symbol: str) -> list[Filing]:
        fetched.append(symbol)
        return [_filing()]

    monkeypatch.setattr(research, "fetch_latest_filings", recording_fetch)

    response = client.post("/api/v1/stocks/AAPL/analysis", json={"include_filings": False})

    assert response.status_code == 200
    assert fetched == []
    context, _, filings = calls[0]
    assert filings == []
    assert context.notice is None


def _serve_backtest_history(
    monkeypatch: pytest.MonkeyPatch,
    frame: pd.DataFrame | Exception,
    factors: pd.DataFrame | Exception | None = None,
) -> list[tuple[str, str]]:
    """Fake the backtest route's price and factor fetches; return the (period, interval)
    requested.

    The factor fetch returns ``factors``, or by default factors on every date of ``frame``.
    """
    calls: list[tuple[str, str]] = []

    async def fake_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        calls.append((period, interval))
        if isinstance(frame, Exception):
            raise frame
        return frame

    async def fake_factors(model: str) -> pd.DataFrame:
        if isinstance(factors, Exception):
            raise factors
        if factors is not None:
            return factors
        dates = frame.index if isinstance(frame, pd.DataFrame) else pd.DatetimeIndex([])
        return _factor_table(pd.DatetimeIndex(dates))

    monkeypatch.setattr(backtest, "fetch_price_history", fake_history)
    monkeypatch.setattr(backtest, "fetch_factors", fake_factors)
    return calls


def _weekly(frame: pd.DataFrame) -> pd.DataFrame:
    """Every fifth bar of ``frame``, standing in for weekly bars."""
    return frame.iloc[::5]


def _trending_frame(years: int) -> pd.DataFrame:
    """Daily bars over the last ``years`` years: a rise, a fall, then a rise."""
    now = pd.Timestamp.now()
    frame = _daily_frame(now - pd.DateOffset(years=years), now)
    third = len(frame) // 3
    path = [100.0 + i for i in range(third)]
    path += [path[-1] - 0.5 * i for i in range(1, third + 1)]
    path += [path[-1] + i for i in range(1, len(frame) - len(path) + 1)]
    frame["Close"] = path
    return frame


def test_backtest_defaults_to_sma_crossover(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no body, a 50/200 crossover runs on five years of daily bars against buy-and-hold."""
    frame = _trending_frame(5)
    calls = _serve_backtest_history(monkeypatch, frame)

    response = client.post("/api/v1/stocks/spy/backtest")

    assert response.status_code == 200
    body = response.json()
    assert calls == [("5y", "1d")]
    assert body["symbol"] == "SPY"
    assert body["strategy"] == {
        "type": "sma_crossover",
        "fast": 50,
        "slow": 200,
        "allow_short": False,
    }
    assert body["periods_per_year"] == 252
    assert body["cost_bps"] == 5.0
    assert body["coverage"] == "full"
    assert 0 < body["exposure"] < 1
    assert body["trades"] >= 2
    assert len(body["equity_curve"]) == len(frame)
    assert body["equity_curve"][0]["strategy"] == 1.0
    assert body["equity_curve"][-1]["benchmark"] == pytest.approx(
        frame["Close"].iloc[-1] / frame["Close"].iloc[0]
    )
    for metrics in (body["metrics"], body["benchmark"]):
        assert set(metrics) >= {"total_return", "sharpe_ratio", "sortino_ratio", "max_drawdown"}
    assert body["benchmark"]["max_drawdown"] < body["metrics"]["max_drawdown"] <= 0


def test_backtest_buy_and_hold_equals_benchmark(monkeypatch: pytest.MonkeyPatch) -> None:
    """Buy-and-hold without costs scores the same as its benchmark."""
    _serve_backtest_history(monkeypatch, _trending_frame(2))

    response = client.post(
        "/api/v1/stocks/SPY/backtest",
        json={"strategy": {"type": "buy_and_hold"}, "period": "2y", "cost_bps": 0},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["metrics"] == body["benchmark"]
    assert body["trades"] == 1


def test_backtest_attributes_returns_to_factors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Daily backtests come with the strategy's alpha and Carhart betas by default."""
    _serve_backtest_history(monkeypatch, _trending_frame(2))

    response = client.post(
        "/api/v1/stocks/SPY/backtest",
        json={"strategy": {"type": "time_series_momentum", "lookback": 60}, "period": "2y"},
    )

    assert response.status_code == 200
    attribution = response.json()["attribution"]
    assert attribution["model"] == "carhart4"
    assert [e["factor"] for e in attribution["fit"]["exposures"]] == ["Mkt-RF", "SMB", "HML", "Mom"]
    assert "alpha" in attribution["fit"]


def test_backtest_cash_interest_raises_a_partly_flat_strategy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Earning the risk-free rate on idle capital adds to a strategy that is often flat."""
    _serve_backtest_history(monkeypatch, _trending_frame(2))
    body = {"strategy": {"type": "mean_reversion"}, "period": "2y", "attribution": None}

    without = client.post("/api/v1/stocks/SPY/backtest", json=body).json()
    with_cash = client.post(
        "/api/v1/stocks/SPY/backtest", json=body | {"cash_interest": True}
    ).json()

    assert with_cash["cash_interest"] is True
    assert with_cash["metrics"]["total_return"] > without["metrics"]["total_return"]
    assert with_cash["benchmark"] == without["benchmark"]
    assert without["attribution"] is None


def test_weekly_backtest_skips_attribution(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve_backtest_history(monkeypatch, _weekly(_trending_frame(5)))

    response = client.post(
        "/api/v1/stocks/SPY/backtest",
        json={"strategy": {"type": "buy_and_hold"}, "period": "5y", "interval": "1wk"},
    )

    assert response.status_code == 200
    assert response.json()["attribution"] is None
    assert "needs daily bars" in response.json()["notice"]


def test_missing_factor_data_degrades_or_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """Attribution alone degrades to a notice; cash interest cannot do without the rate."""
    _serve_backtest_history(monkeypatch, _trending_frame(2), factors=DataFetchError("down"))

    attribution_only = client.post("/api/v1/stocks/SPY/backtest", json={"period": "2y"})
    with_cash = client.post(
        "/api/v1/stocks/SPY/backtest", json={"period": "2y", "cash_interest": True}
    )

    assert attribution_only.status_code == 200
    assert attribution_only.json()["attribution"] is None
    assert "factor data could not be fetched" in attribution_only.json()["notice"]
    assert with_cash.status_code == 502


@pytest.mark.parametrize(
    "payload",
    [
        {"strategy": {"type": "sma_crossover", "fast": 200, "slow": 50}},
        {"strategy": {"type": "momentum"}},
        {"period": "1mo"},
        {"cost_bps": -1},
    ],
)
def test_backtest_rejects_invalid_requests(payload: dict[str, object]) -> None:
    """Crossed windows, unknown strategies, short periods, and negative costs fail validation."""
    assert client.post("/api/v1/stocks/SPY/backtest", json=payload).status_code == 422


def test_backtest_maps_short_history_to_422(monkeypatch: pytest.MonkeyPatch) -> None:
    """A recent listing too short for the slow average is a 422 that explains itself."""
    now = pd.Timestamp.now()
    _serve_backtest_history(monkeypatch, _daily_frame(now - pd.DateOffset(months=9), now))

    response = client.post("/api/v1/stocks/NEW/backtest", json={"period": "1y"})

    assert response.status_code == 422
    assert "200-bar moving average" in response.json()["detail"]


def test_backtest_maps_unknown_symbol_to_404(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unknown symbols are 404s."""
    _serve_backtest_history(monkeypatch, SymbolNotFoundError("Unknown ticker symbol 'ZZZZ'."))

    response = client.post("/api/v1/stocks/ZZZZ/backtest")

    assert response.status_code == 404


@pytest.mark.parametrize(
    "strategy",
    [
        {"type": "rsi"},
        {"type": "bollinger_bands"},
        {"type": "bollinger_bands", "mode": "breakout", "allow_short": True},
        {"type": "donchian_breakout"},
        {"type": "dual_momentum", "benchmark": "qqq"},
        {"type": "volatility_targeting", "max_leverage": 2.0},
        {"type": "macd", "allow_short": True},
    ],
)
def test_backtest_runs_each_built_in_strategy(
    monkeypatch: pytest.MonkeyPatch, strategy: dict[str, object]
) -> None:
    """Every strategy runs with its defaults and is echoed back in full."""
    _serve_backtest_history(monkeypatch, _trending_frame(5))

    response = client.post("/api/v1/stocks/SPY/backtest", json={"strategy": strategy})

    assert response.status_code == 200
    body = response.json()
    assert body["strategy"]["type"] == strategy["type"]
    assert 0 <= body["exposure"] <= 2
    assert len(body["equity_curve"]) == len(_trending_frame(5))


def test_dual_momentum_fetches_its_benchmark_on_the_same_bars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The benchmark is fetched over the same period and bar size as the asset."""
    frame = _trending_frame(5)
    symbols: list[tuple[str, str, str]] = []

    async def fake_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        symbols.append((symbol, period, interval))
        return frame

    _serve_backtest_history(monkeypatch, frame)
    monkeypatch.setattr(backtest, "fetch_price_history", fake_history)

    response = client.post(
        "/api/v1/stocks/AAPL/backtest",
        json={"strategy": {"type": "dual_momentum", "benchmark": "qqq"}, "interval": "1wk"},
    )

    assert response.status_code == 200
    assert sorted(symbols) == [("AAPL", "5y", "1wk"), ("QQQ", "5y", "1wk")]
    assert response.json()["strategy"]["benchmark"] == "QQQ"


@pytest.mark.parametrize(
    ("failure", "status_code", "message"),
    [
        (SymbolNotFoundError("Unknown ticker symbol 'NOPE'."), 422, "not a known symbol"),
        (DataFetchError("provider down"), 502, "could not be fetched: provider down"),
        (None, 422, "has no prices in this window"),
    ],
)
def test_dual_momentum_explains_a_benchmark_it_cannot_use(
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception | None,
    status_code: int,
    message: str,
) -> None:
    """An unknown, unavailable, or empty benchmark fails naming the benchmark, not the asset."""
    frame = _trending_frame(5)

    async def fake_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        if symbol == "AAPL":
            return frame
        if failure is not None:
            raise failure
        return frame.iloc[:0]

    _serve_backtest_history(monkeypatch, frame)
    monkeypatch.setattr(backtest, "fetch_price_history", fake_history)

    response = client.post(
        "/api/v1/stocks/AAPL/backtest",
        json={"strategy": {"type": "dual_momentum", "benchmark": "NOPE"}},
    )

    assert response.status_code == status_code
    assert "benchmark NOPE" in response.json()["detail"]
    assert message in response.json()["detail"]


def test_backtest_explains_history_too_short_for_a_new_strategy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A weekly window shorter than the strategy's lookback is a 422 naming the lookback."""
    _serve_backtest_history(monkeypatch, _weekly(_trending_frame(2)))

    response = client.post(
        "/api/v1/stocks/NEW/backtest",
        json={
            "strategy": {"type": "dual_momentum", "lookback": 252},
            "period": "2y",
            "interval": "1wk",
        },
    )

    assert response.status_code == 422
    assert "252-bar momentum lookback" in response.json()["detail"]


def _database_down(*args: object, **kwargs: object) -> object:
    """Stand in for a storage call while the database is unreachable."""
    raise OperationalError("SELECT 1", {}, ConnectionError("database is down"))


def test_backtest_is_stored_and_read_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run returns the ID it was stored under, and that ID returns the same result."""
    _serve_backtest_history(monkeypatch, _trending_frame(2))

    created = client.post(
        "/api/v1/stocks/spy/backtest", json={"strategy": {"type": "buy_and_hold"}, "period": "2y"}
    ).json()
    stored = client.get(f"/api/v1/backtests/{created['id']}")

    assert created["id"] is not None
    assert created["saved_at"] is not None
    assert stored.status_code == 200
    assert stored.json() == created


def test_stored_backtests_are_listed_and_filtered(monkeypatch: pytest.MonkeyPatch) -> None:
    """The listing summarizes stored runs newest first and filters by symbol and strategy."""
    _serve_backtest_history(monkeypatch, _trending_frame(5))
    spy = client.post("/api/v1/stocks/SPY/backtest").json()
    qqq = client.post(
        "/api/v1/stocks/QQQ/backtest", json={"strategy": {"type": "buy_and_hold"}}
    ).json()

    everything = client.get("/api/v1/backtests").json()
    only_spy = client.get("/api/v1/backtests", params={"symbol": "spy"}).json()
    only_hold = client.get("/api/v1/backtests", params={"strategy": "buy_and_hold"}).json()

    assert everything["total"] == 2
    assert [item["id"] for item in everything["items"]] == [qqq["id"], spy["id"]]
    assert everything["items"][1] == {
        "app_version": __version__,
        "id": spy["id"],
        "saved_at": spy["saved_at"],
        "symbol": "SPY",
        "symbols": None,
        "strategy": "sma_crossover",
        "period": "5y",
        "interval": "1d",
        "total_return": spy["metrics"]["total_return"],
        "sharpe_ratio": spy["metrics"]["sharpe_ratio"],
        "max_drawdown": spy["metrics"]["max_drawdown"],
        "benchmark_total_return": spy["benchmark"]["total_return"],
    }
    assert [item["id"] for item in only_spy["items"]] == [spy["id"]]
    assert [item["id"] for item in only_hold["items"]] == [qqq["id"]]


def test_stored_backtests_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """``limit`` and ``offset`` page through results while ``total`` counts them all."""
    _serve_backtest_history(monkeypatch, _trending_frame(2))
    ids = [
        client.post("/api/v1/stocks/SPY/backtest", json={"period": "2y"}).json()["id"]
        for _ in range(3)
    ]

    page = client.get("/api/v1/backtests", params={"limit": 2, "offset": 1}).json()

    assert page["total"] == 3
    assert page["limit"] == 2 and page["offset"] == 1
    assert [item["id"] for item in page["items"]] == ids[::-1][1:]


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 201}, {"offset": -1}, {"symbol": "BAD$"}, {"strategy": "momentum"}],
)
def test_backtest_listing_rejects_invalid_filters(params: dict[str, str | int]) -> None:
    """Out-of-range pages, malformed symbols, and unknown strategies fail validation."""
    assert client.get("/api/v1/backtests", params=params).status_code == 422


def test_unknown_backtest_is_404() -> None:
    """IDs never stored are 404s, and IDs that are not UUIDs are 422s."""
    missing = client.get("/api/v1/backtests/00000000-0000-4000-8000-000000000000")

    assert missing.status_code == 404
    assert client.get("/api/v1/backtests/not-a-uuid").status_code == 422


def test_stored_backtest_is_deleted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deleting a stored run is a 204, after which it is gone and a second delete is a 404."""
    _serve_backtest_history(monkeypatch, _trending_frame(2))
    backtest_id = client.post("/api/v1/stocks/SPY/backtest", json={"period": "2y"}).json()["id"]

    deleted = client.delete(f"/api/v1/backtests/{backtest_id}")

    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get(f"/api/v1/backtests/{backtest_id}").status_code == 404
    assert client.delete(f"/api/v1/backtests/{backtest_id}").status_code == 404


def test_backtest_is_returned_unsaved_when_the_database_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A database failure does not cost the caller the result, only its ID."""
    _serve_backtest_history(monkeypatch, _trending_frame(2))
    monkeypatch.setattr(backtest, "save_backtest", _database_down)

    response = client.post("/api/v1/stocks/SPY/backtest", json={"period": "2y"})

    assert response.status_code == 200
    assert response.json()["id"] is None
    assert response.json()["saved_at"] is None
    assert response.json()["metrics"]["total_return"] is not None


@pytest.mark.parametrize(
    ("method", "path", "target"),
    [
        ("GET", "/api/v1/backtests", "list_backtests"),
        ("GET", "/api/v1/backtests/00000000-0000-4000-8000-000000000000", "get_backtest"),
        ("DELETE", "/api/v1/backtests/00000000-0000-4000-8000-000000000000", "delete_backtest"),
    ],
)
def test_stored_backtest_routes_map_database_failure_to_503(
    monkeypatch: pytest.MonkeyPatch, method: str, path: str, target: str
) -> None:
    """Reading or deleting stored runs while the database is down is a 503."""
    monkeypatch.setattr(backtest, target, _database_down)

    response = client.request(method, path)

    assert response.status_code == 503
    assert response.json() == {"detail": "The backtest database is unavailable."}


# ── Custom strategies, scored from positions computed in the browser ──

CUSTOM = "/api/v1/stocks/SPY/backtest/custom"


def _stamps(index: pd.Index) -> list[str]:
    """ISO timestamps of ``index``, the fixtures' naive bars taken as UTC."""
    stamps = pd.DatetimeIndex(index)
    if stamps.tz is None:
        stamps = stamps.tz_localize("UTC")
    return [stamp.isoformat() for stamp in stamps]


def _custom(index: pd.Index, positions: list[float], **options: object) -> dict[str, object]:
    """A custom backtest body holding ``positions`` on the bars of ``index``."""
    return {
        "code": "def strategy(bars):\n    return bars['Close'] * 0 + 1",
        "timestamps": _stamps(index),
        "positions": positions,
        "period": "2y",
        "attribution": None,
    } | options


def _built_in(strategy: dict[str, object], **options: object) -> dict[str, Any]:
    """Run a built-in ``strategy`` on SPY over two years and return the result."""
    body = {"strategy": strategy, "period": "2y", "attribution": None} | options
    response = client.post("/api/v1/stocks/SPY/backtest", json=body)
    assert response.status_code == 200
    return dict(response.json())


def test_custom_all_long_scores_as_buy_and_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """Positions that are always 1.0 score exactly as the built-in buy-and-hold."""
    frame = _trending_frame(2)
    _serve_backtest_history(monkeypatch, frame)

    response = client.post(CUSTOM, json=_custom(frame.index, [1.0] * len(frame), cost_bps=0))

    assert response.status_code == 200
    body = response.json()
    expected = _built_in({"type": "buy_and_hold"}, cost_bps=0)
    for field in ("metrics", "benchmark", "trades", "exposure", "equity_curve"):
        assert body[field] == expected[field]
    assert body["metrics"] == body["benchmark"]


def test_custom_positions_score_as_the_built_in_strategy_they_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 10/30 crossover computed elsewhere matches the built-in one, costs, cash interest,
    and factor attribution included."""
    frame = _trending_frame(2)
    _serve_backtest_history(monkeypatch, frame)
    closes = frame["Close"]
    slow = closes.rolling(30).mean()
    positions = (closes.rolling(10).mean() > slow).astype(float).where(slow.notna(), 0.0)
    options = {"cost_bps": 5, "cash_interest": True, "attribution": "carhart4"}

    response = client.post(CUSTOM, json=_custom(frame.index, positions.tolist(), **options))

    assert response.status_code == 200
    body = response.json()
    expected = _built_in({"type": "sma_crossover", "fast": 10, "slow": 30}, **options)
    for field in ("metrics", "trades", "exposure", "equity_curve", "attribution"):
        assert body[field] == expected[field]
    assert body["attribution"] is not None
    assert body["cash_interest"] is True and body["cost_bps"] == 5


@pytest.mark.parametrize(("signal_bar", "total_return"), [(299, 0.10), (300, 0.0)])
def test_custom_positions_are_held_over_the_next_bar(
    monkeypatch: pytest.MonkeyPatch, signal_bar: int, total_return: float
) -> None:
    """A position set at a bar's close earns the next bar's return, never its own bar's."""
    frame = _trending_frame(2)
    frame["Close"] = [100.0] * 300 + [110.0] * (len(frame) - 300)
    _serve_backtest_history(monkeypatch, frame)
    positions = [1.0 if bar == signal_bar else 0.0 for bar in range(len(frame))]

    response = client.post(CUSTOM, json=_custom(frame.index, positions, cost_bps=0))

    assert response.status_code == 200
    assert response.json()["metrics"]["total_return"] == pytest.approx(total_return)


def test_custom_backtest_leaves_out_bars_published_since(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bars after the last timestamp, such as one published since the positions were
    computed, are not scored."""
    frame = _trending_frame(2)
    _serve_backtest_history(monkeypatch, frame)
    computed = frame.index[:-5]

    response = client.post(CUSTOM, json=_custom(computed, [1.0] * len(computed)))

    assert response.status_code == 200
    curve = response.json()["equity_curve"]
    assert len(curve) == len(computed)
    assert pd.Timestamp(curve[-1]["timestamp"]) == computed[-1]


def test_custom_timestamps_match_in_any_utc_offset(monkeypatch: pytest.MonkeyPatch) -> None:
    """New York bars, in EST and EDT, match the same instants written in Tokyo time."""
    frame = _trending_frame(2)
    new_york = pd.DatetimeIndex(frame.index).tz_localize("America/New_York")
    frame.index = new_york
    _serve_backtest_history(monkeypatch, frame)
    tokyo = [stamp.isoformat() for stamp in new_york.tz_convert("Asia/Tokyo")]
    body = _custom(frame.index, [1.0] * len(frame)) | {"timestamps": tokyo}

    response = client.post(CUSTOM, json=body)

    assert response.status_code == 200
    assert len(response.json()["equity_curve"]) == len(frame)


def test_custom_backtest_needs_a_position_for_every_bar(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bar between the first and last timestamps without a position is a 422 naming it."""
    frame = _trending_frame(2)
    _serve_backtest_history(monkeypatch, frame)
    gap = frame.index.delete(100)

    response = client.post(CUSTOM, json=_custom(gap, [1.0] * len(gap)))

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "1 bars" in detail and str(frame.index[100].date()) in detail


def test_custom_backtest_needs_positions_on_the_symbols_bars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Positions dated entirely outside the symbol's history are a 422."""
    frame = _trending_frame(2)
    _serve_backtest_history(monkeypatch, frame)
    earlier = pd.bdate_range("2001-01-01", periods=50)

    response = client.post(CUSTOM, json=_custom(earlier, [1.0] * 50))

    assert response.status_code == 422
    assert "No bars fall between" in response.json()["detail"]


THREE_BARS = ["2024-01-02T21:00:00+00:00", "2024-01-03T21:00:00+00:00", "2024-01-04T21:00:00+00:00"]


@pytest.mark.parametrize(
    "change",
    [
        {"positions": [1.0, float("nan"), 0.0]},
        {"positions": [1.0, float("inf"), 0.0]},
        {"positions": [1.0, 2.5, 0.0]},
        {"positions": [1.0, -3.0, 0.0]},
        {"positions": [1.0, 0.0]},
        {"positions": [], "timestamps": []},
        {"timestamps": list(reversed(THREE_BARS))},
        {"timestamps": [THREE_BARS[0], THREE_BARS[0], THREE_BARS[2]]},
        {"timestamps": ["2024-01-02T21:00:00", "2024-01-03T21:00:00", "2024-01-04T21:00:00"]},
        {"language": "rust"},
        {"code": "x" * 50_001},
    ],
)
def test_custom_backtest_rejects_invalid_requests(change: dict[str, object]) -> None:
    """Non-finite or out-of-range positions, mismatched lengths, unordered or naive
    timestamps, unknown languages, and oversized code fail validation."""
    body = {"code": "", "timestamps": THREE_BARS, "positions": [1.0, 0.0, 1.0]} | change

    response = client.post(
        CUSTOM, content=json.dumps(body), headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)


def test_custom_code_and_language_are_stored_with_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A custom run reads back with its source and language, and lists as ``custom``."""
    frame = _trending_frame(2)
    _serve_backtest_history(monkeypatch, frame)
    client.post("/api/v1/stocks/SPY/backtest", json={"period": "2y"})
    code = "#include <pyqxel.h>\nvoid strategy(const pyqxel::Bars&, std::span<double>) {}"

    created = client.post(
        CUSTOM, json=_custom(frame.index, [1.0] * len(frame), code=code, language="cpp")
    ).json()
    stored = client.get(f"/api/v1/backtests/{created['id']}").json()
    listed = client.get("/api/v1/backtests", params={"strategy": "custom"}).json()

    assert created["strategy"] == {"type": "custom", "language": "cpp", "code": code}
    assert stored == created
    assert [item["id"] for item in listed["items"]] == [created["id"]]
    assert listed["items"][0]["strategy"] == "custom"


def test_custom_language_defaults_to_python(monkeypatch: pytest.MonkeyPatch) -> None:
    """Code sent without a language is stored as Python."""
    frame = _trending_frame(2)
    _serve_backtest_history(monkeypatch, frame)

    created = client.post(CUSTOM, json=_custom(frame.index, [1.0] * len(frame))).json()

    assert created["strategy"]["language"] == "python"


def test_built_in_backtests_reject_custom_strategies() -> None:
    """Custom code is scored only from its positions, never by the built-in route."""
    for path in ("/api/v1/stocks/SPY/backtest", "/api/v1/portfolio/backtest"):
        response = client.post(
            path,
            json={
                "strategy": {"type": "custom", "code": "def strategy(bars): ..."},
                "holdings": [{"symbol": "SPY", "weight": 1}],
            },
        )

        assert response.status_code == 422
        assert any(error["loc"][:2] == ["body", "strategy"] for error in response.json()["detail"])


def _serve_stream(
    monkeypatch: pytest.MonkeyPatch,
    items: list[AnalysisDelta | ModelFallback | WrittenReport],
    error: AnalysisError | None = None,
) -> list[AnalysisCall]:
    """Fake the fetchers and make the streaming agent yield ``items``, then ``error``."""
    calls = _serve_analysis(
        monkeypatch,
        TickerInfo(symbol="AAPL", source="fmp"),
        _recent_frame(),
        THESIS,
    )

    async def fake_stream(
        context: AnalysisContext, kind: str, filings: list[Filing], *, client: AsyncAnthropic
    ) -> AsyncIterator[AnalysisDelta | ModelFallback | WrittenReport]:
        calls.append((context, kind, filings))
        billed_keys.append(client.api_key)
        for item in items:
            yield item
        if error is not None:
            raise error

    monkeypatch.setattr(research, "stream_analysis", fake_stream)
    return calls


def _sse_events(body: str) -> list[tuple[str, object]]:
    """Parse an SSE body into ``(event, data)`` pairs, skipping comments."""
    events: list[tuple[str, object]] = []
    for chunk in body.strip().split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in chunk.splitlines() if not line.startswith(":")
        )
        if fields:
            events.append((fields["event"], json.loads(fields["data"])))
    return events


def test_analysis_stream_sends_context_fragments_and_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stream opens with the context, relays fragments, and ends with the result."""
    calls = _serve_stream(
        monkeypatch,
        [
            AnalysisDelta(channel="thinking", text="Weighing momentum."),
            AnalysisDelta(channel="report", text='{"headline"'),
            ModelFallback(from_model="claude-opus-5-5", to_model="claude-opus-4-8"),
            WrittenReport(report=THESIS, model="claude-opus-4-8"),
        ],
    )

    response = client.post("/api/v1/stocks/aapl/analysis/stream", json={"kind": "thesis"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _sse_events(response.text)
    assert [name for name, _ in events] == [
        "context",
        "thinking",
        "report",
        "fallback",
        "result",
    ]
    assert events[0][1]["ticker"]["symbol"] == "AAPL"  # type: ignore[index]
    assert events[1][1] == {"channel": "thinking", "text": "Weighing momentum."}
    assert events[3][1] == {
        "from_model": "claude-opus-5-5",
        "to_model": "claude-opus-4-8",
    }
    result = events[4][1]
    assert result["symbol"] == "AAPL"  # type: ignore[index]
    assert result["report"] == THESIS.model_dump()  # type: ignore[index]
    assert result["model"] == "claude-opus-4-8"  # type: ignore[index]
    assert calls[-1][1] == "thesis"


def test_analysis_stream_reports_ai_errors_as_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AI failures after the stream opens arrive as an error event with the mapped status."""
    _serve_stream(
        monkeypatch,
        [AnalysisDelta(channel="report", text="{")],
        AIRateLimitError("Rate limited.", retry_after=12),
    )

    response = client.post("/api/v1/stocks/AAPL/analysis/stream")

    events = _sse_events(response.text)
    assert [name for name, _ in events] == ["context", "report", "error"]
    assert events[-1][1] == {
        "status": 503,
        "detail": "Rate limited.",
        "retry_after": 12,
    }


def test_analysis_stream_data_errors_are_http_statuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Data problems fail the request before the stream opens, as on the non-streaming route."""
    _serve_analysis(
        monkeypatch,
        SymbolNotFoundError("Unknown ticker symbol 'ZZZZ'."),
        SymbolNotFoundError("Unknown ticker symbol 'ZZZZ'."),
        THESIS,
    )

    response = client.post("/api/v1/stocks/ZZZZ/analysis/stream")

    assert response.status_code == 404
    assert response.json() == {"detail": "Unknown ticker symbol 'ZZZZ'."}


# Fallback replay: the real Anthropic SDK parses canned SSE bytes, laid out as the
# refusals-and-fallback docs describe, served by a mock transport. This covers the SDK's
# stream accumulation, the agent and the route; only Anthropic's servers are faked.

REQUESTED_MODEL = get_settings().anthropic_model
FALLBACK_MODEL = "claude-opus-4-8"


def _sse(events: list[dict[str, Any]]) -> bytes:
    """Encode Messages API stream events as SSE bytes."""
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _message_start(model: str) -> dict[str, Any]:
    message: dict[str, Any] = {
        "id": "msg_replay",
        "type": "message",
        "role": "assistant",
        "content": [],
        "model": model,
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 1200, "output_tokens": 1},
    }
    return {"type": "message_start", "message": message}


def _block(index: int, block: dict[str, Any], deltas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A content block's start, deltas, and stop events."""
    return [
        {"type": "content_block_start", "index": index, "content_block": block},
        *({"type": "content_block_delta", "index": index, "delta": d} for d in deltas),
        {"type": "content_block_stop", "index": index},
    ]


def _text_block(index: int, *chunks: str) -> list[dict[str, Any]]:
    return _block(
        index, {"type": "text", "text": ""}, [{"type": "text_delta", "text": c} for c in chunks]
    )


def _fallback_block(index: int, category: str) -> list[dict[str, Any]]:
    block = {
        "type": "fallback",
        "from": {"model": REQUESTED_MODEL},
        "to": {"model": FALLBACK_MODEL},
        "trigger": {"type": "refusal", "category": category},
    }
    return _block(index, block, [])


def _usage(model: str, kind: str) -> dict[str, Any]:
    """One ``usage.iterations`` entry."""
    return {
        "type": kind,
        "model": model,
        "input_tokens": 1200,
        "output_tokens": 300,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }


def _end(
    stop_reason: str, iterations: list[dict[str, Any]], category: str | None = None
) -> list[dict[str, Any]]:
    """The closing ``message_delta`` and ``message_stop`` events."""
    details = None
    if stop_reason == "refusal":
        details = {"type": "refusal", "category": category, "explanation": None}
    delta = {"stop_reason": stop_reason, "stop_sequence": None, "stop_details": details}
    usage = {"output_tokens": 600, "iterations": iterations}
    return [{"type": "message_delta", "delta": delta, "usage": usage}, {"type": "message_stop"}]


def _replay(monkeypatch: pytest.MonkeyPatch, events: list[dict[str, Any]]) -> list[httpx2.Request]:
    """Serve ``events`` to the agent's Anthropic client; return the requests it made."""
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=_sse(events)
        )

    anthropic_client = AsyncAnthropic(
        api_key="test-key",
        max_retries=0,
        http_client=DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    monkeypatch.setattr(research, "anthropic_client", lambda api_key: anthropic_client)
    _serve_analysis(monkeypatch, TickerInfo(symbol="AAPL", source="fmp"), _recent_frame(), THESIS)
    return requests


def _post_stream() -> list[tuple[str, Any]]:
    response = client.post("/api/v1/stocks/AAPL/analysis/stream", json={"kind": "thesis"})
    assert response.status_code == 200
    return _sse_events(response.text)


def test_replayed_mid_output_fallback_completes_the_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A decline part-way through keeps the partial text, which the fallback continues.

    The SDK names the fallback model even though ``message_start`` named the requested
    one, and the report split across two text blocks validates as one.
    """
    report = THESIS.model_dump_json()
    cut = len(report) // 3
    thinking = _block(
        0,
        {"type": "thinking", "thinking": "", "signature": ""},
        [
            {"type": "thinking_delta", "thinking": "Weighing momentum."},
            {"type": "signature_delta", "signature": "sig"},
        ],
    )
    events = [
        _message_start(REQUESTED_MODEL),
        *thinking,
        *_text_block(1, report[:cut]),
        *_fallback_block(2, "bio"),
        *_text_block(3, report[cut : 2 * cut], report[2 * cut :]),
        *_end(
            "end_turn",
            [_usage(REQUESTED_MODEL, "message"), _usage(FALLBACK_MODEL, "fallback_message")],
        ),
    ]
    requests = _replay(monkeypatch, events)

    events_out = _post_stream()

    assert [name for name, _ in events_out] == [
        "context",
        "thinking",
        "report",
        "fallback",
        "report",
        "report",
        "result",
    ]
    assert events_out[3][1] == {"from_model": REQUESTED_MODEL, "to_model": FALLBACK_MODEL}
    streamed = "".join(data["text"] for name, data in events_out if name == "report")
    assert streamed == report
    result = events_out[-1][1]
    assert result["model"] == FALLBACK_MODEL
    assert result["report"] == THESIS.model_dump()

    body = json.loads(requests[0].content)
    assert body["stream"] is True
    assert body["fallbacks"] == "default"
    assert FALLBACK_BETA in requests[0].headers["anthropic-beta"]


def test_replayed_fallback_before_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """A decline before any output: the stream opens on the fallback model, block first."""
    report = THESIS.model_dump_json()
    events = [
        _message_start(FALLBACK_MODEL),
        *_fallback_block(0, "frontier_llm"),
        *_text_block(1, report),
        *_end(
            "end_turn",
            [_usage(REQUESTED_MODEL, "message"), _usage(FALLBACK_MODEL, "fallback_message")],
        ),
    ]
    _replay(monkeypatch, events)

    events_out = _post_stream()

    assert [name for name, _ in events_out] == ["context", "fallback", "report", "result"]
    assert events_out[-1][1]["model"] == FALLBACK_MODEL


def test_replayed_refusal_without_fallback_is_an_error_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A category with no recommended fallback ends the stream in a refusal error."""
    events = [
        _message_start(REQUESTED_MODEL),
        *_text_block(0, '{"headline": "Mom'),
        *_end("refusal", [_usage(REQUESTED_MODEL, "message")], category="cyber"),
    ]
    _replay(monkeypatch, events)

    events_out = _post_stream()

    assert [name for name, _ in events_out] == ["context", "report", "error"]
    error = events_out[-1][1]
    assert error["status"] == 422
    assert "cyber" in error["detail"]


def _count_history_fetches(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Wrap the research route's (already faked) price fetch to record each call's period."""
    calls: list[str] = []
    fetch: Callable[[str, str, str], Awaitable[pd.DataFrame]] = getattr(
        research, "fetch_price_history"
    )

    async def counting(symbol: str, period: str, interval: str) -> pd.DataFrame:
        calls.append(period)
        return await fetch(symbol, period, interval)

    monkeypatch.setattr(research, "fetch_price_history", counting)
    return calls


def test_repeated_analysis_is_served_from_the_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same request again reuses the stored report without fetching data or asking Claude.

    Redis is off in tests, so this shows reuse needs only the database.
    """
    calls = _serve_analysis(
        monkeypatch, TickerInfo(symbol="AAPL", source="t"), _recent_frame(), THESIS
    )
    fetches = _count_history_fetches(monkeypatch)

    first = client.post("/api/v1/stocks/AAPL/analysis", json={"period": "1y"}).json()
    second = client.post("/api/v1/stocks/aapl/analysis", json={"period": "1y"}).json()

    assert len(calls) == 1
    # The window and the GARCH forecast's five years, fetched for the first report only.
    assert sorted(fetches) == ["1y", "5y"]
    assert first["cached"] is False
    assert first["id"] is not None
    assert second["cached"] is True
    assert {**second, "cached": False} == first


def test_analysis_cache_respects_options_and_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another kind of report, or ``refresh``, has Claude write a new one."""
    calls = _serve_analysis(
        monkeypatch, TickerInfo(symbol="AAPL", source="t"), _recent_frame(), THESIS
    )

    client.post("/api/v1/stocks/AAPL/analysis", json={"kind": "thesis"})
    client.post("/api/v1/stocks/AAPL/analysis", json={"kind": "risk"})
    refreshed = client.post(
        "/api/v1/stocks/AAPL/analysis", json={"kind": "thesis", "refresh": True}
    )
    reused = client.post("/api/v1/stocks/AAPL/analysis", json={"kind": "thesis"})

    assert [kind for _, kind, _ in calls] == ["thesis", "risk", "thesis"]
    assert refreshed.json()["cached"] is False
    assert reused.json()["cached"] is True
    assert reused.json()["generated_at"] == refreshed.json()["generated_at"]


def test_a_report_with_added_context_is_never_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The person's context makes each report their own: it is written anew, given to
    Claude, and not served to a request without that context."""
    calls = _serve_analysis(
        monkeypatch, TickerInfo(symbol="AAPL", source="t"), _recent_frame(), THESIS
    )
    body = {"kind": "thesis", "extra_context": "Analyst day notes: services margin 75%."}

    first = client.post("/api/v1/stocks/AAPL/analysis", json=body).json()
    again = client.post("/api/v1/stocks/AAPL/analysis", json=body).json()
    plain = client.post("/api/v1/stocks/AAPL/analysis", json={"kind": "thesis"}).json()

    assert [kind for _, kind, _ in calls] == ["thesis", "thesis", "thesis"]
    assert first["context"]["additional_context"] == body["extra_context"]
    assert not again["cached"] and not plain["cached"]
    assert plain["context"]["additional_context"] is None


def test_failed_analysis_is_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """After an AI failure, the next request asks Claude again."""
    calls = _serve_analysis(
        monkeypatch,
        TickerInfo(symbol="AAPL", source="t"),
        _recent_frame(),
        AIUnavailableError("Claude is overloaded."),
    )

    assert client.post("/api/v1/stocks/AAPL/analysis").status_code == 502
    assert client.post("/api/v1/stocks/AAPL/analysis").status_code == 502
    assert len(calls) == 2


def test_streamed_analysis_is_cached_for_both_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A streamed report is reused by the streaming and non-streaming routes alike."""
    calls = _serve_stream(monkeypatch, [WrittenReport(report=THESIS, model="claude-opus-5-5")])

    streamed = _sse_events(client.post("/api/v1/stocks/AAPL/analysis/stream").text)
    restreamed = _sse_events(client.post("/api/v1/stocks/AAPL/analysis/stream").text)
    fetched = client.post("/api/v1/stocks/AAPL/analysis").json()

    assert len(calls) == 1
    assert [name for name, _ in restreamed] == ["context", "result"]
    assert restreamed[0][1] == streamed[0][1]
    assert restreamed[1][1] == {**streamed[-1][1], "cached": True}  # type: ignore[dict-item]
    assert fetched == restreamed[1][1]


def test_stored_analyses_are_listed_and_read_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every report written is kept, listed by headline, and readable in full by ID."""
    _serve_analysis(monkeypatch, TickerInfo(symbol="AAPL", source="t"), _recent_frame(), THESIS)
    thesis = client.post("/api/v1/stocks/AAPL/analysis", json={"kind": "thesis"}).json()
    risk = client.post("/api/v1/stocks/AAPL/analysis", json={"kind": "risk"}).json()

    listing = client.get("/api/v1/analyses").json()
    theses = client.get("/api/v1/analyses", params={"kind": "thesis", "symbol": "aapl"}).json()
    full = client.get(f"/api/v1/analyses/{thesis['id']}")

    assert listing["total"] == 2
    assert [item["id"] for item in listing["items"]] == [risk["id"], thesis["id"]]
    assert listing["items"][1] == {
        "app_version": __version__,
        "id": thesis["id"],
        "generated_at": thesis["generated_at"],
        "symbol": "AAPL",
        "kind": "thesis",
        "period": "1y",
        "include_filings": True,
        "model": "claude-opus-5-5",
        "effort": "medium",
        "headline": THESIS.headline,
    }
    assert [item["id"] for item in theses["items"]] == [thesis["id"]]
    assert full.status_code == 200
    assert full.json() == thesis


def test_a_stored_analysis_can_be_deleted_and_is_then_written_anew(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deleting a report removes it from the list, and asking again writes a new one
    instead of reusing it."""
    calls = _serve_analysis(
        monkeypatch, TickerInfo(symbol="AAPL", source="t"), _recent_frame(), THESIS
    )
    first = client.post("/api/v1/stocks/AAPL/analysis", json={"kind": "thesis"}).json()

    assert client.delete(f"/api/v1/analyses/{first['id']}").status_code == 204
    assert client.get("/api/v1/analyses").json()["total"] == 0
    assert client.get(f"/api/v1/analyses/{first['id']}").status_code == 404
    assert client.delete(f"/api/v1/analyses/{first['id']}").status_code == 404

    again = client.post("/api/v1/stocks/AAPL/analysis", json={"kind": "thesis"}).json()
    assert again["cached"] is False and again["id"] != first["id"]
    assert len(calls) == 2


def test_unknown_analysis_is_404() -> None:
    """IDs never stored are 404s, and IDs that are not UUIDs are 422s."""
    missing = client.get("/api/v1/analyses/00000000-0000-4000-8000-000000000000")

    assert missing.status_code == 404
    assert client.get("/api/v1/analyses/not-a-uuid").status_code == 422


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"offset": -1}, {"symbol": "BAD$"}, {"kind": "memo"}]
)
def test_analysis_listing_rejects_invalid_filters(params: dict[str, str | int]) -> None:
    """Out-of-range pages, malformed symbols, and unknown kinds fail validation."""
    assert client.get("/api/v1/analyses", params=params).status_code == 422


@pytest.mark.parametrize(
    ("path", "target"),
    [
        ("/api/v1/analyses", "list_analyses"),
        ("/api/v1/analyses/00000000-0000-4000-8000-000000000000", "get_analysis"),
    ],
)
def test_analysis_history_maps_database_failure_to_503(
    monkeypatch: pytest.MonkeyPatch, path: str, target: str
) -> None:
    """Reading stored analyses while the database is down is a 503."""
    monkeypatch.setattr(research, target, _database_down)

    response = client.get(path)

    assert response.status_code == 503
    assert response.json() == {"detail": "The analysis database is unavailable."}


def test_analysis_is_written_when_the_database_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """A database outage costs reuse and history, never the report itself."""
    calls = _serve_analysis(
        monkeypatch, TickerInfo(symbol="AAPL", source="t"), _recent_frame(), THESIS
    )
    monkeypatch.setattr(analysis_cache, "find_recent_analysis", _database_down)
    monkeypatch.setattr(analysis_cache, "save_analysis", _database_down)

    first = client.post("/api/v1/stocks/AAPL/analysis")
    second = client.post("/api/v1/stocks/AAPL/analysis")

    assert first.status_code == second.status_code == 200
    assert first.json()["id"] is None
    assert len(calls) == 2


def test_analysis_context_carries_factor_exposures(monkeypatch: pytest.MonkeyPatch) -> None:
    """Carhart exposures estimated over the window are given to the model."""
    calls = _serve_analysis(
        monkeypatch, TickerInfo(symbol="AAPL", market_cap=4e12, source="t"), _recent_frame(), THESIS
    )

    response = client.post("/api/v1/stocks/AAPL/analysis", json={"include_filings": False})

    assert response.status_code == 200
    factors = response.json()["context"]["factors"]
    assert factors["model"] == "carhart4"
    assert [e["factor"] for e in factors["fit"]["exposures"]] == ["Mkt-RF", "SMB", "HML", "Mom"]
    context, _, _ = calls[0]
    assert context.factors is not None
    assert context.factors.factor_data_end == _recent_frame().index[-1].date()
    assert context.notice is None
    # The Stock page's other model comes too, from the same public library.
    five = response.json()["context"]["factors_five"]
    assert five["model"] == "ff5"
    assert [e["factor"] for e in five["fit"]["exposures"]] == ["Mkt-RF", "SMB", "HML", "RMW", "CMA"]


def test_the_five_factor_fit_never_spends_the_users_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ETFs stood in for Ken French's data, the second model is left out: estimating
    its extra factors would fetch prices on the user's keys."""
    from app.data.etf_factors import ETF_SOURCE, FACTOR_SOURCE

    async def never(model: str) -> pd.DataFrame:
        raise AssertionError("not fetched")

    monkeypatch.setattr(research, "library_factors", never)
    estimated = _factor_table(pd.DatetimeIndex(_recent_frame().index))
    estimated.attrs[FACTOR_SOURCE] = ETF_SOURCE
    closes = _recent_frame()["Close"]

    assert asyncio.run(research._five_factor_context(closes, estimated)) is None
    assert asyncio.run(research._five_factor_context(closes, DataFetchError("down"))) is None


def test_analysis_context_carries_fundamentals(monkeypatch: pytest.MonkeyPatch) -> None:
    """The financials and the valuation built from the snapshot's market cap reach the model."""
    calls = _serve_analysis(
        monkeypatch,
        TickerInfo(symbol="AAPL", market_cap=1_000.0, source="t"),
        _recent_frame(),
        THESIS,
    )

    response = client.post("/api/v1/stocks/AAPL/analysis", json={"include_filings": False})

    assert response.status_code == 200
    fundamentals = response.json()["context"]["fundamentals"]
    assert fundamentals["financials"]["revenue"]["ttm"] == 400.0
    assert fundamentals["valuation"]["pe_ratio"] == 10.0
    context, _, _ = calls[0]
    assert context.fundamentals is not None
    assert context.fundamentals.valuation is not None


@pytest.mark.parametrize(
    ("error", "notice"),
    [
        (EdgarNotConfiguredError("unset"), "SEC financial data is not configured"),
        (CompanyNotFoundError("none"), "has no US GAAP or IFRS financial statements"),
        (FinancialsNotFoundError("none"), "has no US GAAP or IFRS financial statements"),
        (FilingFetchError("down"), "SEC financial data could not be fetched"),
    ],
)
def test_analysis_without_fundamentals_degrades_with_notice(
    monkeypatch: pytest.MonkeyPatch, error: Exception, notice: str
) -> None:
    """A failed financials fetch leaves fundamentals out and says why."""
    calls = _serve_analysis(
        monkeypatch,
        TickerInfo(symbol="AAPL", market_cap=1_000.0, source="t"),
        _recent_frame(),
        THESIS,
        financials=error,
    )

    response = client.post("/api/v1/stocks/AAPL/analysis", json={"include_filings": False})

    assert response.status_code == 200
    context, _, _ = calls[0]
    assert context.fundamentals is None
    assert context.notice is not None and notice in context.notice


@pytest.mark.parametrize(
    ("factors", "notice"),
    [
        (DataFetchError("library down"), "factor data could not be fetched"),
        (_factor_table(pd.bdate_range("2020-01-01", periods=50)), "too few days of the window"),
    ],
)
def test_analysis_without_factor_exposures_degrades_with_notice(
    monkeypatch: pytest.MonkeyPatch, factors: object, notice: str
) -> None:
    """Missing or non-overlapping factor data leaves exposures out, with a notice."""
    calls = _serve_analysis(
        monkeypatch,
        TickerInfo(symbol="AAPL", source="t"),
        _recent_frame(),
        THESIS,
        factors=factors,  # type: ignore[arg-type]
    )

    response = client.post("/api/v1/stocks/AAPL/analysis")

    assert response.status_code == 200
    context, _, _ = calls[0]
    assert context.factors is None
    assert context.notice is not None and notice in context.notice


def test_analysis_context_carries_garch_forecast(monkeypatch: pytest.MonkeyPatch) -> None:
    """A five-year GARCH fit is summarized for the model, without its in-sample series."""
    calls = _serve_analysis(monkeypatch, ANALYZABLE, _recent_frame(), THESIS)
    periods = _count_history_fetches(monkeypatch)

    response = client.post(
        "/api/v1/stocks/AAPL/analysis", json={"period": "1y", "include_filings": False}
    )

    assert response.status_code == 200
    assert sorted(periods) == ["1y", "5y"]
    forecast = response.json()["context"]["volatility_forecast"]
    assert forecast["current_volatility"] == 0.3
    assert forecast["current_percentile"] == 62.5
    assert [step["days"] for step in forecast["forecast"]] == [1, 5, 21, 63]
    assert "conditional_volatility" not in forecast
    context, _, _ = calls[0]
    assert context.volatility_forecast is not None
    assert context.volatility_ewma is None, "EWMA stands in only for a failed GARCH fit"
    assert context.notice is None


def test_analysis_context_carries_peer_percentiles(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stock's screening metrics are ranked among its peers for the model."""
    calls = _serve_analysis(monkeypatch, ANALYZABLE, _recent_frame(), THESIS)

    response = client.post("/api/v1/stocks/aapl/analysis", json={"include_filings": False})

    assert response.status_code == 200
    peers = response.json()["context"]["peers"]
    assert (peers["group"], peers["group_name"], peers["peers"]) == (
        "industry",
        "Consumer Electronics",
        10,
    )
    pe = next(metric for metric in peers["metrics"] if metric["field"] == "pe_ratio")
    # Peers' P/Es run 10 to 46 in steps of 4: five are below 30 and one equals it.
    assert pe == {
        "field": "pe_ratio",
        "value": 30.0,
        "peer_median": 28.0,
        "percentile": 55.0,
        "peers_with_data": 10,
    }
    context, _, _ = calls[0]
    assert context.peers is not None and context.notice is None
    # The same peer group names the stock's nearest-sized competitors in the peer table.
    table = context.peer_table
    assert table is not None and table.rows[0].symbol == "AAPL" and table.rows[0].subject
    assert {row.symbol for row in table.rows[1:]} == {"P0", "P1", "P2", "P3", "P4", "P5"}
    assert all(row.source == "screener" for row in table.rows)


def test_analysis_context_carries_recent_news(monkeypatch: pytest.MonkeyPatch) -> None:
    """Headlines and summaries are given to the model, without links."""
    calls = _serve_analysis(monkeypatch, ANALYZABLE, _recent_frame(), THESIS)

    response = client.post("/api/v1/stocks/aapl/analysis", json={"include_filings": False})

    assert response.status_code == 200
    news = response.json()["context"]["news"]
    assert (news["total_articles"], news["last_week_articles"]) == (2, 2)
    assert [article["headline"] for article in news["articles"]] == [
        "Apple unveils new chips",
        "Apple shares slip",
    ]
    assert news["articles"][0]["source"] == "Reuters"
    assert "url" not in news["articles"][0]
    context, _, _ = calls[0]
    assert context.news is not None and context.notice is None


@pytest.mark.parametrize(
    ("news", "notice"),
    [
        (NewsNotConfiguredError("no key"), "no usable Finnhub key"),
        (NewsPlanError("plan"), "Finnhub plan does not cover AAPL"),
        (NewsRateLimitError("limited"), "Finnhub rate limited"),
        (NewsFetchError("down"), "Finnhub could not be reached"),
    ],
)
def test_analysis_without_news_degrades_with_notice(
    monkeypatch: pytest.MonkeyPatch, news: Exception, notice: str
) -> None:
    """A report is still written without news, and the context says why it is missing."""
    calls = _serve_analysis(monkeypatch, ANALYZABLE, _recent_frame(), THESIS, news=news)

    response = client.post("/api/v1/stocks/AAPL/analysis", json={"include_filings": False})

    assert response.status_code == 200
    assert response.json()["context"]["news"] is None
    context, _, _ = calls[0]
    assert context.notice is not None and notice in context.notice


def test_analysis_notes_stale_news(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kept news served while Finnhub is down is used, with a notice of its age."""
    calls = _serve_analysis(
        monkeypatch, ANALYZABLE, _recent_frame(), THESIS, news=_recent_news("AAPL", stale=True)
    )

    response = client.post("/api/v1/stocks/AAPL/analysis", json={"include_filings": False})

    assert response.status_code == 200
    context, _, _ = calls[0]
    assert context.news is not None
    assert context.notice is not None and "the news is as of" in context.notice


def test_analysis_context_carries_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ratings, earnings, and insiders' totals are given to the model, not each trade."""
    calls = _serve_analysis(monkeypatch, ANALYZABLE, _recent_frame(), THESIS)

    response = client.post("/api/v1/stocks/aapl/analysis", json={"include_filings": False})

    assert response.status_code == 200
    signals = response.json()["context"]["signals"]
    assert signals["recommendations"][0]["buy"] == 20
    assert signals["earnings"][0]["surprise_percent"] == 0.1
    assert signals["insiders"]["purchases"] == 1
    assert signals["insiders"]["net_value"] == 150_000.0
    assert "insider_trades" not in signals
    context, _, _ = calls[0]
    assert context.notice is None


def test_analysis_context_carries_finnhub_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    """Finnhub's key metrics and peers are given to the model, with the filed revenue
    growth in place of Finnhub's, which is far off for banks."""
    calls = _serve_analysis(monkeypatch, ANALYZABLE, _recent_frame(), THESIS)

    async def fake_metrics(symbol: str) -> CompanyMetrics:
        found = KeyMetrics(forward_pe=25.0, revenue_growth_ttm=1.09)
        return CompanyMetrics(symbol=symbol.upper(), metrics=found, peers=["MSFT"])

    monkeypatch.setattr(research, "fetch_company_metrics", fake_metrics)

    response = client.post("/api/v1/stocks/aapl/analysis", json={"include_filings": False})

    metrics = response.json()["context"]["metrics"]
    assert metrics["metrics"]["forward_pe"] == 25.0 and metrics["peers"] == ["MSFT"]
    assert metrics["metrics"]["revenue_growth_ttm"] == pytest.approx(0.1)
    context, _, _ = calls[0]
    assert context.notice is None


def test_analysis_context_has_fomc_dates_without_a_finnhub_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Fed's meeting dates reach the model for every account; Finnhub's parts stay empty."""
    calls = _serve_analysis(monkeypatch, ANALYZABLE, _recent_frame(), THESIS)

    response = client.post("/api/v1/stocks/aapl/analysis", json={"include_filings": False})

    market = response.json()["context"]["market"]
    assert market["fomc_meetings"]
    assert market["major_earnings"] == [] and market["headlines"] == []
    context, _, _ = calls[0]
    assert context.alternative is None


def test_analysis_context_carries_alternative_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lobbying, contracts, patents, and 8-K dates are given to the model."""
    calls = _serve_analysis(monkeypatch, ANALYZABLE, _recent_frame(), THESIS)

    asked: list[date] = []

    async def fake_alternative(symbol: str, today: date) -> AlternativeRecords:
        asked.append(today)
        return AlternativeRecords(
            symbol=symbol.upper(),
            lobbying=[LobbyingFiling(year=2026, in_house=True, amount=1e6)],
            contracts=[GovernmentAward(action_date=today, recipient="Apple", value=5e7)],
            patents=[],
            filings=[SecFiling(form="8-K", filed=today)],
        )

    monkeypatch.setattr(research, "fetch_alternative", fake_alternative)

    response = client.post("/api/v1/stocks/aapl/analysis", json={"include_filings": False})

    alternative = response.json()["context"]["alternative"]
    assert alternative["contracts_total"] == 5e7
    assert alternative["lobbying_years"][0]["amount"] == 1e6
    assert alternative["recent_8k_dates"] == [asked[0].isoformat()]
    context, _, _ = calls[0]
    assert context.notice is None


def test_analysis_without_finnhub_key_notes_missing_signals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a Finnhub key the report is written without signals, and says so."""
    calls = _serve_analysis(
        monkeypatch,
        ANALYZABLE,
        _recent_frame(),
        THESIS,
        signals=ProviderNotConfiguredError("no key"),
    )

    response = client.post("/api/v1/stocks/AAPL/analysis", json={"include_filings": False})

    assert response.status_code == 200
    assert response.json()["context"]["signals"] is None
    context, _, _ = calls[0]
    assert context.notice is not None and "no usable Finnhub key" in context.notice


def test_analysis_passes_on_missing_signal_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Parts Finnhub could not supply are named in the context's notice."""
    calls = _serve_analysis(
        monkeypatch,
        ANALYZABLE,
        _recent_frame(),
        THESIS,
        signals=_signals("AAPL", date.today(), "Left out: the earnings calendar."),
    )

    client.post("/api/v1/stocks/AAPL/analysis", json={"include_filings": False})

    context, _, _ = calls[0]
    assert context.notice is not None and "the earnings calendar" in context.notice


@pytest.mark.parametrize(
    ("garch", "notice"),
    [
        (InsufficientDataError("short"), "needs about two years of daily returns"),
        (ModelFitError("no convergence"), "could not be fit"),
        (DataFetchError("down"), "five-year price history could not be fetched"),
    ],
)
def test_analysis_without_garch_forecast_degrades_with_notice(
    monkeypatch: pytest.MonkeyPatch, garch: Exception, notice: str
) -> None:
    """A GARCH fit that fails leaves the forecast out and says why, and EWMA stands in
    from the analysis period's prices, as on the Stock page."""
    calls = _serve_analysis(
        monkeypatch, TickerInfo(symbol="AAPL", source="t"), _recent_frame(), THESIS, garch=garch
    )

    response = client.post("/api/v1/stocks/AAPL/analysis")

    assert response.status_code == 200
    context, _, _ = calls[0]
    assert context.volatility_forecast is None
    assert context.notice is not None and notice in context.notice
    ewma = context.volatility_ewma
    assert ewma is not None and ewma.current_volatility > 0 and 0 <= ewma.current_percentile <= 100
    assert "EWMA estimate" in context.notice


@pytest.mark.parametrize(
    ("peers", "notice"),
    [
        (None, "AAPL is not in the screened universe"),
        (OperationalError("SELECT", {}, Exception("down")), "screener database is unavailable"),
    ],
)
def test_analysis_without_peers_degrades_with_notice(
    monkeypatch: pytest.MonkeyPatch, peers: Exception | None, notice: str
) -> None:
    """A stock outside the screened universe, or an unreadable universe, has no peers."""
    calls = _serve_analysis(
        monkeypatch, TickerInfo(symbol="AAPL", source="t"), _recent_frame(), THESIS, peers=peers
    )

    response = client.post("/api/v1/stocks/AAPL/analysis")

    assert response.status_code == 200
    context, _, _ = calls[0]
    assert context.peers is None
    assert context.notice is not None and notice in context.notice
