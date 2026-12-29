"""The nightly refresh of a user's own screener: opting in and out, the encrypted keys it
stores, when it runs, and the universe it builds from the user's keys alone."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping
from types import SimpleNamespace
from typing import Any
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.credentials import (
    PROVIDER_HEADERS,
    ProviderKeys,
    current_provider_keys,
    use_provider_keys,
)
from app.core.security import decrypt_secret, generate_encryption_key
from app.data import fetcher, usage
from app.data import screener_metrics
from app.data.fetcher import (
    DataFetchError,
    ProviderLimitError,
    ProviderNotConfiguredError,
    tiingo_symbol,
)
from app.data.screener_metrics import (
    EtfListing,
    parse_etf_listings,
    parse_etf_metrics,
    parse_non_common,
    parse_quote_price,
    parse_screen_metrics,
    year_drawdown,
)
from app.data.index_members import IndexMembers, name_keys
from app.data.foreign import foreign_currencies
from app.data.universe import Listing, RequestPacer
from app.db import nightly as storage
from app.db.nightly import PriceLimits, UniverseChoice
from app.db.screener import foreign_companies, replace_listings, save_companies
from app.db.session import get_sessionmaker
from app.db.tables import NightlyRefreshRecord, ScreenerFundamentalsRecord, UserScreenerRunRecord
from app.db.users import User, create_api_key, update_own_restricted_sources
from app.jobs import nightly as job
from app.main import app
from app.models.schedule import RefreshSchedule
from app.models.nightly import (
    NightlyRefreshSettings,
    NightlySharing,
    NightlySharingCheck,
    NightlyUniverse,
)
from app.models.screener import ProviderScreenMetrics
from app.stats.screening import user_screen_metrics
from app.stats.sectors import industry_name, sector_for_company, sector_for_sic
from tests.conftest import make_user
from tests.financials import flow, sample_financials

client = TestClient(app)

pytestmark = pytest.mark.usefixtures("real_auth")

FINNHUB, TIINGO, ANTHROPIC = "finnhub-key-1234", "tiingo-key-5678", "sk-ant-secret-9999"


def _key_for(user: User) -> str:
    async def issue() -> str:
        async with get_sessionmaker()() as session:
            return (await create_api_key(session, user.id, "test")).key

    return asyncio.run(issue())


def _headers(key: str, **provider_keys: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"} | {
        PROVIDER_HEADERS[name]: value for name, value in provider_keys.items()
    }


@pytest.fixture
def encryption(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the server an encryption key, so it can store keys."""
    monkeypatch.setattr(
        get_settings(), "credentials_encryption_key", SecretStr(generate_encryption_key())
    )


@pytest.fixture
def key(user: User) -> str:
    return _key_for(user)


def _stored(user: User) -> NightlyRefreshRecord | None:
    async def read() -> NightlyRefreshRecord | None:
        async with get_sessionmaker()() as session:
            return await session.get(NightlyRefreshRecord, user.id)

    return asyncio.run(read())


# Opting in and out.


