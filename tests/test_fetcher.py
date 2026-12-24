"""Tests for the market data fetcher: whose key pays, which provider answers, and parsing.

FMP is reached through a mock transport and the other providers through fakes, so no test
touches the network.
"""

import asyncio
from dataclasses import replace
import math
from collections.abc import Callable, Iterator
from datetime import date, datetime, timezone
from typing import Any

import httpx2
import pandas as pd
import pytest
from fakeredis import FakeAsyncRedis
from pydantic import SecretStr

from app.core.cache import KEY_PREFIX, configure_cache
from app.core.credentials import ProviderKeys, current_provider_keys, use_provider_keys
from app.data import fetcher
from app.data.fetcher import (
    DataFetchError,
    ProviderNotConfiguredError,
    ProviderPlanError,
    SymbolNotFoundError,
)
from app.models.stock import TickerInfo

pytestmark = pytest.mark.asyncio

PROFILE = [{"companyName": "Apple Inc.", "currency": "USD", "exchange": "NASDAQ",
            "sector": "Technology", "industry": "Consumer Electronics",
            "marketCap": 3.0e12, "price": 200.0}]  # fmt: skip


@pytest.fixture(autouse=True)
def no_provider_keys() -> Iterator[None]:
    """Start each test as a user without an FMP key."""
    use_provider_keys(ProviderKeys())
    yield
    use_provider_keys(ProviderKeys())


def _fmp_key(key: str = "fmp-user-key", also: str | None = None) -> None:
    """Act as a user whose FMP key is ``key``, and who also has a key for ``also``."""
    others: dict[str, Any] = {} if also is None else {also: SecretStr(f"{also}-key")}
    use_provider_keys(replace(ProviderKeys(fmp=SecretStr(key)), **others))


FmpHandler = Callable[[str, dict[str, str]], object]


def _serve_fmp(monkeypatch: pytest.MonkeyPatch, answer: FmpHandler) -> list[tuple[str, str]]:
    """Answer FMP requests with ``answer(path, params)``: a payload, or an ``httpx2.Response``.

    Returns the (path, api key) of each request.
    """
    requests: list[tuple[str, str]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path.removeprefix("/stable/")
        params = dict(request.url.params)
        requests.append((path, params.get("apikey", "")))
        result = answer(path, params)
        return result if isinstance(result, httpx2.Response) else httpx2.Response(200, json=result)

    transport = httpx2.MockTransport(handler)
    real_client = httpx2.AsyncClient

    def client(**kwargs: Any) -> httpx2.AsyncClient:
        return real_client(transport=transport)

    monkeypatch.setattr("app.data.fetcher.httpx2.AsyncClient", client)
    return requests


def _eodhd_info_returning(info: TickerInfo | Exception) -> Callable[..., Any]:
    """A stand-in for EODHD's ticker info, recording each symbol asked for."""
    calls: list[str] = []

    async def fake(symbol: str, api_key: str, client: object = None) -> TickerInfo:
        calls.append(symbol)
        if isinstance(info, Exception):
            raise info
        return info

    fake.calls = calls  # type: ignore[attr-defined]
    return fake


EODHD_INFO = TickerInfo(symbol="TLT", name="iShares 20+ Year Treasury Bond ETF", source="eodhd")


# Whose key pays, and which provider answers.


async def test_without_a_key_nothing_is_fetched() -> None:
    """A user without a market data key gets no data, and is told where to add one."""
    for call in (
        fetcher.fetch_ticker_info("AAPL"),
        fetcher.fetch_price_history("AAPL"),
        fetcher.fetch_quote("AAPL"),
    ):
        with pytest.raises(ProviderNotConfiguredError, match="in Settings"):
            await call


async def test_fmp_is_asked_first_with_the_users_own_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fmp_key("fmp-user-key", also="eodhd")
    requests = _serve_fmp(monkeypatch, lambda path, params: PROFILE)
    eodhd = _eodhd_info_returning(EODHD_INFO)
    monkeypatch.setattr(fetcher, "_eodhd_info", eodhd)

    info = await fetcher.fetch_ticker_info("AAPL")

    assert (info.source, info.name, info.market_cap) == ("fmp", "Apple Inc.", 3.0e12)
    assert requests == [("profile", "fmp-user-key")]
    assert eodhd.calls == []  # type: ignore[attr-defined]


async def test_a_plan_error_passes_the_request_to_the_next_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A request the user's plan excludes is a plan error, unless another key answers."""
    _fmp_key()
    _serve_fmp(monkeypatch, lambda path, params: httpx2.Response(402, text="Restricted Endpoint"))
    monkeypatch.setattr(fetcher, "_eodhd_info", _eodhd_info_returning(EODHD_INFO))

    with pytest.raises(ProviderPlanError, match="plan does not cover"):
        await fetcher.fetch_ticker_info("TLT")

    _fmp_key(also="eodhd")
    assert (await fetcher.fetch_ticker_info("TLT")).source == "eodhd"


@pytest.mark.parametrize(
    ("status", "error", "message"),
    [
        (401, ProviderNotConfiguredError, "rejected your API key"),
        (403, ProviderNotConfiguredError, "rejected your API key"),
        (429, DataFetchError, "rate limit"),
        (500, DataFetchError, "Could not fetch"),
    ],
)
async def test_fmp_failures_are_classified(
    monkeypatch: pytest.MonkeyPatch, status: int, error: type[Exception], message: str
) -> None:
    _fmp_key()
    _serve_fmp(monkeypatch, lambda path, params: httpx2.Response(status, json={}))

    with pytest.raises(error, match=message):
        await fetcher.fetch_ticker_info("AAPL")


async def test_unknown_to_every_provider_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    _fmp_key(also="eodhd")
    _serve_fmp(monkeypatch, lambda path, params: [])
    monkeypatch.setattr(fetcher, "_eodhd_info", _eodhd_info_returning(SymbolNotFoundError("none")))

    with pytest.raises(SymbolNotFoundError, match="Unknown ticker symbol 'ZZZZ'"):
        await fetcher.fetch_ticker_info("ZZZZ")


async def test_a_ticker_one_provider_does_not_know_is_said_to_be_perhaps_mistyped() -> None:
    """A free plan refuses a made-up ticker as it does a real one it leaves out, so the
    message cannot say which: it asks for the ticker to be checked."""

    def failing(error: Exception) -> Any:
        async def attempt() -> None:
            raise error

        return attempt

    unknown, refused = SymbolNotFoundError("none"), ProviderPlanError("plan")
    with pytest.raises(ProviderPlanError, match="Check that the ticker is right"):
        await fetcher.first_success(
            "ZZZZQ", "prices", [("fmp", failing(refused)), ("tiingo", failing(unknown))]
        )
    with pytest.raises(ProviderPlanError) as plain:
        await fetcher.first_success(
            "SHEL.L", "prices", [("fmp", failing(refused)), ("tiingo", failing(refused))]
        )
    assert "Check" not in str(plain.value)


async def test_a_missing_key_is_named_with_the_right_article() -> None:
    with pytest.raises(ProviderNotConfiguredError, match="add an EODHD, Alpha Vantage"):
        fetcher.available_providers("history", "SHOP.TO")


async def test_concurrent_requests_keep_their_own_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two users' requests in flight together are each billed to their own key."""
    requests = _serve_fmp(monkeypatch, lambda path, params: PROFILE)

    async def as_user(key: str, symbol: str) -> str | None:
        _fmp_key(key)
        await asyncio.sleep(0)
        await fetcher.fetch_ticker_info(symbol)
        secret = current_provider_keys().fmp
        return None if secret is None else secret.get_secret_value()

    seen = list(await asyncio.gather(as_user("key-a", "AAA"), as_user("key-b", "BBB")))

    assert seen == ["key-a", "key-b"]
    assert sorted(requests) == [("profile", "key-a"), ("profile", "key-b")]
    assert current_provider_keys().fmp is None


async def test_fmp_data_is_not_cached_for_users_without_a_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A user without an FMP key never reads what another user's plan paid for."""
    configure_cache(FakeAsyncRedis())
    _fmp_key()
    _serve_fmp(monkeypatch, lambda path, params: PROFILE)
    assert (await fetcher.fetch_ticker_info("AAPL")).source == "fmp"

    use_provider_keys(ProviderKeys())
    with pytest.raises(ProviderNotConfiguredError):
        await fetcher.fetch_ticker_info("AAPL")


# FMP history.


def _eod_rows() -> list[dict[str, Any]]:
    """Dividend-adjusted daily bars as FMP returns them: newest first."""
    days = pd.bdate_range("2026-09-21", "2026-10-02")
    return [
        {"symbol": "AAPL", "date": day.date().isoformat(), "adjOpen": 100.0 + i,
         "adjHigh": 101.0 + i, "adjLow": 99.0 + i, "adjClose": 100.5 + i, "volume": 1_000 + i}
        for i, day in reversed(list(enumerate(days)))
    ]  # fmt: skip


async def test_fmp_daily_history_is_adjusted_and_dated_in_new_york(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fmp_key()
    windows: list[dict[str, str]] = []

    def answer(path: str, params: dict[str, str]) -> object:
        windows.append(params)
        return _eod_rows()

    _serve_fmp(monkeypatch, answer)

    frame = await fetcher._fmp_history("AAPL", "1mo", "1d", "key", today=date(2026, 10, 2))

    assert list(frame.columns) == fetcher.OHLCV_COLUMNS
    index = pd.DatetimeIndex(frame.index)
    assert str(index.tz) == "America/New_York"
    assert index.is_monotonic_increasing
    assert frame["Close"].iloc[0] == 100.5 and len(frame) == 10
    assert (windows[0]["from"], windows[0]["to"]) == ("2026-09-02", "2026-10-02")


async def test_fmp_weekly_bars_are_built_from_daily_bars(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve_fmp(monkeypatch, lambda path, params: _eod_rows())

    weekly = await fetcher._fmp_history("AAPL", "1mo", "1wk", "key", today=date(2026, 10, 2))

    assert [day.date().isoformat() for day in pd.DatetimeIndex(weekly.index)] == [
        "2026-09-21",
        "2026-09-28",
    ]
    first_week = weekly.iloc[0]
    assert (first_week["Open"], first_week["Close"]) == (100.0, 104.5)
    assert (first_week["High"], first_week["Low"]) == (105.0, 99.0)
    assert first_week["Volume"] == sum(1_000 + i for i in range(5))


async def test_fmp_short_periods_keep_the_last_bars(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve_fmp(monkeypatch, lambda path, params: _eod_rows())

    frame = await fetcher._fmp_history("AAPL", "5d", "1d", "key", today=date(2026, 10, 2))

    assert len(frame) == 5 and frame["Close"].iloc[-1] == 109.5


async def test_fmp_intraday_bars_come_from_charts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 2-minute bar combines two 1-minute chart bars."""
    paths: list[str] = []
    rows = [
        {"date": f"2026-10-02 09:3{minute}:00", "open": 1.0 + minute, "high": 2.0 + minute,
         "low": 0.5 + minute, "close": 1.5 + minute, "volume": 10}
        for minute in range(4)
    ]  # fmt: skip

    def answer(path: str, params: dict[str, str]) -> object:
        paths.append(path)
        return rows

    _serve_fmp(monkeypatch, answer)

    frame = await fetcher._fmp_history("AAPL", "1d", "2m", "key", today=date(2026, 10, 2))

    assert paths == ["historical-chart/1min"]
    assert len(frame) == 2
    assert (frame["Open"].iloc[0], frame["Close"].iloc[0], frame["Volume"].iloc[0]) == (
        1.0,
        2.5,
        20,
    )


@pytest.mark.parametrize(
    ("symbol", "zone"),
    [("AAPL", "America/New_York"), ("BRK-B", "America/New_York"), ("7203.T", "Asia/Tokyo"),
     ("SHEL.L", "Europe/London"), ("SHOP.TO", "America/Toronto")],
)  # fmt: skip
async def test_exchange_time_zones(symbol: str, zone: str) -> None:
    assert fetcher.exchange_timezone(symbol) == zone


async def test_history_empty_for_unknown_symbol_is_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty answer is checked against the profile: unknown symbols are a 404."""
    _fmp_key()
    _serve_fmp(monkeypatch, lambda path, params: [])

    with pytest.raises(SymbolNotFoundError):
        await fetcher.fetch_price_history("ZZZZ")


async def test_history_empty_for_real_symbol_returns_empty_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fmp_key()
    _serve_fmp(monkeypatch, lambda path, params: PROFILE if path == "profile" else [])

    history = await fetcher.fetch_price_history("NEW", period="5d")

    assert history.empty and list(history.columns) == fetcher.OHLCV_COLUMNS


# FMP quotes.


async def test_fmp_quote_plan_error_for_unknown_symbol_is_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FMP answers quotes for unknown symbols with a plan error; the profile tells."""
    _fmp_key()
    _serve_fmp(
        monkeypatch,
        lambda path, params: [] if path == "profile" else httpx2.Response(402, text="Premium"),
    )

    with pytest.raises(SymbolNotFoundError):
        await fetcher.fetch_quote("ZZZZ")


async def test_fmp_quote_plan_error_for_real_symbol_is_a_plan_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fmp_key()
    _serve_fmp(
        monkeypatch,
        lambda path, params: PROFILE if path == "profile" else httpx2.Response(402, text="x"),
    )

    with pytest.raises(ProviderPlanError):
        await fetcher.fetch_quote("TLT")


async def test_fmp_quote_maps_fields_and_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    _fmp_key()
    quote = [{"price": 202.0, "previousClose": 200.0, "dayHigh": 203.0, "dayLow": 199.0,
              "volume": 1_000}]  # fmt: skip
    requests = _serve_fmp(monkeypatch, lambda path, params: quote)

    first = await fetcher.fetch_quote("AAPL")
    second = await fetcher.fetch_quote("AAPL")

    assert (first.price, first.change, first.source) == (202.0, 2.0, "fmp")
    assert second == first
    assert len(requests) == 1


# Cleaning and caching.


def _new_york_bars() -> pd.DataFrame:
    """Daily bars in New York time, unsorted and repeated, one missing its close."""
    index = pd.DatetimeIndex(
        ["2026-09-25", "2026-09-24", "2026-09-25", "2026-09-28"], tz="America/New_York"
    )
    return pd.DataFrame(
        {
            "Open": [100.0, 99.0, 100.5, 101.0],
            "High": [102.0, 100.0, 103.0, 102.0],
            "Low": [99.0, 98.0, 100.0, 100.0],
            "Close": [101.0, 99.5, 102.5, math.nan],
            "Volume": [1_000, 900, 1_200, 0],
            "Dividends": [0.0, 0.0, 0.0, 0.0],
        },
        index=index,
    )


def _history_counting(frame: pd.DataFrame) -> tuple[Any, list[str]]:
    """A stand-in for a provider's history reader that serves ``frame``, and the symbols
    it was asked for."""
    calls: list[str] = []

    async def fake(symbol: str, period: str, interval: str, api_key: str, **_: Any) -> pd.DataFrame:
        calls.append(symbol)
        return frame

    return fake, calls


async def test_history_is_sorted_deduplicated_and_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bars come back sorted, one per timestamp, closes only; the cache keeps their zone."""
    redis = FakeAsyncRedis()
    configure_cache(redis)
    use_provider_keys(ProviderKeys(eodhd=SecretStr("eodhd-key")))
    fake, calls = _history_counting(_new_york_bars())
    monkeypatch.setattr(fetcher, "_eodhd_history", fake)

    first = await fetcher.fetch_price_history("spy")
    second = await fetcher.fetch_price_history("SPY")

    assert calls == ["SPY"]
    assert first["Close"].tolist() == [99.5, 102.5]
    assert list(first.columns) == fetcher.OHLCV_COLUMNS
    pd.testing.assert_frame_equal(second, first)
    assert str(pd.DatetimeIndex(second.index).tz) == "America/New_York"
    [cached] = await redis.keys(KEY_PREFIX + "history:eodhd:SPY:1y:1d@*")
    ttl = await redis.pttl(cached)
    assert 0 < ttl <= fetcher.HISTORY_TTL_SECONDS * 1000


@pytest.mark.parametrize(
    ("interval", "ttl"),
    [
        ("1m", fetcher.INTRADAY_HISTORY_TTL_SECONDS),
        ("90m", fetcher.INTRADAY_HISTORY_TTL_SECONDS),
        ("1h", fetcher.INTRADAY_HISTORY_TTL_SECONDS),
        ("1d", fetcher.HISTORY_TTL_SECONDS),
        ("1mo", fetcher.HISTORY_TTL_SECONDS),
    ],
)
async def test_history_ttl_by_interval(interval: str, ttl: float) -> None:
    assert fetcher._history_ttl(interval) == ttl


async def test_failed_lookups_are_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = FakeAsyncRedis()
    configure_cache(redis)
    use_provider_keys(ProviderKeys(eodhd=SecretStr("eodhd-key")))
    monkeypatch.setattr(fetcher, "_eodhd_info", _eodhd_info_returning(SymbolNotFoundError("none")))

    with pytest.raises(SymbolNotFoundError):
        await fetcher.fetch_ticker_info("ZZZZ")

    assert await redis.keys() == []


async def test_empty_symbol_is_rejected() -> None:
    with pytest.raises(ValueError):
        await fetcher.fetch_ticker_info("   ")


# What a free FMP plan refuses, remembered so its daily requests are not spent on it.

PREMIUM_SYMBOL = (
    "Premium Query Parameter: 'Special Endpoint : This value set for 'symbol' is not "
    "available under your current subscription please visit our subscription page"
)
"""FMP's refusal of a symbol outside a free plan's sample list."""
RESTRICTED_ENDPOINT = (
    "Restricted Endpoint: This endpoint is not available under your current subscription"
)
"""FMP's refusal of an endpoint a free plan excludes for every symbol, such as intraday."""


def _free_plan(path: str, params: dict[str, str]) -> object:
    """Answer as a free FMP plan does: AAPL's daily bars, nothing for GOOG, no intraday."""
    if path.startswith("historical-chart/"):
        return httpx2.Response(402, text=RESTRICTED_ENDPOINT)
    if params.get("symbol") != "AAPL":
        return httpx2.Response(402, text=PREMIUM_SYMBOL)
    return _eod_rows()


def _next_serving(monkeypatch: pytest.MonkeyPatch, provider: str = "eodhd") -> list[str]:
    """Let ``provider``, the next key after FMP, answer every history request; return the
    symbols it was asked for."""
    fake, calls = _history_counting(_new_york_bars())
    monkeypatch.setattr(fetcher, f"_{provider}_history", fake)
    return calls


async def test_a_symbol_the_plan_refuses_is_not_asked_for_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After FMP refuses GOOG, GOOG goes straight to the next provider, while symbols the
    plan serves are still asked of FMP."""
    _fmp_key(also="eodhd")
    requests = _serve_fmp(monkeypatch, _free_plan)
    following = _next_serving(monkeypatch)

    await fetcher.fetch_price_history("GOOG", period="1y")
    await fetcher.fetch_price_history("GOOG", period="5y")
    await fetcher.fetch_price_history("AAPL", period="1y")

    assert [path for path, _ in requests] == [
        "historical-price-eod/dividend-adjusted",
        "historical-price-eod/dividend-adjusted",
    ]
    assert following == ["GOOG", "GOOG"]


async def test_an_endpoint_the_plan_refuses_is_not_asked_for_any_symbol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Intraday bars refused for one symbol are not asked of FMP for any other."""
    _fmp_key(also="alpha_vantage")  # After FMP for intraday bars; EODHD comes before it.
    requests = _serve_fmp(monkeypatch, _free_plan)
    _next_serving(monkeypatch, "alpha_vantage")

    await fetcher.fetch_price_history("AAPL", period="5d", interval="5m")
    await fetcher.fetch_price_history("MSFT", period="5d", interval="5m")

    assert [path for path, _ in requests] == ["historical-chart/5min"]


async def test_refusals_belong_to_the_key_and_expire(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another user's key, or the same key a day later, is asked again."""
    requests = _serve_fmp(monkeypatch, _free_plan)
    _next_serving(monkeypatch)
    clock = [1_000.0]
    monkeypatch.setattr(fetcher, "_now", lambda: clock[0])

    _fmp_key("free-key", also="eodhd")
    await fetcher.fetch_price_history("GOOG")
    _fmp_key("paid-key", also="eodhd")
    await fetcher.fetch_price_history("GOOG")
    _fmp_key("free-key", also="eodhd")
    clock[0] += fetcher.FMP_REFUSAL_TTL_SECONDS + 1
    await fetcher.fetch_price_history("GOOG")

    assert [key for _, key in requests] == ["free-key", "paid-key", "free-key"]


async def test_refusals_are_shared_through_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another instance, with nothing in its own memory, reads the refusal from Redis, and
    no key is stored there in the clear."""
    redis = FakeAsyncRedis()
    configure_cache(redis)
    _fmp_key("fmp-user-key", also="eodhd")
    requests = _serve_fmp(monkeypatch, _free_plan)
    _next_serving(monkeypatch)

    await fetcher.fetch_price_history("GOOG", period="1y")
    fetcher.clear_alpha_vantage_memory()
    await fetcher.fetch_price_history("GOOG", period="2y")

    assert len(requests) == 1
    stored = [
        key.decode() if isinstance(key, bytes) else key
        for key in await redis.keys(f"{KEY_PREFIX}fmp:refused:*")
    ]
    assert len(stored) == 1 and "fmp-user-key" not in stored[0]


async def test_a_reached_limit_leaves_fmp_out_for_a_while(monkeypatch: pytest.MonkeyPatch) -> None:
    """Once FMP says the key's limit is reached, no symbol is asked of it until the pause
    ends."""
    _fmp_key(also="eodhd")
    requests = _serve_fmp(
        monkeypatch, lambda path, params: httpx2.Response(429, text="Limit Reach .")
    )
    following = _next_serving(monkeypatch)
    clock = [1_000.0]
    monkeypatch.setattr(fetcher, "_now", lambda: clock[0])

    await fetcher.fetch_price_history("AAPL")
    await fetcher.fetch_price_history("SPY")
    clock[0] += fetcher.FMP_LIMIT_PAUSE_SECONDS + 1
    await fetcher.fetch_price_history("QQQ")

    assert len(requests) == 2
    assert following == ["AAPL", "SPY", "QQQ"]


async def test_a_refused_quote_skips_fmp_and_its_profile_check_next_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A quote refused for a real symbol is not asked for again, nor its profile."""
    _fmp_key(also="eodhd")
    requests = _serve_fmp(
        monkeypatch,
        lambda path, params: PROFILE if path == "profile" else httpx2.Response(402, text="x"),
    )

    async def eodhd_quote(symbol: str, api_key: str, client: object = None) -> Any:
        return fetcher._build_quote(symbol, 10.0, 9.0, "eodhd")

    monkeypatch.setattr(fetcher, "_eodhd_quote", eodhd_quote)

    await fetcher.fetch_quote("GOOG")
    fetcher.clear_quote_cache()
    await fetcher.fetch_quote("GOOG")

    assert [path for path, _ in requests] == ["quote", "profile"]


async def test_an_unknown_symbols_refused_quote_is_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FMP refuses quotes for symbols that do not exist; those stay unknown, not refused."""
    _fmp_key()
    requests = _serve_fmp(
        monkeypatch,
        lambda path, params: [] if path == "profile" else httpx2.Response(402, text="x"),
    )

    for _ in range(2):
        with pytest.raises(SymbolNotFoundError):
            await fetcher.fetch_quote("ZZZZ")
        fetcher.clear_quote_cache()

    assert [path for path, _ in requests] == ["quote", "profile", "quote", "profile"]


# An index's longer history from the ETF that tracks it.


def _daily_bars(start: str, end: str, close: float) -> pd.DataFrame:
    """Flat business-day bars from ``start`` to ``end`` in New York time."""
    index = pd.bdate_range(start, end, tz="America/New_York")
    return pd.DataFrame(
        {"Open": close, "High": close, "Low": close, "Close": close, "Volume": 1_000.0},
        index=index,
    )


def _index_providers(
    monkeypatch: pytest.MonkeyPatch, eodhd: pd.DataFrame | None, notice: bool
) -> list[tuple[str, str]]:
    """EODHD serves ``eodhd`` for the index (with a free plan's notice when ``notice``);
    Tiingo serves SPY's long history. Returns (provider, symbol) of each request."""
    asked: list[tuple[str, str]] = []

    async def eodhd_history(symbol: str, period: str, interval: str, api_key: str, **_: Any) -> Any:
        asked.append(("eodhd", symbol))
        frame = (eodhd if eodhd is not None else _daily_bars("2026-01-01", "2026-01-02", 1)).copy()
        if notice:
            frame.attrs[fetcher.HISTORY_NOTICE] = "EODHD's free plan gives one year."
        return frame

    async def tiingo_history(
        symbol: str, period: str, interval: str, api_key: str, **_: Any
    ) -> Any:
        asked.append(("tiingo", symbol))
        return _daily_bars("2016-01-04", "2026-10-30", 500.0)

    monkeypatch.setattr(fetcher, "_eodhd_history", eodhd_history)
    monkeypatch.setattr(fetcher, "_tiingo_history", tiingo_history)
    return asked


async def test_with_no_key_for_an_index_its_tracking_etf_stands_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_provider_keys(ProviderKeys(tiingo=SecretStr("tiingo-key")))
    asked = _index_providers(monkeypatch, None, notice=False)

    history = await fetcher.fetch_price_history("^GSPC", period="10y")

    assert asked == [("tiingo", "SPY")]
    assert history["Close"].iloc[-1] == 500.0
    assert "SPY" in history.attrs[fetcher.HISTORY_NOTICE]
    assert "S&P 500" in history.attrs[fetcher.HISTORY_NOTICE]


async def test_a_free_plans_year_of_an_index_gives_way_to_the_etfs_decade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_provider_keys(ProviderKeys(tiingo=SecretStr("t-key"), eodhd=SecretStr("e-key")))
    _index_providers(monkeypatch, _daily_bars("2025-11-03", "2026-10-30", 5_000.0), notice=True)

    history = await fetcher.fetch_price_history("^GSPC", period="10y")

    assert history["Close"].iloc[-1] == 500.0 and "SPY" in history.attrs[fetcher.HISTORY_NOTICE]


async def test_an_indexs_own_full_history_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """A key that gives the index's levels as far back as asked (a paid plan) answers."""
    use_provider_keys(ProviderKeys(tiingo=SecretStr("t-key"), eodhd=SecretStr("e-key")))
    asked = _index_providers(
        monkeypatch, _daily_bars("2016-01-04", "2026-10-30", 5_000.0), notice=False
    )

    history = await fetcher.fetch_price_history("^GSPC", period="10y")

    assert asked == [("eodhd", "^GSPC")]
    assert history["Close"].iloc[-1] == 5_000.0
    assert fetcher.HISTORY_NOTICE not in history.attrs


async def test_an_index_without_a_tracking_etf_keeps_its_error() -> None:
    use_provider_keys(ProviderKeys(tiingo=SecretStr("t-key")))

    with pytest.raises(ProviderNotConfiguredError):
        await fetcher.fetch_price_history("^VIX", period="1y")


def test_a_us_price_is_kept_until_the_next_open_once_it_is_final() -> None:
    from zoneinfo import ZoneInfo

    from app.data.fetcher import INFO_TTL_SECONDS, info_ttl

    ny = ZoneInfo("America/New_York")

    def hours(moment: datetime, symbol: str = "AAPL") -> float:
        return info_ttl(symbol, moment.astimezone(timezone.utc)) / 3600

    # Friday, Dec 11, 2026: open, then just after the close, still the short time.
    assert info_ttl("AAPL", datetime(2026, 12, 11, 11, 0, tzinfo=ny)) == INFO_TTL_SECONDS
    assert info_ttl("AAPL", datetime(2026, 12, 11, 17, 0, tzinfo=ny)) == INFO_TTL_SECONDS
    # Friday at 9 p.m.: final, kept to Monday's 9:30 open.
    assert hours(datetime(2026, 12, 11, 21, 0, tzinfo=ny)) == 60.5
    # Saturday noon, an index too.
    assert hours(datetime(2026, 12, 12, 12, 0, tzinfo=ny), "^GSPC") == 45.5
    # Monday before the open.
    assert hours(datetime(2026, 12, 14, 8, 30, tzinfo=ny)) == 1
    # Christmas Eve closes early, but evening funds' prices still wait for 8 p.m.; then
    # Christmas is skipped, and the 26th is a Saturday: kept to Monday the 28th.
    assert info_ttl("VTSAX", datetime(2026, 12, 24, 15, 0, tzinfo=ny)) == INFO_TTL_SECONDS
    assert hours(datetime(2026, 12, 24, 20, 0, tzinfo=ny)) == 85.5
    # A listing abroad trades on its own exchange's hours.
    assert info_ttl("VOD.L", datetime(2026, 12, 12, 12, 0, tzinfo=ny)) == INFO_TTL_SECONDS


async def test_without_a_key_the_message_says_which_keys_serve_the_data() -> None:
    with pytest.raises(ProviderNotConfiguredError, match="^Price history comes from your own"):
        fetcher.available_providers("history", "AAPL")
    with pytest.raises(ProviderNotConfiguredError, match="^Company profiles come from your own"):
        fetcher.available_providers("info", "AAPL")


def test_an_fmp_server_error_never_quotes_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """FMP's server errors are still HTTP status errors, for the callers that fall back
    on them, but their words leave out the URL's key."""
    _serve_fmp(monkeypatch, lambda path, params: httpx2.Response(500, text="Oops"))
    key = "fmp-secret-key-123456"

    with pytest.raises(httpx2.HTTPStatusError) as raised:
        asyncio.run(fetcher.fmp_get("quote", {"symbol": "AAPL"}, key, None))

    assert raised.value.response.status_code == 500
    assert key not in str(raised.value)
    assert raised.value.__context__ is None or key not in str(raised.value.__context__)


async def test_an_etf_finnhub_only_quotes_is_priced_not_called_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finnhub's free plan has no profile of an ETF, though it quotes them all."""

    async def answer(path: str, params: dict[str, str], key: str, client: Any) -> Any:
        if path == "quote" and params["symbol"] == "VOO":
            return {"c": 600.0, "pc": 598.0, "h": 601.0, "l": 597.0, "t": 1_800_000_000}
        return {"c": 0, "t": 0} if path == "quote" else {}

    monkeypatch.setattr(fetcher, "finnhub_get", answer)
    use_provider_keys(ProviderKeys(finnhub=SecretStr("finnhub-key-1234")))

    assert (await fetcher.fetch_ticker_info("VOO")).price == 600.0
    with pytest.raises(SymbolNotFoundError):
        await fetcher.fetch_ticker_info("ZZZZQ")


def test_a_refusal_says_what_was_asked_for_in_words() -> None:
    refused = fetcher.not_covered("Finnhub", "stock/candle", "AAPL")
    assert refused == "Your Finnhub plan does not cover price history for AAPL."
    unnamed = fetcher.not_covered("Finnhub", "stock/other", "AAPL")
    assert unnamed == "Your Finnhub plan does not cover this request (stock/other for AAPL)."