@pytest.mark.usefixtures("encryption")
def test_opting_in_stores_market_data_keys_encrypted(user: User, key: str) -> None:
    """The market data keys are stored encrypted; the Anthropic key is never stored."""
    response = client.put(
        "/api/v1/me/nightly-refresh",
        headers=_headers(key, finnhub=FINNHUB, tiingo=TIINGO, anthropic=ANTHROPIC),
        json={"refresh_time": "20:30", "time_zone": "America/Chicago"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["enabled"] and body["available"]
    assert body["providers"] == ["finnhub", "tiingo"]
    assert body["refresh_time"] == "20:30" and body["time_zone"] == "America/Chicago"
    assert body["next_run_at"] is not None and body["latest_run"] is None
    record = _stored(user)
    assert record is not None
    for secret in (FINNHUB, TIINGO, ANTHROPIC):
        assert secret not in record.credentials
    plain = json.loads(decrypt_secret(record.credentials).get_secret_value())
    assert plain == {"finnhub": FINNHUB, "tiingo": TIINGO}


@pytest.mark.usefixtures("encryption")
def test_opting_in_again_replaces_the_stored_keys(user: User, key: str) -> None:
    """A key removed in the browser is removed from storage the next time it is sent."""
    url = "/api/v1/me/nightly-refresh"
    client.put(url, headers=_headers(key, finnhub=FINNHUB, tiingo=TIINGO), json={})
    response = client.put(url, headers=_headers(key, finnhub=FINNHUB), json={})

    assert response.json()["providers"] == ["finnhub"]
    record = _stored(user)
    assert record is not None
    assert TIINGO not in decrypt_secret(record.credentials).get_secret_value()


@pytest.mark.usefixtures("encryption")
def test_opting_in_needs_a_finnhub_key(user: User, key: str) -> None:
    response = client.put(
        "/api/v1/me/nightly-refresh", headers=_headers(key, tiingo=TIINGO), json={}
    )

    assert response.status_code == 422
    assert "Finnhub" in response.json()["detail"]
    assert _stored(user) is None


def test_opting_in_needs_the_server_to_have_an_encryption_key(
    user: User, key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Whatever the developer's .env holds.
    monkeypatch.setattr(get_settings(), "credentials_encryption_key", None)
    status = client.get("/api/v1/me/nightly-refresh", headers=_headers(key))
    response = client.put(
        "/api/v1/me/nightly-refresh", headers=_headers(key, finnhub=FINNHUB), json={}
    )

    assert status.status_code == 200 and not status.json()["available"]
    assert response.status_code == 503
    assert _stored(user) is None


@pytest.mark.usefixtures("encryption")
def test_an_unknown_time_zone_or_time_is_refused(key: str) -> None:
    url, headers = "/api/v1/me/nightly-refresh", _headers(key, finnhub=FINNHUB)

    assert client.put(url, headers=headers, json={"time_zone": "Mars/Base"}).status_code == 422
    assert client.put(url, headers=headers, json={"refresh_time": "25:00"}).status_code == 422


@pytest.mark.usefixtures("encryption")
def test_opting_out_deletes_the_stored_keys(user: User, key: str) -> None:
    url = "/api/v1/me/nightly-refresh"
    client.put(url, headers=_headers(key, finnhub=FINNHUB), json={})

    response = client.delete(url, headers=_headers(key))

    assert response.status_code == 200
    assert not response.json()["enabled"] and response.json()["providers"] == []
    assert _stored(user) is None


@pytest.mark.usefixtures("encryption")
def test_a_failed_refresh_records_its_error_without_the_key(user: User) -> None:
    """An error can quote a provider's address, which some providers put the key in."""
    now = datetime.now(timezone.utc)
    settings = NightlyRefreshSettings(refresh_time="20:00", time_zone="UTC")
    error = f"Server error for url 'https://finnhub.io/api/v1/quote?symbol=X&token={FINNHUB}'"

    async def scenario() -> str | None:
        async with get_sessionmaker()() as session:
            await storage.enable(
                session, user.id, settings, ProviderKeys(finnhub=SecretStr(FINNHUB))
            )
            run_id = await storage.start_run(session, user.id, now)
            await storage.finish_run(session, run_id, error=error)
            run = await session.get(UserScreenerRunRecord, run_id)
            return None if run is None else run.error

    recorded = asyncio.run(scenario())

    assert recorded is not None and "finnhub.io" in recorded
    assert FINNHUB not in recorded


# When refreshes run.


def test_a_refresh_is_due_at_its_local_time_once_a_day() -> None:
    chicago = "America/Chicago"
    # 19:00 in Chicago on November 3, 2026 is 01:00 UTC on November 4.
    moment = datetime(2026, 11, 4, 1, 0, tzinfo=timezone.utc)
    before, after = moment - timedelta(minutes=5), moment + timedelta(minutes=5)

    assert storage.next_run_at("19:00", chicago, before, None) == moment
    assert storage.next_run_at("19:00", chicago, after, None) == moment
    assert storage.next_run_at("19:00", chicago, after, after) == moment + timedelta(days=1)


@pytest.mark.usefixtures("encryption")
def test_due_refreshes_skip_users_already_refreshed_or_running(user: User) -> None:
    # Noon, so that jumping past STALE_AFTER and a day lands on the next calendar day
    # whatever time the test runs.
    now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    # Every night, so the test does not depend on today being a trading day.
    settings = NightlyRefreshSettings(
        refresh_time=(now - timedelta(minutes=1)).strftime("%H:%M"),
        time_zone="UTC",
        schedule=RefreshSchedule(frequency="nightly"),
    )
    keys = ProviderKeys(finnhub=SecretStr(FINNHUB))

    async def scenario() -> list[list[str]]:
        seen: list[list[str]] = []
        async with get_sessionmaker()() as session:
            await storage.enable(session, user.id, settings, keys)
            due = await storage.due_refreshes(session, now)
            seen.append([refresh.user_id for refresh in due])
            assert due[0].keys.finnhub is not None
            assert due[0].keys.finnhub.get_secret_value() == FINNHUB
            run_id = await storage.start_run(session, user.id, now)
            seen.append([r.user_id for r in await storage.due_refreshes(session, now)])
            await storage.finish_run(session, run_id, stocks=1, priced=0)
            seen.append([r.user_id for r in await storage.due_refreshes(session, now)])
            # A run left running for longer than STALE_AFTER is taken to have stopped.
            later = now + storage.STALE_AFTER + timedelta(days=1)
            await storage.start_run(session, user.id, later - storage.STALE_AFTER * 2)
            seen.append([r.user_id for r in await storage.due_refreshes(session, later)])
        return seen

    first, while_running, after_success, after_stale = asyncio.run(scenario())

    assert first == [user.id]
    assert while_running == [] and after_success == []
    assert after_stale == [user.id]


# Building the user's own universe.


def _history(days: int = 300, start_price: float = 50.0) -> pd.DataFrame:
    index = pd.bdate_range(end=pd.Timestamp("2026-10-30"), periods=days)
    returns = np.random.default_rng(3).normal(0.0005, 0.01, days)
    closes = start_price * np.exp(np.cumsum(returns))
    return pd.DataFrame({"Close": closes, "Volume": np.full(days, 2e6)}, index=index)


def _metrics(market_cap: float) -> ProviderScreenMetrics:
    return ProviderScreenMetrics(
        market_cap=market_cap,
        pe_ratio=25.0,
        gross_margin=0.4,
        return_6m=0.1,
        return_52w=0.2,
        volatility_3m=0.3,
        beta=1.1,
        average_volume=5e6,
    )


LISTINGS = [
    Listing(symbol="BIG", cik=1, name="Big Corp", exchange="Nasdaq"),
    Listing(symbol="MID", cik=2, name="Mid Corp", exchange="NYSE"),
    Listing(symbol="TINY", cik=3, name="Tiny Corp", exchange="NYSE"),
    Listing(symbol="NOPE", cik=4, name="No Metrics Inc", exchange="NYSE"),
    Listing(symbol="DUAL", cik=5, name="Dual Class Corp", exchange="NYSE"),
]


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Stored SEC listings, and fake Finnhub metrics and price histories that record the
    keys they ran on."""
    seen: dict[str, list[str]] = {
        "finnhub_keys": [],
        "restricted": [],
        "histories": [],
        "quotes": [],
        "etf_metrics": [],
        "etf_lists": [],
        "snapshots": [],
    }

    async def seed() -> None:
        async with get_sessionmaker()() as session:
            # DUAL has two share classes, so the SEC's shares cannot price it.
            await replace_listings(session, LISTINGS, {"BIG": 1e8, "MID": 1e7, "TINY": 1e6})
            await save_companies(
                session,
                {
                    1: (7372, "SERVICES-PREPACKAGED SOFTWARE"),
                    2: (2834, "PHARMACEUTICAL PREPARATIONS"),
                },
                datetime.now(timezone.utc),
            )

    asyncio.run(seed())

    async def metrics(symbols: Iterable[str]) -> dict[str, ProviderScreenMetrics]:
        keys = current_provider_keys()
        seen["finnhub_keys"].append(keys.finnhub.get_secret_value() if keys.finnhub else "")
        seen["restricted"].append(str(keys.restricted_sources))
        caps = {"BIG": 5e9, "DUAL": 2e9, "MID": 1e9, "TINY": 1e6}
        return {symbol: _metrics(caps[symbol]) for symbol in symbols if symbol in caps}

    async def histories(
        symbols: Iterable[str], start: date, limits: Mapping[str, int | None] | None = None
    ) -> dict[str, pd.DataFrame]:
        ordered = list(symbols)
        # Each key fetches no more than its limit; this fake stands for them together.
        if limits:
            most = sum(limit for limit in limits.values() if limit is not None)
            if None not in limits.values():
                ordered = ordered[:most]
        seen["histories"].extend(ordered)
        # The key's plan covers only the largest stock tonight.
        return {ordered[0]: _history()}

    async def no_factors(model: str) -> pd.DataFrame:
        raise DataFetchError("Ken French's site is unreachable.")

    async def rates(currencies: set[str]) -> dict[str, float]:
        return {}

    async def quotes(symbols: Iterable[str]) -> dict[str, float]:
        asked = list(symbols)
        seen["quotes"].extend(asked)
        return {s: p for s, p in {"DUAL": 40.0, "SPY": 680.0}.items() if s in asked}

    async def etf_listings() -> list[EtfListing]:
        seen["etf_lists"].append("asked")
        # BIG is a stock's ticker, so it is not taken for an ETF too.
        return [
            EtfListing("SPY", "SPDR S&P 500 ETF", "NYSE Arca"),
            EtfListing("THIN", "Thinly Traded ETF", "Nasdaq"),
            EtfListing("BIG", "Not an ETF", "Nasdaq"),
        ]

    async def etf_metrics(symbols: Iterable[str]) -> dict[str, ProviderScreenMetrics]:
        asked = list(symbols)
        seen["etf_metrics"].extend(asked)
        known = {
            "SPY": ProviderScreenMetrics(
                average_volume=6e7, week_52_high=700.0, return_52w=0.13, beta=1.0
            ),
            # Too little trades in it to clear the floor even at its 52-week high.
            "THIN": ProviderScreenMetrics(average_volume=100.0, week_52_high=20.0),
        }
        return {symbol: metrics for symbol, metrics in known.items() if symbol in asked}

    async def non_common() -> set[str]:
        return {"GOOGM"}

    monkeypatch.setattr(job, "fetch_etf_listings", etf_listings)
    monkeypatch.setattr(job, "fetch_non_common", non_common)
    monkeypatch.setattr(job, "fetch_etf_metrics", etf_metrics)

    async def no_snapshot() -> dict[str, float]:
        seen["snapshots"].append("asked")
        return {}

    monkeypatch.setattr(job, "fetch_quote_prices", quotes)
    monkeypatch.setattr(job, "fetch_last_prices", no_snapshot)
    monkeypatch.setattr(job, "fetch_screen_metrics", metrics)
    # A server others use: only the owner's account may see unlicensed data.
    monkeypatch.setattr(get_settings(), "admin_email", "owner@example.invalid")
    monkeypatch.setattr(job, "fetch_histories", histories)
    monkeypatch.setattr(job, "fetch_factors", no_factors)
    monkeypatch.setattr(job, "fetch_exchange_rates", rates)
    monkeypatch.setattr(get_settings(), "screener_min_market_cap", 1e8)
    return seen


def _opt_in(
    user: User, universes: list[NightlyUniverse] | None = None, custom: Iterable[str] = ()
) -> None:
    async def enable() -> None:
        async with get_sessionmaker()() as session:
            await storage.enable(
                session,
                user.id,
                NightlyRefreshSettings(
                    refresh_time="00:00",
                    time_zone="UTC",
                    universes=universes if universes is not None else ["us_stocks", "us_etfs"],
                    custom_symbols=list(custom),
                    # Every night, so a test does not depend on today being a trading day.
                    schedule=RefreshSchedule(frequency="nightly"),
                ),
                ProviderKeys(finnhub=SecretStr(FINNHUB)),
            )

    asyncio.run(enable())


@pytest.mark.usefixtures("encryption")
def test_a_refresh_builds_the_users_own_universe_from_their_keys(
    user: User, key: str, fakes: dict[str, list[str]]
) -> None:
    _opt_in(user)

    assert asyncio.run(job.refresh_due_users()) == 1

    # Only the user's own key, and no source not cleared for a paid product.
    assert fakes["finnhub_keys"] == [FINNHUB] and fakes["restricted"] == ["False"]
    # Stocks below the market cap floor are not priced; the largest come first, and the
    # ETFs that could clear the dollar volume floor share the histories.
    assert fakes["etf_metrics"] == ["SPY", "THIN"]
    assert fakes["histories"] == ["BIG", "DUAL", "MID", "SPY"]
    # Only a stock with neither history nor SEC shares takes a quote, and an ETF without
    # history.
    assert fakes["quotes"] == ["DUAL", "SPY"]
    status = client.get("/api/v1/screener/status", headers=_headers(key)).json()
    assert status["own"] and status["stocks"] == 4
    assert status["sectors"] == ["Health Care", "Technology"]
    screened = client.post("/api/v1/screener", headers=_headers(key), json={}).json()
    assert screened["own"]
    stocks = {item["symbol"]: item for item in screened["items"]}
    # An ETF has no market cap, so it follows the stocks.
    assert list(stocks) == ["BIG", "DUAL", "MID", "SPY"]
    spy = stocks["SPY"]
    assert (spy["asset_type"], spy["market_cap"], spy["cik"], spy["sector"]) == (
        "etf",
        None,
        None,
        None,
    )
    assert spy["price"] == 680.0 and spy["avg_dollar_volume"] == pytest.approx(6e7 * 680.0)
    assert (spy["momentum_12_1"], spy["beta_market"], spy["pe_ratio"]) == (0.13, 1.0, None)
    assert stocks["BIG"]["asset_type"] == "stock"
    only_etfs = client.post(
        "/api/v1/screener", headers=_headers(key), json={"asset_types": ["etf"]}
    ).json()
    assert [item["symbol"] for item in only_etfs["items"]] == ["SPY"]
    # A screen on a company figure keeps only companies.
    by_pe = client.post(
        "/api/v1/screener",
        headers=_headers(key),
        json={"filters": [{"field": "pe_ratio", "max": 100}]},
    ).json()
    assert "SPY" not in [item["symbol"] for item in by_pe["items"]]
    assert (stocks["BIG"]["sector"], stocks["BIG"]["industry"]) == (
        "Technology",
        "Services-Prepackaged Software",
    )
    # BIG has price history, so its columns are computed from daily prices.
    assert stocks["BIG"]["max_drawdown"] is not None
    # MID has none: Finnhub's figures stand in, and its price is market cap over shares.
    assert stocks["MID"]["max_drawdown"] is None
    assert (stocks["MID"]["momentum_12_1"], stocks["MID"]["volatility"]) == (0.2, 0.3)
    assert stocks["MID"]["beta_market"] == 1.1
    assert stocks["MID"]["price"] == pytest.approx(1e9 / 1e7)
    assert stocks["MID"]["avg_dollar_volume"] == pytest.approx(5e6 * 100.0)
    assert stocks["MID"]["pe_ratio"] == 25.0 and stocks["MID"]["return_6m"] == 0.1
    assert stocks["DUAL"]["price"] == 40.0
    refresh = client.get("/api/v1/me/nightly-refresh", headers=_headers(key)).json()
    assert refresh["latest_run"]["status"] == "succeeded"
    assert refresh["last_success"]["stocks"] == 4 and refresh["last_success"]["priced"] == 1
    # The refresh does not run again the same day.
    assert asyncio.run(job.refresh_due_users()) == 0


def _stopping_refresh(
    monkeypatch: pytest.MonkeyPatch, stop: Callable[[AsyncSession], Awaitable[object]]
) -> list[str]:
    """Make Finnhub's figures run until the test's ``stop`` acts on the user's settings, as
    the user would partway through; return what was asked after that."""
    monkeypatch.setattr(job, "STOP_CHECK_SECONDS", 0.01)
    after: list[str] = []

    async def slow(symbols: Iterable[str]) -> dict[str, ProviderScreenMetrics]:
        async with get_sessionmaker()() as session:
            await stop(session)
        for symbol in symbols:
            await asyncio.sleep(0.05)
            after.append(symbol)
        return {}

    monkeypatch.setattr(job, "fetch_screen_metrics", slow)
    return after


@pytest.mark.usefixtures("encryption")
def test_turning_the_refresh_off_stops_one_running(
    user: User, key: str, fakes: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _opt_in(user)
    after = _stopping_refresh(monkeypatch, lambda session: storage.disable(session, user.id))

    asyncio.run(job.refresh_due_users())

    assert len(after) <= 1  # Cancelled at once, not left to ask about every stock.
    refresh = client.get("/api/v1/me/nightly-refresh", headers=_headers(key)).json()
    assert refresh["latest_run"]["status"] == "stopped"
    assert "turned the nightly refresh off" in refresh["latest_run"]["error"]


@pytest.mark.usefixtures("encryption")
def test_unticking_a_key_stops_a_refresh_using_it(
    user: User, key: str, fakes: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def with_tiingo() -> None:
        async with get_sessionmaker()() as session:
            await storage.enable(session, user.id, settings, both)

    settings = NightlyRefreshSettings(
        refresh_time="00:00", time_zone="UTC", schedule=RefreshSchedule(frequency="nightly")
    )
    both = ProviderKeys(finnhub=SecretStr(FINNHUB), tiingo=SecretStr(TIINGO))
    asyncio.run(with_tiingo())
    finnhub_only = settings.model_copy(update={"use_keys": ["finnhub"]})
    after = _stopping_refresh(
        monkeypatch, lambda session: storage.enable(session, user.id, finnhub_only, both)
    )

    asyncio.run(job.refresh_due_users())

    assert len(after) <= 1
    run = client.get("/api/v1/me/nightly-refresh", headers=_headers(key)).json()["latest_run"]
    assert run["status"] == "stopped"
    assert "Tiingo key was unticked or changed" in run["error"]


@pytest.mark.usefixtures("encryption")
def test_saving_the_same_keys_does_not_stop_a_refresh(
    user: User, fakes: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def reason() -> str | None:
        async with get_sessionmaker()() as session:
            return await storage.stop_reason(
                session, user.id, ProviderKeys(finnhub=SecretStr(FINNHUB))
            )

    _opt_in(user)

    assert asyncio.run(reason()) is None


@pytest.mark.usefixtures("encryption")
def test_a_refresh_has_the_same_data_access_as_its_users_requests(
    user: User, fakes: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The admin's own use of sources not cleared for a paid product reaches their refresh."""
    monkeypatch.setattr(get_settings(), "admin_email", user.email)

    async def allow() -> None:
        async with get_sessionmaker()() as session:
            await update_own_restricted_sources(session, user.id, True)

    asyncio.run(allow())
    _opt_in(user)

    asyncio.run(job.refresh_due_users())

    assert fakes["restricted"] == ["True"]


@pytest.mark.usefixtures("encryption")
def test_a_users_own_universe_is_shown_to_no_one_else(
    user: User, fakes: dict[str, list[str]]
) -> None:
    _opt_in(user)
    asyncio.run(job.refresh_due_users())
    other = asyncio.run(make_user("bob@example.com"))

    status = client.get("/api/v1/screener/status", headers=_headers(_key_for(other))).json()

    assert not status["own"] and status["stocks"] == 0


@pytest.mark.usefixtures("encryption")
def test_a_failed_refresh_is_recorded_and_the_universe_kept(
    user: User, key: str, fakes: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def rejected(symbols: Iterable[str]) -> dict[str, ProviderScreenMetrics]:
        raise ProviderNotConfiguredError("Finnhub rejected your API key; update it in Settings.")

    _opt_in(user)
    monkeypatch.setattr(job, "fetch_screen_metrics", rejected)

    asyncio.run(job.refresh_due_users())

    refresh = client.get("/api/v1/me/nightly-refresh", headers=_headers(key)).json()
    assert refresh["latest_run"]["status"] == "failed"
    assert "Finnhub rejected" in refresh["latest_run"]["error"]
    assert refresh["last_success"] is None


# Reading Finnhub and combining the sources.


def test_finnhub_basic_financials_are_converted() -> None:
    payload = {
        "metric": {
            "marketCapitalization": 2500.0,
            "peTTM": 18.5,
            "grossMarginTTM": 42.0,
            "26WeekPriceReturnDaily": -5.0,
            "3MonthAverageTradingVolume": 1.5,
            "pfcfShareTTM": 20.0,
            "forwardPE": 15.0,
        }
    }

    metrics = parse_screen_metrics(payload)

    assert metrics is not None
    assert metrics.market_cap == pytest.approx(2.5e9)
    assert metrics.gross_margin == pytest.approx(0.42)
    assert metrics.return_6m == pytest.approx(-0.05)
    assert metrics.average_volume == pytest.approx(1.5e6)
    assert metrics.fcf_yield == pytest.approx(0.05)
    assert metrics.forward_pe == 15.0
    assert parse_screen_metrics({"metric": {"peTTM": 10}}) is None


def test_the_years_drawdown_is_read_only_when_the_low_came_after_the_high() -> None:
    """From the 52-week high to a later 52-week low is the year's deepest fall; a low
    before the high says nothing of the falls after it, so none is given."""
    later = {
        "52WeekHigh": 200.0,
        "52WeekHighDate": "2026-03-02",
        "52WeekLow": 150.0,
        "52WeekLowDate": "2026-08-14",
    }
    earlier = later | {"52WeekLowDate": "2026-01-05"}

    assert year_drawdown(later) == pytest.approx(-0.25)
    assert year_drawdown(earlier) is None
    assert year_drawdown(later | {"52WeekLowDate": None}) is None
    found = parse_screen_metrics({"metric": {"marketCapitalization": 2500.0, **later}})
    assert found is not None and found.drawdown_52w == pytest.approx(-0.25)


@pytest.mark.asyncio
async def test_a_home_listings_market_cap_is_converted_to_dollars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finnhub answers about TSM with Taipei's 2330.TW, in Taiwan dollars: the market cap is
    converted and the home shares' volume dropped; a share class asked as itself is kept,
    and a currency without a rate leaves the stock out rather than ranked wrongly."""

    async def rates(currencies: set[str]) -> dict[str, float]:
        return {currency: 0.031 for currency in currencies if currency == "TWD"}

    monkeypatch.setattr(screener_metrics, "fetch_exchange_rates", rates)

    def payload(symbol: str, cap_millions: float) -> dict[str, object]:
        metric = {"marketCapitalization": cap_millions, "peTTM": 23.0}
        return {"metric": metric | {"3MonthAverageTradingVolume": 31.0}, "symbol": symbol}

    found = {
        "TSM": parse_screen_metrics(payload("2330.TW", 59_255_464)),
        "BRK-B": parse_screen_metrics(payload("BRK.B", 1_000_000)),
        "HXSCL": parse_screen_metrics(payload("000660.KS", 883_384_960)),
        "AAPL": parse_screen_metrics(payload("AAPL", 5_000_000)),
    }

    converted = await screener_metrics.all_in_dollars(
        {symbol: metrics for symbol, metrics in found.items() if metrics is not None}
    )

    assert set(converted) == {"TSM", "BRK-B", "AAPL"}
    assert converted["TSM"].market_cap == pytest.approx(59_255_464e6 * 0.031)
    assert converted["TSM"].average_volume is None and converted["TSM"].pe_ratio == 23.0
    assert converted["BRK-B"].home_listing is None
    assert converted["BRK-B"].market_cap == pytest.approx(1e12)
    assert converted["AAPL"].average_volume == pytest.approx(31e6)


def test_price_history_fills_its_columns_and_the_provider_fills_gaps() -> None:
    provider = _metrics(5e9)
    today = date(2026, 10, 30)

    with_history = user_screen_metrics(provider, _history(), None, None, None, today)
    without_shares = user_screen_metrics(provider, None, None, None, None, today)

    assert with_history is not None and without_shares is None
    assert with_history.momentum_12_1 is not None and with_history.volatility is not None
    assert with_history.pe_ratio == 25.0
    assert with_history.return_6m != provider.return_6m


def test_forward_eps_is_the_price_over_the_forward_pe() -> None:
    """Finnhub's forward P/E gives forward EPS at the stock's price; an expected loss,
    which has no meaningful forward P/E, leaves both empty."""
    today = date(2026, 12, 3)
    expecting = ProviderScreenMetrics(
        market_cap=1e10, forward_pe=20.0, price=100.0, average_volume=1e6
    )
    losing = expecting.model_copy(update={"forward_pe": -8.0})

    growing = user_screen_metrics(expecting, None, None, None, None, today)
    loss = user_screen_metrics(losing, None, None, None, None, today)

    assert growing is not None and loss is not None
    assert growing.forward_pe == 20.0 and growing.forward_eps == pytest.approx(5.0)
    assert loss.forward_pe is None and loss.forward_eps is None


def test_sec_financials_come_before_finnhubs_and_keep_a_banks_blanks() -> None:
    """Finnhub's figures for banks are wrong (JPMorgan's revenue "grew" 109%, and its free
    cash flow yield was 18%): a company's current SEC financials come first, and the
    free cash flow and EBITDA a bank does not report stay empty rather than take
    Finnhub's. A company without SEC financials takes Finnhub's figures."""
    provider = _metrics(5e9).model_copy(
        update={"revenue_growth": 1.09, "fcf_yield": 0.183, "ev_to_ebitda": 9.0}
    )
    bank = sample_financials(
        revenue=flow("RevenuesNetOfInterestExpense", 400.0, growth=0.13),
        gross_profit=None,
        operating_income=None,
        capital_expenditure=None,
        depreciation_amortization=None,
        free_cash_flow=None,
        ebitda=None,
    )
    today = date.today()

    from_sec = user_screen_metrics(provider, _history(), None, bank, None, today)
    from_finnhub = user_screen_metrics(provider, _history(), None, None, None, today)

    assert from_sec is not None and from_finnhub is not None
    assert from_sec.revenue_growth == pytest.approx(0.13)
    assert from_sec.fcf_yield is None and from_sec.ev_to_ebitda is None
    assert from_sec.pe_ratio == pytest.approx(5e9 / 100.0)
    assert from_sec.gross_margin == 0.4  # the SEC has none, so Finnhub's fills it
    assert from_finnhub.revenue_growth == 1.09 and from_finnhub.fcf_yield == 0.183


def test_sic_codes_map_to_sectors_and_readable_industries() -> None:
    assert sector_for_sic(3571) == "Technology"  # computers
    assert sector_for_sic(2834) == "Health Care"  # drugs
    assert sector_for_sic(6798) == "Real Estate"  # REITs, inside the finance range
    assert sector_for_sic(6022) == "Finance"
    assert sector_for_sic(4911) == "Utilities"
    assert sector_for_sic(5331) == "Consumer Staples"  # Costco and Walmart
    assert sector_for_sic(5311) == "Consumer Discretionary"  # department stores
    assert sector_for_sic(None) is None and sector_for_sic(9995) is None
    assert sector_for_sic(4700) == "Consumer Discretionary"  # Expedia, Booking
    assert sector_for_sic(4731) == "Industrials"  # freight arranging
    assert sector_for_sic(6324) == "Health Care"  # UnitedHealth
    assert sector_for_sic(3826) == "Health Care"  # Thermo Fisher
    assert sector_for_sic(5912) == "Consumer Staples"  # drug stores
    assert sector_for_company(64803, 5912) == "Health Care"  # CVS Health
    assert sector_for_company(None, 5912) == "Consumer Staples"
    assert industry_name("SERVICES-PREPACKAGED SOFTWARE") == "Services-Prepackaged Software"


@pytest.mark.usefixtures("encryption")
def test_tiingos_snapshot_prices_etfs_in_place_of_finnhub_quotes(
    user: User, key: str, fakes: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def enable() -> None:
        async with get_sessionmaker()() as session:
            await storage.enable(
                session,
                user.id,
                NightlyRefreshSettings(
                    refresh_time="00:00",
                    time_zone="UTC",
                    price_history_limits={"tiingo": 50},
                    schedule=RefreshSchedule(frequency="nightly"),
                ),
                ProviderKeys(finnhub=SecretStr(FINNHUB), tiingo=SecretStr(TIINGO)),
            )

    asyncio.run(enable())
    histories = getattr(job, "fetch_histories")
    limits_used: list[Mapping[str, int | None] | None] = []

    async def snapshot() -> dict[str, float]:
        assert current_provider_keys().tiingo is not None, "on the user's own Tiingo key"
        return {"spy": 690.0, "thin": 9.0}

    async def recorded(
        symbols: Iterable[str], start: date, limits: Mapping[str, int | None] | None = None
    ) -> dict[str, pd.DataFrame]:
        limits_used.append(limits)
        found: dict[str, pd.DataFrame] = await histories(symbols, start, limits)
        return found

    monkeypatch.setattr(job, "fetch_last_prices", snapshot)
    monkeypatch.setattr(job, "fetch_histories", recorded)

    assert asyncio.run(job.refresh_due_users()) == 1

    # SPY's price comes from the snapshot; DUAL, which it lacks, still takes a quote.
    assert fakes["quotes"] == ["DUAL"]
    # The snapshot was one of the plan's requests this hour, so one history fewer.
    assert limits_used == [{"tiingo": 49}]
    screened = client.post("/api/v1/screener", headers=_headers(key), json={}).json()
    assert {item["symbol"]: item["price"] for item in screened["items"]}["SPY"] == 690.0


def test_only_a_refresh_of_every_stock_or_etf_takes_tiingos_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def snapshot() -> dict[str, float]:
        return {"spy": 690.0}

    monkeypatch.setattr(job, "fetch_last_prices", snapshot)

    def taken(universes: tuple[NightlyUniverse, ...], limits: PriceLimits | None) -> bool:
        choice = UniverseChoice(universes=universes)
        return bool(asyncio.run(job._price_snapshot(choice, limits)))

    assert taken(("us_etfs",), None) and taken(("us_stocks",), {"tiingo": 50})
    # A smaller refresh asks few quotes, and keeps its Tiingo requests for histories.
    assert not taken(("sp500",), None)
    # A Tiingo key allowed no histories is not used at all.
    assert not taken(("us_stocks", "us_etfs"), {"tiingo": 0})


def test_tiingos_snapshot_keeps_only_its_latest_session() -> None:
    now = datetime(2026, 12, 4, 0, 30, tzinfo=timezone.utc)
    payload = [
        {"ticker": "SPY", "tngoLast": 739.18, "timestamp": "2026-12-03T21:00:00+00:00"},
        {"ticker": "brk-b", "tngoLast": 574.46, "timestamp": "2026-12-03T21:00:00+00:00"},
        # Not traded in the latest session, so a Finnhub quote prices it instead.
        {"ticker": "OLD", "tngoLast": 11.57, "timestamp": "2026-09-30T20:00:00+00:00"},
        {"ticker": "NONE", "tngoLast": None, "timestamp": "2026-12-03T21:00:00+00:00"},
        {"ticker": "ZERO", "tngoLast": 0, "timestamp": "2026-12-03T21:00:00+00:00"},
    ]

    prices = screener_metrics.parse_last_prices(payload, now)

    assert prices == {"spy": 739.18, "brk-b": 574.46}
    assert prices[tiingo_symbol("BRK.B")] == 574.46
    # A snapshot Tiingo stopped updating a week ago is not used at all.
    assert screener_metrics.parse_last_prices(payload, now + timedelta(days=7)) == {}
    assert screener_metrics.parse_last_prices({"detail": "error"}, now) == {}


def test_finnhub_stand_ins_and_quotes_are_read() -> None:
    metrics = parse_screen_metrics(
        {
            "metric": {
                "marketCapitalization": 1000.0,
                "13WeekPriceReturnDaily": -8.5,
                "52WeekPriceReturnDaily": 26.98,
                "3MonthADReturnStd": 24.07,
                "beta": 1.1,
            }
        }
    )

    assert metrics is not None
    assert metrics.return_3m == pytest.approx(-0.085)
    assert metrics.return_52w == pytest.approx(0.2698)
    assert metrics.volatility_3m == pytest.approx(0.2407)
    assert metrics.beta == 1.1
    assert parse_quote_price({"c": 151.2}) == 151.2
    assert parse_quote_price({"c": 0, "pc": 0}) is None


# Choosing what the refresh may spend.


@pytest.mark.usefixtures("encryption")
def test_opting_in_stores_only_the_keys_chosen_and_says_what_a_refresh_uses(
    user: User, key: str
) -> None:
    response = client.put(
        "/api/v1/me/nightly-refresh",
        headers=_headers(key, finnhub=FINNHUB, tiingo=TIINGO, eodhd="eodhd-user-key"),
        json={"use_keys": ["finnhub", "tiingo"], "price_history_limits": {"tiingo": 30}},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["providers"] == ["finnhub", "tiingo"]
    assert body["price_history_limits"] == {"tiingo": 30}
    record = _stored(user)
    assert record is not None
    plain = json.loads(decrypt_secret(record.credentials).get_secret_value())
    assert set(plain) == {"finnhub", "tiingo"}, "the EODHD key is not stored"
    use = {item["provider"]: item["requests"] for item in body["key_use"]}
    # Listings and ETFs assumed, since no refresh has run, and 30 price histories.
    assert use == {"finnhub": 5_000 + 4_600, "tiingo": 30}


@pytest.mark.usefixtures("encryption")
def test_a_refresh_fetches_only_as_many_histories_as_chosen_and_records_its_use(
    user: User, key: str, fakes: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def enable() -> None:
        async with get_sessionmaker()() as session:
            await storage.enable(
                session,
                user.id,
                NightlyRefreshSettings(
                    refresh_time="00:00",
                    time_zone="UTC",
                    price_history_limits={"tiingo": 1},
                    schedule=RefreshSchedule(frequency="nightly"),
                ),
                ProviderKeys(finnhub=SecretStr(FINNHUB), tiingo=SecretStr(TIINGO)),
            )

    asyncio.run(enable())
    histories = getattr(job, "fetch_histories")

    async def counted(
        symbols: Iterable[str], start: date, limits: Mapping[str, int | None] | None = None
    ) -> dict[str, pd.DataFrame]:
        assert limits == {"tiingo": 1}
        ordered = list(symbols)[:1]
        for symbol in ordered:
            usage.record("tiingo", TIINGO, symbols=[symbol])
        assert not current_provider_keys().store_history, "bulk work is not stored"
        found: dict[str, pd.DataFrame] = await histories(ordered, start, limits)
        return found

    monkeypatch.setattr(job, "fetch_histories", counted)

    assert asyncio.run(job.refresh_due_users()) == 1

    assert fakes["histories"] == ["BIG"]
    refresh = client.get("/api/v1/me/nightly-refresh", headers=_headers(key)).json()
    assert refresh["last_success"]["usage"] == {"tiingo": 1}
    assert {item["provider"]: item["requests"] for item in refresh["key_use"]}["tiingo"] == 1


def test_finnhub_symbol_list_gives_the_exchange_listed_etfs() -> None:
    rows = [
        {"symbol": "VOO", "description": "VANGUARD S&P 500 ETF", "type": "ETP", "mic": "ARCX"},
        {"symbol": "QQQM", "description": "INVESCO NASDAQ 100 ETF", "type": "ETP", "mic": "XNAS"},
        {"symbol": "AAPL", "description": "APPLE INC", "type": "Common Stock", "mic": "XNAS"},
        {"symbol": "OTCETF", "description": "Over the counter", "type": "ETP", "mic": "OOTC"},
        {"symbol": "BAD.WS", "description": "Not a plain ticker", "type": "ETP", "mic": "ARCX"},
    ]

    listings = parse_etf_listings(rows)

    assert listings == [
        EtfListing("QQQM", "Invesco Nasdaq 100 ETF", "Nasdaq"),
        EtfListing("VOO", "Vanguard S&P 500 ETF", "NYSE Arca"),
    ]


def test_an_etfs_basic_financials_need_only_a_volume() -> None:
    payload = {
        "metric": {
            "13WeekPriceReturnDaily": 3.1,
            "26WeekPriceReturnDaily": 6.4,
            "52WeekPriceReturnDaily": 13.5,
            "3MonthADReturnStd": 10.3,
            "3MonthAverageTradingVolume": 6.8,
            "52WeekHigh": 718.47,
            "beta": 1.02,
        }
    }

    metrics = parse_etf_metrics(payload)

    assert metrics is not None and metrics.market_cap is None
    assert metrics.average_volume == pytest.approx(6.8e6)
    assert metrics.return_3m == pytest.approx(0.031)
    assert metrics.return_52w == pytest.approx(0.135) and metrics.week_52_high == 718.47
    assert parse_etf_metrics({"metric": {"52WeekHigh": 10.0}}) is None


def test_stocks_and_etfs_share_histories_in_proportion() -> None:
    stocks = [f"S{i}" for i in range(6)]
    etfs = ["E0", "E1", "E2"]

    merged = job.interleave(stocks, etfs)

    assert sorted(merged) == sorted(stocks + etfs)
    assert merged[:3].count("E0") + merged[:3].count("S0") == 2
    assert [name for name in merged if name.startswith("E")] == etfs
    assert sum(name.startswith("E") for name in merged[:6]) == 2
    assert job.interleave([], etfs) == etfs and job.interleave(stocks, []) == stocks


def test_every_etf_is_checked_once_a_week() -> None:
    now = datetime(2026, 11, 6, 3, 0, tzinfo=timezone.utc)

    assert job.scans_every_etf(None, now)
    assert not job.scans_every_etf(now - timedelta(days=3), now)
    # A refresh that ran a little later last week still scans tonight.
    assert job.scans_every_etf(now - timedelta(days=6, hours=23, minutes=30), now)


def test_between_weekly_scans_only_the_kept_etfs_are_checked(
    user: User, fakes: dict[str, list[str]]
) -> None:
    use_provider_keys(ProviderKeys(finnhub=SecretStr(FINNHUB), user_id=user.id))
    now = datetime.now(timezone.utc)

    first = asyncio.run(job.build_user_universe(user.id, now, None, None))
    assert first.scanned_etfs and fakes["etf_lists"] == ["asked"]
    assert fakes["etf_metrics"] == ["SPY", "THIN"]

    second = asyncio.run(job.build_user_universe(user.id, now, None, now - timedelta(days=1)))

    # The symbol list is not asked for again, and only SPY, which was kept, is checked.
    assert not second.scanned_etfs and fakes["etf_lists"] == ["asked"]
    assert fakes["etf_metrics"] == ["SPY", "THIN", "SPY"]
    assert second.stocks == first.stocks


@pytest.mark.usefixtures("encryption")
def test_a_refresh_that_scans_every_etf_records_when(
    user: User, fakes: dict[str, list[str]]
) -> None:
    _opt_in(user)

    asyncio.run(job.refresh_due_users())

    async def scanned() -> datetime | None:
        async with get_sessionmaker()() as session:
            record = await session.get(NightlyRefreshRecord, user.id)
            return None if record is None else record.etfs_scanned_at

    assert asyncio.run(scanned()) is not None


# Chosen sets and added tickers.


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch, fakes: dict[str, list[str]]) -> list[str]:
    """Every symbol whose Finnhub metrics a refresh asks for, in order, through the
    fixture's fake."""
    symbols: list[str] = []
    metrics: Callable[[Iterable[str]], Awaitable[dict[str, ProviderScreenMetrics]]] = getattr(
        job, "fetch_screen_metrics"
    )

    async def counted(wanted: Iterable[str]) -> dict[str, ProviderScreenMetrics]:
        wanted = list(wanted)
        symbols.extend(wanted)
        return await metrics(wanted)

    monkeypatch.setattr(job, "fetch_screen_metrics", counted)
    return symbols


def _members(*ciks: int, classes: dict[int, int] | None = None) -> Callable[..., Any]:
    """A fake index whose companies are ``ciks``."""

    async def members(index: str, listings: Iterable[Listing]) -> IndexMembers:
        chosen = [listing for listing in listings if listing.cik in ciks]
        return IndexMembers(listings=chosen, classes=classes or dict.fromkeys(ciks, 1))

    return members


@pytest.mark.usefixtures("encryption")
def test_the_sets_and_tickers_chosen_are_stored_and_estimated(user: User, key: str) -> None:
    response = client.put(
        "/api/v1/me/nightly-refresh",
        headers=_headers(key, finnhub=FINNHUB),
        json={"universes": ["sp500"], "custom_symbols": ["brk.b", "7203.T", "BRK.B"]},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["universes"] == ["sp500"]
    assert body["custom_symbols"] == ["BRK.B", "7203.T"], "upper case, each once"
    finnhub = next(item for item in body["key_use"] if item["provider"] == "finnhub")
    assert finnhub["requests"] == 545 + 2, "the index's listings and the tickers added"
    preview = client.get(
        "/api/v1/me/nightly-refresh",
        headers=_headers(key, finnhub=FINNHUB),
        params={"use_key": ["finnhub"], "universe": ["sp500", "nasdaq100"]},
    ).json()
    # The Nasdaq-100's companies in the S&P 500 too are counted once.
    assert [item["requests"] for item in preview["key_use"]] == [545 + 115 - 90]
    refusals: list[dict[str, list[str]]] = [
        {"universes": [], "custom_symbols": []},
        {"universes": ["everything"]},
        {"custom_symbols": ["NOT A TICKER"]},
    ]
    for refused in refusals:
        answer = client.put(
            "/api/v1/me/nightly-refresh", headers=_headers(key, finnhub=FINNHUB), json=refused
        )
        assert answer.status_code == 422, refused


@pytest.mark.usefixtures("encryption")
def test_a_refresh_of_nasdaq_stocks_asks_only_about_them_and_no_etfs(
    user: User, fakes: dict[str, list[str]], asked: list[str]
) -> None:
    _opt_in(user, ["nasdaq"])

    assert asyncio.run(job.refresh_due_users()) == 1

    assert asked == ["BIG"], "only the stock listed on Nasdaq"
    assert fakes["etf_lists"] == [] and fakes["etf_metrics"] == []
    record = _stored(user)
    assert record is not None and record.etfs_scanned_at is None


@pytest.mark.usefixtures("encryption")
def test_a_stock_in_several_sets_chosen_is_asked_about_once(
    user: User, fakes: dict[str, list[str]], asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # BIG is listed on Nasdaq and in both indexes; MID is in the S&P 500.
    monkeypatch.setattr(job, "index_members", _members(1, 2))
    _opt_in(user, ["nasdaq", "sp500", "nasdaq100"], custom=["BIG"])

    asyncio.run(job.refresh_due_users())

    assert sorted(asked) == ["BIG", "MID"]


@pytest.mark.usefixtures("encryption")
def test_us_and_international_stocks_together_ask_about_each_stock_once(
    user: User, fakes: dict[str, list[str]], asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def foreign(session: object) -> set[int]:
        return {2, 5}

    monkeypatch.setattr(job, "foreign_companies", foreign)
    _opt_in(user, ["international"])
    asyncio.run(job.refresh_due_users())
    assert sorted(asked) == ["DUAL", "MID"], "the foreign companies alone"

    asked.clear()
    _opt_in(user, ["us_stocks", "international"])
    asyncio.run(job.refresh_due_users(datetime.now(timezone.utc) + timedelta(days=1)))
    assert sorted(asked) == sorted(listing.symbol for listing in LISTINGS)


def test_foreign_companies_are_those_filing_as_foreign_issuers_or_in_another_currency() -> None:
    async def run() -> set[int]:
        now = datetime.now(timezone.utc)
        async with get_sessionmaker()() as session:
            for cik, figures in {
                1: {"currency": "USD"},
                2: {"currency": "EUR"},
                3: {"currency": "USD", "foreign_issuer": True},
                4: {"currency": "USD", "foreign_issuer": False},
            }.items():
                session.add(
                    ScreenerFundamentalsRecord(cik=cik, refreshed_at=now, financials=figures)
                )
            await session.commit()
            return await foreign_companies(session)

    assert asyncio.run(run()) == {2, 3}


def test_a_foreign_companys_reporting_currency_is_read_from_its_filings() -> None:
    """The currency each foreign company reports in, by ticker, with nothing said of a US
    one or of one with no stored filings."""

    async def run() -> dict[str, str]:
        now = datetime.now(timezone.utc)
        async with get_sessionmaker()() as session:
            names = {"KSPI": 11, "HSBC": 12, "KO": 13, "NEW": 14}
            await replace_listings(
                session,
                [Listing(symbol=s, cik=c, name=s, exchange="NYSE") for s, c in names.items()],
                {},
            )
            for cik, figures in {
                11: {"currency": "KZT", "foreign_issuer": True},
                12: {"currency": "USD", "foreign_issuer": True},
                13: {"currency": "USD", "foreign_issuer": False},
            }.items():
                session.add(
                    ScreenerFundamentalsRecord(cik=cik, refreshed_at=now, financials=figures)
                )
            await session.commit()
        return await foreign_currencies(["kspi", "HSBC", "KO", "NEW", "GONE"])

    assert asyncio.run(run()) == {"KSPI": "KZT", "HSBC": "USD"}


@pytest.mark.usefixtures("encryption")
def test_a_refresh_of_an_index_keeps_its_companies_main_share_classes(
    user: User, fakes: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    async def metrics(symbols: Iterable[str]) -> dict[str, ProviderScreenMetrics]:
        symbols = list(symbols)
        asked.extend(symbols)
        found = {symbol: _metrics(5e9) for symbol in symbols}
        # BIGN is Big Corp's note: a market cap, but hardly traded.
        found["BIGN"] = _metrics(5e9).model_copy(update={"average_volume": 10.0})
        return {symbol: found[symbol] for symbol in symbols}

    async def seed() -> None:
        async with get_sessionmaker()() as session:
            await replace_listings(
                session,
                [*LISTINGS, Listing(symbol="BIGN", cik=1, name="Big Corp", exchange="Nasdaq")],
                {"BIG": 1e8, "MID": 1e7},
            )

    asyncio.run(seed())
    monkeypatch.setattr(job, "index_members", _members(1, 2))
    monkeypatch.setattr(job, "fetch_screen_metrics", metrics)
    _opt_in(user, ["sp500"])

    assert asyncio.run(job.refresh_due_users()) == 1

    assert sorted(asked) == ["BIG", "BIGN", "MID"]
    assert fakes["etf_metrics"] == []
    key = _key_for(user)
    screened = client.post("/api/v1/screener", headers=_headers(key), json={}).json()
    assert sorted(item["symbol"] for item in screened["items"]) == ["BIG", "MID"]


@pytest.mark.usefixtures("encryption")
def test_tickers_added_are_refreshed_whatever_the_floors_and_explained_when_they_cannot_be(
    user: User, fakes: dict[str, list[str]], asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stand_ins(symbol: str) -> list[str]:
        # DUAL plays the US listing of a company listed abroad.
        return ["DUAL"] if symbol == "7203.T" else []

    monkeypatch.setattr(job, "us_listings", stand_ins)
    _opt_in(user, ["nasdaq"], custom=["TINY", "SPY", "7203.T", "0700.HK", "ZZZZ"])

    asyncio.run(job.refresh_due_users())

    # Each stock once, and the ETF on its own, with no scan of every ETF.
    assert sorted(asked) == ["BIG", "DUAL", "TINY"]
    assert fakes["etf_metrics"] == ["SPY"] and fakes["etf_lists"] == ["asked"]
    # Those added get price histories first.
    assert fakes["histories"][:3] == ["DUAL", "TINY", "SPY"]
    key = _key_for(user)
    screened = client.post("/api/v1/screener", headers=_headers(key), json={}).json()
    # TINY is far below the market cap floor, but was asked for.
    assert sorted(item["symbol"] for item in screened["items"]) == ["BIG", "DUAL", "SPY", "TINY"]
    notes = client.get("/api/v1/me/nightly-refresh", headers=_headers(key)).json()["latest_run"][
        "notes"
    ]
    assert any("7203.T" in note and "DUAL" in note for note in notes)
    assert any("0700.HK" in note and "left out" in note for note in notes)
    assert any(note.startswith("ZZZZ is not a stock or ETF") for note in notes)


@pytest.mark.usefixtures("encryption")
def test_a_refresh_of_an_index_the_sec_cannot_give_fails_and_keeps_the_universe(
    user: User, fakes: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreachable(index: str, listings: Iterable[Listing]) -> IndexMembers:
        raise DataFetchError("The SEC's fund filings could not be reached.")

    monkeypatch.setattr(job, "index_members", unreachable)
    _opt_in(user, ["nasdaq100"])

    asyncio.run(job.refresh_due_users())

    key = _key_for(user)
    refresh = client.get("/api/v1/me/nightly-refresh", headers=_headers(key)).json()
    assert refresh["latest_run"]["status"] == "failed"
    assert "Nasdaq-100's companies could not be read" in refresh["latest_run"]["error"]


def test_index_funds_and_the_sec_write_a_company_alike() -> None:
    pairs = [
        ("Applied Materials, Inc.", "APPLIED MATERIALS INC /DE"),
        ("Exxon Mobil Corp.", "ExxonMobil Holdings Corp"),
        ("McDonald's Corp.", "MCDONALDS CORP"),
        ("TJX Cos., Inc. (The)", "TJX COMPANIES INC /DE/"),
        ("Charles Schwab Corp. (The)", "SCHWAB CHARLES CORP"),
        ("NXP Semiconductors NV", "NXP Semiconductors N.V."),
        ("CRH plc", "CRH PUBLIC LTD CO"),
        ("DR Horton, Inc.", "HORTON D R INC /DE/"),
        ("JB Hunt Transport Services, Inc.", "HUNT J B TRANSPORT SERVICES INC"),
        ("WR Berkley Corp.", "BERKLEY W R CORP"),
        ("US Bancorp", "US BANCORP \\DE\\"),
        ("US Bancorp", "US BANCORP DE"),
        ("The J.M. Smucker Co.", "SMUCKER J M CO"),
    ]
    for filed, listed in pairs:
        assert set(name_keys(filed)) & set(name_keys(listed)), (filed, listed)
    assert not set(name_keys("Apple Inc.")) & set(name_keys("Applied Materials Inc"))
    # Only a run of single letters is joined, and a state code only ends a longer name.
    assert name_keys("GE C X") == ("gecx", "cx ge")
    assert name_keys("Bank OZK DE")[0] == "bankozk" and name_keys("Kraft DE")[0] == "kraftde"


@pytest.mark.asyncio
async def test_a_renamed_index_company_is_found_by_its_name_at_the_sec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fund that still writes a company's old or new name matches the SEC's listing."""
    from app.data import index_members as members
    from app.data.fund_filings import FundFiling, FiledHolding

    stocks = [
        FiledHolding(name="GE Aerospace", weight=0.01, asset_class="Stocks"),
        FiledHolding(name="Equity Residential", weight=0.01, asset_class="Stocks"),
    ]
    filing = FundFiling(
        series_id="S000004310",
        series_name="iShares Core S&P 500 ETF",
        as_of=date(2026, 6, 30),
        holdings_count=2,
        asset_mix={"Stocks": 1.0},
        top_holdings=stocks,
        stocks=stocks,
    )

    async def fetch(symbol: str) -> FundFiling:
        return filing

    monkeypatch.setattr(members, "fetch_fund_filing", fetch)
    listings = [
        Listing(symbol="GE", cik=1, name="GENERAL ELECTRIC CO", exchange="NYSE"),
        Listing(symbol="VMRK", cik=2, name="VIVMARK RESIDENTIAL", exchange="NYSE"),
    ]

    found = await members.index_members("sp500", listings)

    assert found.classes == {1: 1, 2: 1}


def test_each_price_history_key_fetches_up_to_its_own_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, str]] = []

    async def fake_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        keys = current_provider_keys()
        live = [name for name in ("tiingo", "fmp", "eodhd", "alpha_vantage") if getattr(keys, name)]
        assert len(live) == 1, "one key at a time"
        asked.append((live[0], symbol))
        if live[0] == "eodhd" and symbol == "E":
            raise ProviderLimitError("EODHD's plan is used up for today.")
        return _history()

    monkeypatch.setattr(screener_metrics, "fetch_price_history", fake_history)
    use_provider_keys(
        ProviderKeys(tiingo=SecretStr("t"), eodhd=SecretStr("e"), fmp=SecretStr("f"), admin=True)
    )

    found = asyncio.run(
        screener_metrics.fetch_histories(
            ["A", "B", "C", "D", "E", "F"],
            date(2026, 1, 1),
            {"tiingo": 2, "fmp": 0, "eodhd": None},
        )
    )

    # Tiingo takes the first two, FMP none, and EODHD the rest until its plan stops it.
    assert asked == [
        ("tiingo", "A"),
        ("tiingo", "B"),
        ("eodhd", "C"),
        ("eodhd", "D"),
        ("eodhd", "E"),
    ]
    assert sorted(found) == ["A", "B", "C", "D"]
    assert current_provider_keys().admin, "the user's keys are back afterwards"


def test_finnhub_fetches_price_histories_only_when_chosen_and_only_in_its_own_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A paid Finnhub plan's candles are a price-history key the user opts in to: its key
    is stored for the metrics either way, so it fetches histories only with a limit chosen
    for it, last, after the cheaper keys, at the pace of its plan's limit; the other keys'
    misses never fall to it."""
    assert storage.price_limits(["finnhub", "tiingo"], None) == {"tiingo": 44}
    assert storage.price_limits(["finnhub", "tiingo"], {"finnhub": None}) == {
        "tiingo": 44,
        "finnhub": None,
    }
    turns: list[tuple[str, str]] = []
    paces: list[int] = []

    async def fake_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        keys = current_provider_keys()
        live = [name for name in ("tiingo", "finnhub") if getattr(keys, name)]
        assert len(live) == 1, "one key at a time, Finnhub's too"
        turns.append((live[0], symbol))
        return _history()

    class Pacer(RequestPacer):
        def __init__(self, per_minute: int) -> None:
            paces.append(per_minute)
            super().__init__(per_minute)

        async def wait(self) -> None:
            return None

    monkeypatch.setattr(screener_metrics, "fetch_price_history", fake_history)
    monkeypatch.setattr(screener_metrics, "RequestPacer", Pacer)
    use_provider_keys(ProviderKeys(tiingo=SecretStr("t"), finnhub=SecretStr(FINNHUB)))
    fetcher.note_finnhub_limit(FINNHUB, 300)

    found = asyncio.run(
        screener_metrics.fetch_histories(
            ["A", "B", "C"], date(2026, 1, 1), {"tiingo": 1, "finnhub": None}
        )
    )

    assert turns[0] == ("tiingo", "A") and sorted(turns[1:]) == [("finnhub", "B"), ("finnhub", "C")]
    assert sorted(found) == ["A", "B", "C"]
    assert paces[-1] == int(300 * screener_metrics.FINNHUB_NIGHTLY_SHARE)


@pytest.mark.usefixtures("encryption")
def test_finnhubs_price_histories_share_its_row_in_the_estimate(user: User, key: str) -> None:
    preview = client.get(
        "/api/v1/me/nightly-refresh",
        headers=_headers(key, finnhub=FINNHUB),
        params={"use_key": ["finnhub"], "universe": ["sp500"], "price_limit": ["finnhub:100"]},
    ).json()
    assert [item["provider"] for item in preview["key_use"]] == ["finnhub"]
    assert preview["key_use"][0]["requests"] == 545 + 100
    assert "candles" in preview["key_use"][0]["detail"]


@pytest.mark.usefixtures("encryption")
def test_a_refreshs_counts_estimate_only_a_refresh_of_the_same_choice(user: User, key: str) -> None:
    client.put(
        "/api/v1/me/nightly-refresh",
        headers=_headers(key, finnhub=FINNHUB),
        json={"universes": ["sp500"]},
    )

    async def ran(choice: dict[str, object]) -> None:
        async with get_sessionmaker()() as session:
            run_id = await storage.start_run(session, user.id, choice=choice)
            await storage.finish_run(session, run_id, stocks=10, priced=0, usage={"finnhub": 7})

    # A refresh that rebuilt everything, before the choice changed to the S&P 500.
    asyncio.run(
        ran(
            {
                "universes": ["us_stocks", "us_etfs"],
                "custom_symbols": [],
                "price_history_limits": {},
            }
        )
    )

    def finnhub(universes: list[str]) -> int:
        body = client.get(
            "/api/v1/me/nightly-refresh",
            headers=_headers(key, finnhub=FINNHUB),
            params={"use_key": ["finnhub"], "universe": universes},
        ).json()
        return int(body["key_use"][0]["requests"])

    assert finnhub(["sp500"]) == 545, "not the everything-refresh's count"
    assert finnhub(["us_stocks", "us_etfs"]) == 7, "that refresh's own count, for its choice"
    assert finnhub(["us_stocks", "us_etfs", "nasdaq", "sp500"]) > finnhub(["us_stocks"])


@pytest.mark.asyncio
async def test_a_paid_finnhub_plan_paces_the_refresh_faster(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refresh starts at the free plan's pace and, once Finnhub's answer reports the
    key's paid plan of 900 a minute, sends 85% of that, so it finishes, and costs, less."""
    monkeypatch.setattr(usage, "_reported", {})
    rates: list[float] = []

    class Pacer(RequestPacer):
        async def wait(self) -> None:
            rates.append(self.per_minute)

    async def fake_get(path: str, params: dict[str, str], key: str, client: Any) -> Any:
        usage.note_report(
            "finnhub", key, [usage.ReportedLimit("minute", "requests", 900, 899, None)]
        )
        return {"symbol": params["symbol"]}

    monkeypatch.setattr(screener_metrics, "RequestPacer", Pacer)
    monkeypatch.setattr(screener_metrics, "finnhub_key", lambda: "paid-key")
    monkeypatch.setattr(screener_metrics, "finnhub_get", fake_get)
    monkeypatch.setattr(screener_metrics, "FINNHUB_WORKERS", 1)

    found = await screener_metrics._paced_finnhub(["AAPL", "MSFT", "NVDA"], "quote", {}, dict)

    assert len(found) == 3
    assert rates == [51, 765, 765]


def _opt_in_at(
    user: User, refresh_time: str, time_zone: str, schedule: RefreshSchedule | None = None
) -> None:
    async def enable() -> None:
        async with get_sessionmaker()() as session:
            await storage.enable(
                session,
                user.id,
                NightlyRefreshSettings(
                    refresh_time=refresh_time,
                    time_zone=time_zone,
                    schedule=schedule or RefreshSchedule(frequency="nightly"),
                ),
                ProviderKeys(finnhub=SecretStr(FINNHUB)),
            )

    asyncio.run(enable())


@pytest.mark.usefixtures("encryption")
def test_each_hourly_check_counts_the_other_refreshes_it_starts(user: User) -> None:
    """Refreshes at 7:00 and 7:05 PM New York time start in the same check, at 7:07; one at
    7:10 waits for the next. The user's own refresh is not counted among the others."""
    _opt_in_at(user, "19:00", "America/New_York")
    for email, at in [
        ("a@example.invalid", "19:00"),
        ("b@example.invalid", "19:05"),
        ("c@example.invalid", "19:10"),
    ]:
        _opt_in_at(asyncio.run(make_user(email)), at, "America/New_York")
    now = datetime(2026, 11, 11, 15, 0, tzinfo=timezone.utc)  # 10:00 AM in New York

    async def slots() -> list[Any]:
        async with get_sessionmaker()() as session:
            return await storage.time_slots(session, user.id, now)

    found = {slot.checks_at: slot.others for slot in asyncio.run(slots())}

    assert len(found) == 24 and min(found) == datetime(2026, 11, 11, 15, 7, tzinfo=timezone.utc)
    assert found[datetime(2026, 11, 12, 0, 7, tzinfo=timezone.utc)] == 2  # 7:07 PM EST
    assert found[datetime(2026, 11, 12, 1, 7, tzinfo=timezone.utc)] == 1
    assert sum(found.values()) == 3


@pytest.mark.usefixtures("encryption")
def test_sharing_counts_the_others_only_on_the_days_they_refresh(user: User) -> None:
    """A schedule after each trading day shares its weekday runs with another user's
    trading-day refresh at the same hour, but a Saturday run of a nightly schedule shares
    with no one: each refresh is counted on the days it runs, two weeks ahead."""
    _opt_in_at(
        asyncio.run(make_user("weekdays@example.invalid")),
        "19:00",
        "America/New_York",
        RefreshSchedule(frequency="trading_days"),
    )
    _opt_in_at(
        asyncio.run(make_user("saturdays@example.invalid")),
        "09:00",
        "America/New_York",
        RefreshSchedule(frequency="weekly", weekday=5),
    )
    now = datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc)  # Friday, 10:00 AM in New York

    async def check(schedule: RefreshSchedule) -> NightlySharing:
        async with get_sessionmaker()() as session:
            return await storage.sharing(
                session,
                user.id,
                NightlySharingCheck(
                    refresh_time="19:00", time_zone="America/New_York", schedule=schedule
                ),
                now,
            )

    nightly = asyncio.run(check(RefreshSchedule(frequency="nightly")))
    by_day = {
        run.checks_at.astimezone(ZoneInfo("America/New_York")).date(): run.others
        for run in nightly.runs
    }

    assert nightly.days == storage.SHARING_DAYS
    assert by_day[date(2026, 12, 11)] == 1  # Friday
    assert by_day[date(2026, 12, 12)] == 0  # Saturday: the other refreshes only after sessions
    assert by_day[date(2026, 12, 14)] == 1  # Monday
    assert len(nightly.runs) == 14 and max(by_day) == date(2026, 12, 24)
    assert nightly.busiest is not None
    assert nightly.busiest.checks_at == datetime(2026, 12, 12, 0, 7, tzinfo=timezone.utc)
    weekly = asyncio.run(check(RefreshSchedule(frequency="weekly", weekday=5)))
    assert [run.others for run in weekly.runs] == [0, 0]


def test_the_check_minute_matches_the_deploy_schedule() -> None:
    """The minute the slots assume is the one Cloud Scheduler calls at."""
    script = open("deploy/cloud-run.sh").read()
    assert (
        f'NIGHTLY_SCHEDULE="${{NIGHTLY_SCHEDULE-{storage.NIGHTLY_CHECK_MINUTE} * * * *}}"' in script
    )


def test_one_keys_price_histories_are_fetched_several_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A key on its own is asked several histories at once, at most HISTORY_WORKERS, in
    order and up to its limit, so a paid plan's thousands take minutes."""
    started: list[str] = []
    running = most = 0

    async def slow_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        nonlocal running, most
        started.append(symbol)
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.02)
        running -= 1
        return _history()

    monkeypatch.setattr(screener_metrics, "fetch_price_history", slow_history)
    monkeypatch.setitem(screener_metrics.HISTORY_PER_MINUTE, "eodhd", 60_000)
    use_provider_keys(ProviderKeys(eodhd=SecretStr("e")))
    symbols = [f"S{number:02d}" for number in range(20)]

    found = asyncio.run(screener_metrics.fetch_histories(symbols, date(2026, 1, 1), {"eodhd": 15}))

    # The first 15, largest first, are the ones tried; a few milliseconds' pacing may let
    # one start just before the one claimed ahead of it.
    assert sorted(started) == symbols[:15] and sorted(found) == symbols[:15]
    assert 1 < most <= screener_metrics.HISTORY_WORKERS


def test_preferreds_units_and_warrants_are_told_apart_from_common_shares() -> None:
    rows = [
        {"symbol": "GOOGL", "type": "Common Stock", "description": "ALPHABET INC-CL A"},
        {"symbol": "GOOGM", "type": "Common Stock", "description": "ALPHABET INC - DEP PFD"},
        {"symbol": "JPM.PRC", "type": "Preference", "description": "JPMORGAN CHASE & CO"},
        {"symbol": "ABCDU", "type": "Unit", "description": "ABC ACQUISITION CORP"},
        {"symbol": "BRK.B", "type": "Common Stock", "description": "BERKSHIRE HATHAWAY INC-CL B"},
        {"symbol": "ASML", "type": "ADR", "description": "ASML HOLDING NV-NY REG SHS"},
    ]

    assert parse_non_common(rows) == {"GOOGM", "JPM-PRC", "ABCDU"}


def test_holdings_and_the_likeliest_candidates_get_price_histories_first(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = {1: ["ZED"], 3: ["ACME", "ZED"]}

    async def holdings(session: object, user_id: str, number: int) -> list[Any]:
        return [SimpleNamespace(symbol=symbol) for symbol in held.get(number, [])]

    async def universe(session: object, user_id: str) -> Any:
        return SimpleNamespace(refreshed_at=datetime.now(timezone.utc))

    def candidate(symbol: str, lenses: int, cap: float) -> Any:
        return SimpleNamespace(symbol=symbol, lenses=["x"] * lenses, market_cap=cap)

    async def candidates(session: object, found: object, request: object) -> Any:
        return [candidate("BIG", 1, 9e11), candidate("MANY", 3, 1e9), candidate("ACME", 1, 1)], []

    monkeypatch.setattr(job, "get_holdings", holdings)
    monkeypatch.setattr(job, "user_universe", universe)
    monkeypatch.setattr(job, "gather_candidates", candidates)

    assert asyncio.run(job.history_priorities(user.id)) == ["ZED", "ACME", "MANY", "BIG"]


# Which tickers a refresh covers, from stored data alone.


@pytest.mark.usefixtures("encryption")
def test_the_refresh_lists_every_ticker_it_covers_and_which_are_held(
    user: User, key: str, fakes: dict[str, list[str]]
) -> None:
    none = client.get("/api/v1/me/nightly-refresh/tickers", headers=_headers(key)).json()
    assert none == {
        "enabled": False,
        "tickers": [],
        "in_screener": 0,
        "refreshed_at": None,
        "notes": [],
    }
    nothing = client.post(
        "/api/v1/me/nightly-refresh/custom-symbols",
        headers=_headers(key),
        json={"symbols": ["TINY"]},
    )
    assert nothing.status_code == 404
    _opt_in(user)
    assert asyncio.run(job.refresh_due_users()) == 1
    asked = len(fakes["histories"])

    listed = client.get("/api/v1/me/nightly-refresh/tickers", headers=_headers(key)).json()
    by_symbol = {ticker["symbol"]: ticker for ticker in listed["tickers"]}
    assert listed["enabled"] and listed["in_screener"] == 4
    assert by_symbol["BIG"]["status"] == "in_screener" and by_symbol["BIG"]["refreshed_at"]
    assert by_symbol["BIG"]["sets"] == ["us_stocks"]
    # Too small for the screener: covered, but left out by the last refresh.
    assert by_symbol["TINY"]["status"] == "left_out" and by_symbol["TINY"]["refreshed_at"] is None
    assert by_symbol["SPY"]["kind"] == "etf" and by_symbol["SPY"]["sets"] == ["us_etfs"]
    # The held stocks come first.
    assert [t["status"] for t in listed["tickers"][:4]] == ["in_screener"] * 4

    coverage = client.post(
        "/api/v1/me/nightly-refresh/coverage",
        headers=_headers(key),
        json={"symbols": ["tiny", "ZZZ", "BIG"]},
    ).json()
    assert coverage["tickers"] == [
        {"symbol": "TINY", "status": "left_out", "refreshed_at": None, "can_add": True},
        {"symbol": "ZZZ", "status": "not_covered", "refreshed_at": None, "can_add": True},
        {
            "symbol": "BIG",
            "status": "in_screener",
            "refreshed_at": by_symbol["BIG"]["refreshed_at"],
            "can_add": False,
        },
    ]
    # One click adds it to the refresh, keeping every other setting.
    added = client.post(
        "/api/v1/me/nightly-refresh/custom-symbols",
        headers=_headers(key),
        json={"symbols": ["TINY"]},
    ).json()
    assert added["custom_symbols"] == ["TINY"] and added["universes"] == ["us_stocks", "us_etfs"]
    again = client.post(
        "/api/v1/me/nightly-refresh/coverage", headers=_headers(key), json={"symbols": ["TINY"]}
    ).json()["tickers"][0]
    assert (again["status"], again["can_add"]) == ("next_refresh", False)
    # Adding a ticker by hand: the next refresh fetches it.
    _opt_in(user, ["nasdaq"], custom=["TINY"])
    listed = client.get("/api/v1/me/nightly-refresh/tickers", headers=_headers(key)).json()
    by_symbol = {ticker["symbol"]: ticker for ticker in listed["tickers"]}
    assert by_symbol["TINY"]["sets"] == ["added"]
    assert by_symbol["TINY"]["status"] == "next_refresh"
    assert by_symbol["BIG"]["sets"] == ["nasdaq"] and "MID" not in by_symbol
    # The screener's own count includes MID, so the list says why it is short.
    assert any("in your screener from the last refresh" in note for note in listed["notes"])
    # Checking a few tickers reads only their rows, and agrees with the whole list.
    checked = client.post(
        "/api/v1/me/nightly-refresh/coverage",
        headers=_headers(key),
        json={"symbols": [*by_symbol, "MID"]},
    ).json()["tickers"]
    assert {t["symbol"]: t["status"] for t in checked} == {
        **{symbol: ticker["status"] for symbol, ticker in by_symbol.items()},
        # Still in the screener until the next refresh, though no longer listed.
        "MID": "in_screener",
    }
    # Nothing here asks a provider.
    assert len(fakes["histories"]) == asked


def test_eodhds_bulk_prices_keep_only_their_latest_day() -> None:
    now = datetime(2026, 12, 4, 0, 30, tzinfo=timezone.utc)
    payload = [
        {"code": "SPY", "exchange_short_name": "US", "date": "2026-12-03", "close": 739.18},
        {"code": "BRK-B", "exchange_short_name": "US", "date": "2026-12-03", "close": 574.46},
        {"code": "OLD", "exchange_short_name": "US", "date": "2026-09-30", "close": 11.57},
        {"code": "ZERO", "exchange_short_name": "US", "date": "2026-12-03", "close": 0},
    ]
    assert screener_metrics.parse_eodhd_bulk(payload, now) == {"spy": 739.18, "brk-b": 574.46}
    assert screener_metrics.parse_eodhd_bulk(payload, now + timedelta(days=7)) == {}


def test_without_tiingo_a_paid_eodhd_or_fmp_plan_prices_every_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EODHD's bulk prices come first; a free plan's refusal passes on to FMP's quotes of
    each exchange (a paid plan's). Written from their documentation."""
    asked: list[str] = []

    async def refused(path: str, params: dict[str, str], api_key: str, client: Any = None) -> Any:
        asked.append(path)
        raise fetcher.ProviderPlanError("Bulk requests are prohibited for free users")

    async def quotes(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        asked.append(f"{path}:{params['exchange']}")
        return [{"symbol": f"{params['exchange']}1", "price": 10.0, "volume": 5}]

    monkeypatch.setattr(screener_metrics, "eodhd_get", refused)
    monkeypatch.setattr(screener_metrics, "fmp_get", quotes)
    use_provider_keys(ProviderKeys(eodhd=SecretStr("e"), fmp=SecretStr("f")))
    try:
        prices = asyncio.run(screener_metrics.fetch_bulk_last_prices())
    finally:
        use_provider_keys(ProviderKeys())

    assert prices == {"nasdaq1": 10.0, "nyse1": 10.0, "amex1": 10.0}
    assert asked == [
        "eod-bulk-last-day/US",
        "batch-exchange-quote:NASDAQ",
        "batch-exchange-quote:NYSE",
        "batch-exchange-quote:AMEX",
    ]
