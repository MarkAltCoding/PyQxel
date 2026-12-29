"""Tests for accounts: authentication, credentials, isolation, limits, and who pays.

Requests here send real PyQxel API keys (the ``real_auth`` fixture). Providers are
faked, so nothing touches the network or spends money.
"""

import asyncio
import json
import re
from collections.abc import Iterator
from datetime import date, datetime, timezone
from typing import Any, cast
from uuid import uuid4

import pandas as pd
import pytest
from anthropic import AsyncAnthropic
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy import types as sa_types
from starlette.websockets import WebSocketDisconnect

from app.api import auth
from app.api.v1.endpoints import backtest, research, stocks
from app.api.v1.endpoints import news as news_route
from app.core.config import Settings, get_settings
from app.core.credentials import PROVIDER_HEADERS, current_provider_keys
from app.data.fetcher import DataFetchError
from app.data.news import NewsNotConfiguredError
from app.data.sec_edgar import FilingFetchError
from app.db.session import get_sessionmaker
from app.db.tables import (
    AppSignInRecord,
    AssistantRequestRecord,
    BillingAccountRecord,
    BillingEntryRecord,
    TwoFactorChallengeRecord,
    TwoFactorFailureRecord,
    TwoFactorRecoveryCodeRecord,
    TwoFactorRecoveryCancelRecord,
    TwoFactorRecoveryRecord,
    Base,
    HoldingRecord,
    IdentityRecord,
    NightlyRefreshRecord,
    ScheduledPicksRecord,
    BackgroundPicksRecord,
    PicksCheckPromptRecord,
    PicksCheckRecord,
    PicksCheckSettingsRecord,
    PicksRecord,
    CheckCredentialsRecord,
    SavedStateRecord,
    StoredHistoryRecord,
    PortfolioAnalysisRecord,
    PortfolioRecord,
    UserRecord,
    UserScreenerRunRecord,
    UserScreenerStockRecord,
    RefreshProgressRecord,
    StagedMetricRecord,
)
from app.db.users import User, create_api_key, delete_user
from app.jobs import users as users_cli
from app.main import app
from app.models.news import CompanyNews
from app.models.research import AnalysisContext, Filing, InvestmentThesis
from app.models.stock import TickerInfo
from tests.conftest import make_user

client = TestClient(app)

pytestmark = pytest.mark.usefixtures("real_auth")


def _key_for(user: User, name: str = "test") -> str:
    """Issue an API key for ``user``."""

    async def issue() -> str:
        async with get_sessionmaker()() as session:
            return (await create_api_key(session, user.id, name)).key

    return asyncio.run(issue())


def _headers(key: str, **provider_keys: str) -> dict[str, str]:
    """Headers with the API key, and provider keys by name, e.g. ``fmp="..."``."""
    return {"Authorization": f"Bearer {key}"} | {
        PROVIDER_HEADERS[name]: value for name, value in provider_keys.items()
    }


@pytest.fixture
def alice(user: User) -> tuple[User, str]:
    """The test account and an API key for it."""
    return user, _key_for(user)


@pytest.fixture
def bob() -> tuple[User, str]:
    """A second account."""
    other = asyncio.run(make_user("bob@example.com"))
    return other, _key_for(other)


# Authentication.


def test_requests_without_a_key_are_refused() -> None:
    response = client.get("/api/v1/me")

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("key", ["pq_not-a-real-key", "Bearer", ""])
def test_unknown_keys_are_refused(key: str) -> None:
    assert client.get("/api/v1/me", headers=_headers(key)).status_code == 401


def test_keys_are_accepted_in_either_header(alice: tuple[User, str]) -> None:
    account, key = alice

    by_bearer = client.get("/api/v1/me", headers=_headers(key))
    by_header = client.get("/api/v1/me", headers={"X-API-Key": key})

    assert by_bearer.status_code == by_header.status_code == 200
    assert by_bearer.json()["email"] == account.email


def test_keys_in_the_url_are_refused_over_http(alice: tuple[User, str]) -> None:
    """Query-string keys end up in logs, so HTTP routes ignore them."""
    _, key = alice

    assert client.get(f"/api/v1/me?api_key={key}").status_code == 401


def test_revoked_keys_stop_working(alice: tuple[User, str]) -> None:
    account, key = alice
    listed = client.get("/api/v1/me/api-keys", headers=_headers(key)).json()

    response = client.delete(f"/api/v1/me/api-keys/{listed[0]['id']}", headers=_headers(key))

    assert response.status_code == 204
    # Typed, so Google's front end does not label it text/html, which the apps would take
    # for a Wi-Fi sign-in page.
    assert response.headers["content-type"].startswith("text/plain")
    assert client.get("/api/v1/me", headers=_headers(key)).status_code == 401


def test_health_and_docs_stay_open() -> None:
    assert client.get("/health").status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_quote_stream_takes_the_key_as_a_subprotocol(alice: tuple[User, str]) -> None:
    """Browsers cannot set WebSocket headers, so the stream takes the key as a
    subprotocol, and accepts ``pyqxel``; never from the URL, which request logs record."""
    _, key = alice

    with client.websocket_connect("/api/v1/ws/quotes", subprotocols=["pyqxel", key]) as socket:
        # Starlette's test client declares the attribute as None, whatever it is set to.
        assert cast(str | None, socket.accepted_subprotocol) == "pyqxel"
        socket.send_text("not json")
        assert socket.receive_json()["type"] == "error"

    for url in ("/api/v1/ws/quotes", f"/api/v1/ws/quotes?api_key={key}"):
        with pytest.raises(WebSocketDisconnect) as refused:
            with client.websocket_connect(url) as socket:
                socket.receive_json()
        assert refused.value.code == 1008


def test_requests_beyond_the_rate_limit_are_refused(
    monkeypatch: pytest.MonkeyPatch, alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    """Each user has their own budget of requests per minute."""
    monkeypatch.setattr(auth, "get_settings", lambda: Settings(rate_limit_per_minute=2))
    _, alice_key = alice
    _, bob_key = bob

    statuses = [client.get("/api/v1/me", headers=_headers(alice_key)).status_code for _ in range(3)]
    other = client.get("/api/v1/me", headers=_headers(bob_key))

    assert statuses == [200, 200, 429]
    assert other.status_code == 200


# Provider keys, which travel with each request and are never stored.


def test_provider_keys_sent_with_a_request_are_reported_but_never_echoed(
    alice: tuple[User, str],
) -> None:
    _, key = alice

    body = client.get(
        "/api/v1/me",
        headers=_headers(key, anthropic="sk-ant-new-secret-1234", fmp="fmp-secret-5678"),
    ).json()

    assert body["anthropic"] == {"configured": True, "hint": "…1234"}
    assert body["fmp"] == {"configured": True, "hint": "…5678"}
    assert body["finnhub"] == {"configured": False, "hint": None}
    assert "secret" not in json.dumps(body)


def test_provider_keys_are_never_stored(alice: tuple[User, str]) -> None:
    """Nothing about a sent key reaches the database, and the next request without it
    has none."""
    account, key = alice
    client.get("/api/v1/me", headers=_headers(key, fmp="fmp-secret-5678"))

    async def every_row() -> str:
        async with get_sessionmaker()() as session:
            rows = []
            for table in Base.metadata.sorted_tables:
                rows += [tuple(row) for row in (await session.execute(select(table))).all()]
            return repr(rows)

    later = client.get("/api/v1/me", headers=_headers(key)).json()

    assert "fmp-secret" not in asyncio.run(every_row())
    assert later["fmp"] == {"configured": False, "hint": None}
    assert not any("key" in column.name for column in UserRecord.__table__.columns)


def test_keys_can_no_longer_be_stored(alice: tuple[User, str]) -> None:
    _, key = alice

    response = client.put(
        "/api/v1/me/credentials", headers=_headers(key), json={"fmp_api_key": "fmp-1234567"}
    )

    assert response.status_code in (404, 405)


@pytest.mark.parametrize("value", ["", "   ", "short", "x" * 513, "bad\nkey-1234567"])
def test_implausible_keys_are_ignored(alice: tuple[User, str], value: str) -> None:
    _, key = alice

    body = client.get("/api/v1/me", headers=_headers(key, finnhub=value)).json()

    assert body["finnhub"] == {"configured": False, "hint": None}


def test_market_data_is_fetched_with_the_requests_own_keys(
    monkeypatch: pytest.MonkeyPatch, alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    """Each request is served with the keys it carries: Bob sends none, so he gets none."""
    _, alice_key = alice
    _, bob_key = bob
    seen: list[tuple[str | None, ...]] = []

    async def fake_info(symbol: str) -> TickerInfo:
        keys = current_provider_keys()
        seen.append(
            tuple(
                None if secret is None else secret.get_secret_value()
                for secret in (keys.fmp, keys.alpha_vantage, keys.finnhub)
            )
        )
        return TickerInfo(symbol=symbol, source="fmp")

    monkeypatch.setattr(stocks, "fetch_ticker_info", fake_info)
    sent = {"fmp": "fmp-alice-1", "alpha_vantage": "av-alice-98", "finnhub": "fh-alice-43"}
    client.get("/api/v1/stocks/AAPL", headers=_headers(alice_key, **sent))
    client.get("/api/v1/stocks/AAPL", headers=_headers(bob_key))

    assert seen == [("fmp-alice-1", "av-alice-98", "fh-alice-43"), (None, None, None)]


def test_finnhub_key_reaches_the_news_fetcher_for_its_request_only(
    monkeypatch: pytest.MonkeyPatch, alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    (_, alice_key), (_, bob_key) = alice, bob
    seen: list[str | None] = []

    async def fake_news(symbol: str) -> CompanyNews:
        sent = current_provider_keys().finnhub
        seen.append(None if sent is None else sent.get_secret_value())
        if sent is None:
            raise NewsNotConfiguredError("No Finnhub key.")
        today = date.today()
        return CompanyNews(
            symbol=symbol,
            start=today,
            end=today,
            articles=[],
            fetched_at=datetime.now(timezone.utc),
        )

    monkeypatch.setattr(news_route, "fetch_company_news", fake_news)
    mine = client.get(
        "/api/v1/stocks/AAPL/news", headers=_headers(alice_key, finnhub="fh-secret-4321")
    )
    theirs = client.get("/api/v1/stocks/AAPL/news", headers=_headers(bob_key))

    assert (mine.status_code, theirs.status_code) == (200, 403)
    assert seen == ["fh-secret-4321", None]


# Isolation of stored results.


def _flat_history(monkeypatch: pytest.MonkeyPatch) -> None:
    index = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=300)
    frame = pd.DataFrame(
        {"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": [100.0 + i for i in range(300)],
         "Volume": 1},
        index=index,
    )  # fmt: skip

    async def fake_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        return frame

    monkeypatch.setattr(backtest, "fetch_price_history", fake_history)


def test_users_see_only_their_own_backtests(
    monkeypatch: pytest.MonkeyPatch, alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    _flat_history(monkeypatch)
    _, alice_key = alice
    _, bob_key = bob
    body = {"strategy": {"type": "buy_and_hold"}, "period": "2y", "attribution": None}
    saved = client.post("/api/v1/stocks/SPY/backtest", headers=_headers(alice_key), json=body)
    backtest_id = saved.json()["id"]

    assert client.get("/api/v1/backtests", headers=_headers(alice_key)).json()["total"] == 1
    assert client.get("/api/v1/backtests", headers=_headers(bob_key)).json()["total"] == 0
    assert (
        client.get(f"/api/v1/backtests/{backtest_id}", headers=_headers(bob_key)).status_code == 404
    )
    assert (
        client.delete(f"/api/v1/backtests/{backtest_id}", headers=_headers(bob_key)).status_code
        == 404
    )
    assert (
        client.get(f"/api/v1/backtests/{backtest_id}", headers=_headers(alice_key)).status_code
        == 200
    )


# AI analyses: who pays, and the limits users set.

THESIS = InvestmentThesis(
    headline="Steady.",
    stance="neutral",
    conviction="low",
    summary="Flat.",
    supporting_points=[],
    counterpoints=[],
    what_would_change_the_view=[],
    data_limitations=[],
)


@pytest.fixture
def analysis_calls(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Fake every data source and Claude; yield the Anthropic key each report billed."""
    billed: list[str] = []
    index = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=300)
    frame = pd.DataFrame(
        {"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": [100.0 + i % 7 for i in range(300)],
         "Volume": 1},
        index=index,
    )  # fmt: skip

    async def fake_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
        return frame

    async def fake_info(symbol: str) -> TickerInfo:
        return TickerInfo(symbol=symbol, source="fmp")

    async def no_factors(*args: Any) -> Any:
        raise DataFetchError("offline")

    async def no_financials(*args: Any) -> Any:
        raise FilingFetchError("offline")

    async def fake_write(
        context: AnalysisContext, kind: str, filings: list[Filing], *, client: AsyncAnthropic
    ) -> tuple[InvestmentThesis, str]:
        billed.append(str(client.api_key))
        return THESIS, "claude-opus-5-5"

    monkeypatch.setattr(research, "fetch_price_history", fake_history)
    monkeypatch.setattr(research, "fetch_ticker_info", fake_info)
    monkeypatch.setattr(research, "fetch_factors", no_factors)
    monkeypatch.setattr(research, "fetch_financials_filled", no_financials)
    monkeypatch.setattr(research, "write_analysis", fake_write)
    yield billed


ANALYSIS = {"kind": "thesis", "include_filings": False}


def test_analyses_are_billed_to_the_requesters_key_and_not_shared(
    analysis_calls: list[str], alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    """Bob's identical request is written on his own key; Alice's report is not reused."""
    _, alice_key = alice
    _, bob_key = bob

    alice_headers = _headers(alice_key, anthropic="sk-ant-alice-key")
    bob_headers = _headers(bob_key, anthropic="sk-ant-bob-key")
    first = client.post("/api/v1/stocks/AAPL/analysis", headers=alice_headers, json=ANALYSIS)
    again = client.post("/api/v1/stocks/AAPL/analysis", headers=alice_headers, json=ANALYSIS)
    other = client.post("/api/v1/stocks/AAPL/analysis", headers=bob_headers, json=ANALYSIS)

    assert [r.status_code for r in (first, again, other)] == [200, 200, 200]
    assert again.json()["cached"] is True
    assert other.json()["cached"] is False
    assert analysis_calls[1] == "sk-ant-bob-key"
    assert len(analysis_calls) == 2
    assert client.get("/api/v1/analyses", headers=_headers(bob_key)).json()["total"] == 1
    # One account cannot delete another's report.
    alice_report = first.json()["id"]
    gone = client.delete(f"/api/v1/analyses/{alice_report}", headers=_headers(bob_key))
    assert gone.status_code == 404
    assert client.get("/api/v1/analyses", headers=_headers(alice_key)).json()["total"] == 1


def test_analyses_need_the_users_own_anthropic_key(
    analysis_calls: list[str], alice: tuple[User, str]
) -> None:
    """Without a key in the request nothing is fetched or billed, and no server key is used."""
    _, key = alice

    response = client.post("/api/v1/stocks/AAPL/analysis", headers=_headers(key), json=ANALYSIS)

    assert response.status_code == 403
    assert "X-Anthropic-Key" in response.json()["detail"]
    assert analysis_calls == []


def test_analyses_stop_at_the_users_own_limits(
    analysis_calls: list[str], alice: tuple[User, str]
) -> None:
    """Reused reports are free and do not count; new ones stop at the cap."""
    _, key = alice
    limits = client.put(
        "/api/v1/me/limits",
        headers=_headers(key),
        json={"ai_requests_per_hour": 1, "ai_requests_per_day": None},
    )
    assert limits.json()["limits"] == {"ai_requests_per_hour": 1, "ai_requests_per_day": None}

    headers = _headers(key, anthropic="sk-ant-alice-key")
    first = client.post("/api/v1/stocks/AAPL/analysis", headers=headers, json=ANALYSIS)
    reused = client.post("/api/v1/stocks/AAPL/analysis", headers=headers, json=ANALYSIS)
    over = client.post("/api/v1/stocks/MSFT/analysis", headers=headers, json=ANALYSIS)

    assert (first.status_code, reused.status_code) == (200, 200)
    assert over.status_code == 429
    assert over.headers["Retry-After"] == "3600"
    assert len(analysis_calls) == 1
    usage = client.get("/api/v1/me", headers=_headers(key)).json()["usage"]
    assert usage == {"last_hour": 1, "last_day": 1}


# API keys and the command line.


def test_api_keys_are_shown_once_and_listed_without_the_key(alice: tuple[User, str]) -> None:
    _, key = alice

    created = client.post("/api/v1/me/api-keys", headers=_headers(key), json={"name": "phone"})
    listed = client.get("/api/v1/me/api-keys", headers=_headers(key)).json()

    assert created.status_code == 201
    new_key = created.json()["key"]
    assert new_key.startswith("pq_")
    assert [item["name"] for item in listed] == ["test", "phone"]
    assert all("key" not in item for item in listed)
    assert client.get("/api/v1/me", headers=_headers(new_key)).status_code == 200


def test_other_users_keys_cannot_be_revoked(alice: tuple[User, str], bob: tuple[User, str]) -> None:
    _, alice_key = alice
    bob_account, bob_key = bob
    bob_keys = client.get("/api/v1/me/api-keys", headers=_headers(bob_key)).json()

    response = client.delete(
        f"/api/v1/me/api-keys/{bob_keys[0]['id']}", headers=_headers(alice_key)
    )

    assert response.status_code == 404
    assert client.get("/api/v1/me", headers=_headers(bob_key)).status_code == 200


def test_command_line_creates_accounts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def keep_open() -> None:
        """Leave the test's in-memory database open."""

    monkeypatch.setattr(users_cli, "close_database", keep_open)
    monkeypatch.setattr("sys.argv", ["users", "create", "Owner@Example.com", "--claim-unowned"])

    users_cli.main()

    output = capsys.readouterr().out
    key = output.split("API key (shown once): ")[1].strip()
    me = client.get("/api/v1/me", headers=_headers(key)).json()
    assert me["email"] == "owner@example.com"
    assert "Claimed unowned results" in output


def test_command_line_refuses_a_taken_email(monkeypatch: pytest.MonkeyPatch, user: User) -> None:
    monkeypatch.setattr("sys.argv", ["users", "create", user.email])

    with pytest.raises(SystemExit, match="already uses"):
        users_cli.main()


USER_TABLES: list[Any] = sorted(
    (mapper.class_ for mapper in Base.registry.mappers if "user_id" in mapper.columns),
    key=lambda table: table.__tablename__,
)
"""Every table holding rows that belong to an account: any with a ``user_id`` column, so
a new one cannot be forgotten."""


def _give_data(user: User) -> None:
    """Give ``user`` a sign-in identity, a sign-in waiting for the app, a holding, a
    portfolio review, a list of Claude's picks, a saved value, an assistant answer, and a
    nightly refresh with a run and a stock,
    beside the rows tests make."""

    async def add() -> None:
        async with get_sessionmaker()() as session:
            session.add(
                IdentityRecord(
                    id=f"identity-{user.id}",
                    user_id=user.id,
                    provider="github",
                    subject=user.id,
                    email=user.email,
                    created_at=pd.Timestamp.now(tz="UTC").to_pydatetime(),
                )
            )
            session.add(
                HoldingRecord(user_id=user.id, portfolio=2, symbol="SPY", shares=10.0, position=0)
            )
            session.add(PortfolioRecord(user_id=user.id, portfolio=2, name="Retirement"))
            now = pd.Timestamp.now(tz="UTC").to_pydatetime()
            session.add(
                PortfolioAnalysisRecord(
                    id=f"review-{user.id}",
                    user_id=user.id,
                    created_at=now,
                    period="1y",
                    holdings_key="k",
                    requested_model="m",
                    effort="medium",
                    model="m",
                    headline="h",
                    result={},
                )
            )
            session.add(
                AssistantRequestRecord(
                    id=f"answer-{user.id}", user_id=user.id, created_at=now, model="m"
                )
            )
            session.add(
                PicksRecord(
                    id=f"picks-{user.id}",
                    user_id=user.id,
                    created_at=now,
                    request_key="k",
                    requested_model="m",
                    effort="medium",
                    model="m",
                    horizon="1 year",
                    headline="h",
                    symbols=["SPY"],
                    result={},
                )
            )
            session.add(
                PicksCheckSettingsRecord(
                    picks_id=f"picks-{user.id}",
                    user_id=user.id,
                    automatic=True,
                    ends_on=now.date(),
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                PicksCheckRecord(
                    id=f"check-{user.id}",
                    picks_id=f"picks-{user.id}",
                    user_id=user.id,
                    created_at=now,
                    market_day=now.date(),
                    kind="automatic",
                    flags=[],
                    advice=[],
                    buys=[],
                )
            )
            session.add(
                PicksCheckPromptRecord(
                    id=f"check-prompt-{user.id}",
                    picks_id=f"picks-{user.id}",
                    user_id=user.id,
                    day=now.date(),
                    created_at=now,
                    context={},
                )
            )
            session.add(
                CheckCredentialsRecord(
                    user_id=user.id,
                    credentials="encrypted",
                    providers=["finnhub"],
                    created_at=now,
                    keys_updated_at=now,
                )
            )
            session.add(
                SavedStateRecord(user_id=user.id, key="pyqxel.screen", value="{}", updated_at=now)
            )
            session.add(
                NightlyRefreshRecord(
                    user_id=user.id,
                    refresh_time="19:00",
                    time_zone="America/New_York",
                    credentials="encrypted",
                    providers=["finnhub"],
                    created_at=now,
                    keys_updated_at=now,
                )
            )
            session.add(
                ScheduledPicksRecord(
                    user_id=user.id,
                    time_zone="America/New_York",
                    credentials="encrypted",
                    providers=["anthropic", "finnhub"],
                    weekly={"weekday": 6, "time": "09:00"},
                    request={},
                    created_at=now,
                    keys_updated_at=now,
                )
            )
            session.add(
                BackgroundPicksRecord(
                    user_id=user.id, request={}, credentials="encrypted", created_at=now
                )
            )
            session.add(
                UserScreenerRunRecord(
                    id=f"run-{user.id}", user_id=user.id, started_at=now, status="succeeded"
                )
            )
            session.add(
                RefreshProgressRecord(
                    run_id=f"run-{user.id}",
                    user_id=user.id,
                    stage="stocks",
                    remaining=["SPY"],
                    bursts=1,
                    burst_seconds=1.0,
                    started_at=now,
                    updated_at=now,
                )
            )
            session.add(
                StagedMetricRecord(
                    run_id=f"run-{user.id}",
                    symbol="AAPL",
                    user_id=user.id,
                    kind="stock",
                    metrics={"market_cap": 1e12},
                )
            )
            session.add(
                StoredHistoryRecord(
                    user_id=user.id,
                    provider="tiingo",
                    symbol="MU",
                    requested_from=now.date(),
                    first_day=now.date(),
                    last_day=now.date(),
                    bars=1,
                    fetched_at=now,
                    read_at=now,
                    data=b"x",
                )
            )
            session.add(
                AppSignInRecord(
                    code_hash=f"code-{user.id}",
                    user_id=user.id,
                    provider="github",
                    challenge="c",
                    destination="/",
                    expires_at=now,
                )
            )
            session.add(
                UserScreenerStockRecord(
                    user_id=user.id,
                    symbol="AAPL",
                    name="Apple Inc.",
                    exchange="Nasdaq",
                    cik=320193,
                    market_cap_source="provider",
                    market_cap_rank=1,
                    price=200.0,
                    market_cap=3e12,
                    avg_dollar_volume=1e10,
                )
            )
            session.add(
                BillingAccountRecord(
                    user_id=user.id,
                    stripe_customer_id=f"cus_{user.id}",
                    credit_micros=1_000_000,
                    subscription_cancels=False,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                BillingEntryRecord(
                    id=f"entry-{user.id}",
                    user_id=user.id,
                    kind="top_up",
                    credit_micros=1_000_000,
                    subscription_micros=0,
                    created_at=now,
                )
            )
            session.add(
                TwoFactorRecoveryCodeRecord(
                    code_hash=f"recovery-{user.id}", user_id=user.id, created_at=now
                )
            )
            session.add(
                TwoFactorChallengeRecord(
                    token_hash=f"challenge-{user.id}",
                    user_id=user.id,
                    signed_in_with="email",
                    key_name="Email sign-in",
                    destination="/",
                    attempts=0,
                    created_at=now,
                    expires_at=now,
                )
            )
            session.add(TwoFactorFailureRecord(user_id=user.id, failed_at=now))
            session.add(
                TwoFactorRecoveryRecord(
                    token_hash=f"recovery-link-{user.id}",
                    cancel_hash=f"recovery-cancel-{user.id}",
                    user_id=user.id,
                    created_at=now,
                    ready_at=now,
                    expires_at=now,
                )
            )
            session.add(
                TwoFactorRecoveryCancelRecord(
                    cancel_hash=f"recovery-cancel-{user.id}", user_id=user.id, expires_at=now
                )
            )
            await session.commit()

    asyncio.run(add())


def _rows_of(user: User) -> dict[str, int]:
    """How many rows each account table holds for ``user``, and whether the account exists."""

    async def count() -> dict[str, int]:
        async with get_sessionmaker()() as session:
            counts = {
                table.__tablename__: len(
                    (await session.scalars(select(table).where(table.user_id == user.id))).all()
                )
                for table in USER_TABLES
            }
            counts["users"] = 0 if await session.get(UserRecord, user.id) is None else 1
            return counts

    return asyncio.run(count())


def test_deleting_an_account_removes_everything_it_holds(
    monkeypatch: pytest.MonkeyPatch, alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    """``DELETE /me`` removes the account and all its rows; other accounts are untouched."""
    _flat_history(monkeypatch)
    alice_user, alice_key = alice
    bob_user, bob_key = bob
    body = {"strategy": {"type": "buy_and_hold"}, "period": "2y", "attribution": None}
    for key in (alice_key, bob_key):
        saved = client.post("/api/v1/stocks/SPY/backtest", headers=_headers(key), json=body)
        assert saved.status_code == 200
    _give_data(alice_user)
    _give_data(bob_user)
    second_key = _key_for(alice_user, "laptop")
    assert _rows_of(alice_user)["backtests"] == 1

    response = client.delete("/api/v1/me", headers=_headers(alice_key))

    assert response.status_code == 204
    assert set(_rows_of(alice_user).values()) == {0}
    for key in (alice_key, second_key):
        assert client.get("/api/v1/me", headers=_headers(key)).status_code == 401
    assert client.get("/api/v1/me", headers=_headers(bob_key)).status_code == 200
    assert _rows_of(bob_user) | {"api_keys": 1} == {
        "api_keys": 1,
        "app_sign_ins": 1,
        "identities": 1,
        "portfolio_holdings": 1,
        "portfolios": 1,
        "backtests": 1,
        "analyses": 0,
        "portfolio_analyses": 1,
        "claude_picks": 1,
        "picks_check_settings": 1,
        "picks_checks": 1,
        "picks_check_prompts": 1,
        "check_credentials": 1,
        "saved_state": 1,
        "assistant_requests": 1,
        "simulations": 0,
        "nightly_refreshes": 1,
        "scheduled_picks": 1,
        "background_picks": 1,
        "user_screener_runs": 1,
        "user_screener_run_progress": 1,
        "user_screener_staged_metrics": 1,
        "user_screener_stocks": 1,
        "stored_price_history": 1,
        "billing_accounts": 1,
        "billing_entries": 1,
        "two_factor_challenges": 1,
        "two_factor_failures": 1,
        "two_factor_recovery_codes": 1,
        "two_factor_recoveries": 1,
        "two_factor_recovery_cancels": 1,
        "users": 1,
    }


def test_deleting_an_account_needs_its_key() -> None:
    assert client.delete("/api/v1/me").status_code == 401


def test_command_line_deletes_an_account(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], alice: tuple[User, str]
) -> None:
    """``delete`` asks before deleting, and ``--yes`` skips asking."""
    user, key = alice
    _give_data(user)

    async def keep_open() -> None:
        """Leave the test's in-memory database open."""

    monkeypatch.setattr(users_cli, "close_database", keep_open)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    monkeypatch.setattr("sys.argv", ["users", "delete", user.email])
    with pytest.raises(SystemExit, match="Nothing was deleted"):
        users_cli.main()
    assert _rows_of(user)["users"] == 1

    monkeypatch.setattr("sys.argv", ["users", "delete", user.email, "--yes"])
    users_cli.main()

    assert f"Deleted account {user.email}" in capsys.readouterr().out
    assert set(_rows_of(user).values()) == {0}
    assert client.get("/api/v1/me", headers=_headers(key)).status_code == 401


def test_command_line_delete_refuses_an_unknown_email(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["users", "delete", "nobody@example.com", "--yes"])

    with pytest.raises(SystemExit, match="No account uses"):
        users_cli.main()


# Admin settings.


def test_released_apps_can_still_send_and_read_the_yfinance_switch(
    monkeypatch: pytest.MonkeyPatch, alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    """yfinance is gone, but released apps' admin cards still send ``yfinance_fallback``
    and read its fields: the switch is accepted and ignored, and every field says off."""
    monkeypatch.setattr(get_settings(), "admin_email", "tester@example.com")
    _, alice_key = alice
    _, bob_key = bob

    refused = client.put(
        "/api/v1/me/admin", headers=_headers(bob_key), json={"yfinance_fallback": True}
    )
    accepted = client.put(
        "/api/v1/me/admin", headers=_headers(alice_key), json={"yfinance_fallback": True}
    )

    assert refused.status_code in (404, 405)
    assert accepted.status_code == 200
    account = accepted.json()
    assert account["admin"]["yfinance_fallback"] is False
    assert account["admin"]["yfinance_fallback_from_server"] is False
    assert account["market_data_fallback"] is False
    bob_account = client.get("/api/v1/me", headers=_headers(bob_key)).json()
    assert bob_account["market_data_fallback"] is False and "admin" not in bob_account


def test_admin_email_is_matched_ignoring_case_and_spaces() -> None:
    assert Settings(admin_email="  Mark@Example.COM ").admin_email == "mark@example.com"
    assert Settings(admin_email=" ").admin_email is None


def _answer(response: Any) -> tuple[int, str, dict[str, str]]:
    """What a response tells the caller, without headers that differ between any two."""
    headers = {k: v for k, v in response.headers.items() if k not in ("date", "x-request-id")}
    return response.status_code, response.text, headers


@pytest.mark.parametrize("method", ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_admin_settings_look_missing_to_everyone_but_the_admin(
    monkeypatch: pytest.MonkeyPatch, method: str, alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    """No key, a wrong key, another account's key, or the admin's with a method other
    than PUT: each gets exactly what a path that does not exist gets."""
    monkeypatch.setattr(get_settings(), "admin_email", "tester@example.com")
    _, alice_key = alice
    _, bob_key = bob
    callers = [{}, _headers("pq_unknown"), _headers(bob_key)]
    if method != "PUT":
        callers.append(_headers(alice_key))
    body = {"yfinance_fallback": True}

    for headers in callers:
        admin = client.request(method, "/api/v1/me/admin", headers=headers, json=body)
        missing = client.request(method, "/api/v1/me/missing", headers=headers, json=body)
        assert _answer(admin) == _answer(missing), headers


def test_the_api_schema_does_not_mention_admin_settings() -> None:
    schema = client.get("/openapi.json").text.lower()

    assert "admin" not in schema


def test_the_admin_can_turn_off_sources_a_paid_product_may_not_use_for_everyone(
    monkeypatch: pytest.MonkeyPatch, alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    from app.data.factors import fetch_factors
    from app.data.fetcher import SourceTurnedOffError

    monkeypatch.setattr(get_settings(), "admin_email", "tester@example.com")
    _, alice_key = alice
    _, bob_key = bob

    before = client.get("/api/v1/me", headers=_headers(alice_key)).json()
    refused = client.put(
        "/api/v1/me/admin", headers=_headers(bob_key), json={"restricted_sources": False}
    )
    turned_off = client.put(
        "/api/v1/me/admin", headers=_headers(alice_key), json={"restricted_sources": False}
    ).json()

    assert before["admin"]["restricted_sources"] is True
    assert any("Ken French" in use for use in before["admin"]["restricted_source_uses"])
    assert refused.status_code in (404, 405)
    assert turned_off["admin"]["restricted_sources"] is False
    # Every account's requests stop using the source, not just the admin's.
    with pytest.raises(SourceTurnedOffError):
        asyncio.run(fetch_factors("ff3"))
    from app.api.v1.endpoints.stocks import upstream_error

    try:
        asyncio.run(fetch_factors("ff3"))
    except SourceTurnedOffError as exc:
        error = upstream_error(exc)
    assert error.status_code == 503 and "Ken French" in str(error.detail)


def test_the_admin_can_keep_those_sources_for_their_own_requests_alone(
    monkeypatch: pytest.MonkeyPatch, alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    from app.core.credentials import current_provider_keys
    from app.data import factors as factor_data
    from app.db.app_settings import restricted_sources_allowed

    monkeypatch.setattr(get_settings(), "admin_email", "tester@example.com")
    _, alice_key = alice
    _, bob_key = bob
    client.put("/api/v1/me/admin", headers=_headers(alice_key), json={"restricted_sources": False})
    mine = client.put(
        "/api/v1/me/admin", headers=_headers(alice_key), json={"own_restricted_sources": True}
    ).json()
    refused = client.put(
        "/api/v1/me/admin", headers=_headers(bob_key), json={"own_restricted_sources": True}
    )

    assert mine["admin"]["own_restricted_sources"] is True
    assert mine["admin"]["restricted_sources"] is False
    assert refused.status_code in (404, 405)

    from app.api.auth import uses_restricted_sources
    from app.core.credentials import ProviderKeys, use_provider_keys
    from app.data.fetcher import SourceTurnedOffError
    from app.db.users import get_user

    async def reached(name: str, client: object = None) -> None:
        raise RuntimeError("the library was asked")

    monkeypatch.setattr(factor_data, "fetch_factor_file", reached)

    async def ask(user_id: str) -> str:
        async with get_sessionmaker()() as session:
            user = await get_user(session, user_id)
        assert user is not None
        use_provider_keys(ProviderKeys(restricted_sources=uses_restricted_sources(user)))
        try:
            await factor_data.fetch_factors("ff3")
        except SourceTurnedOffError:
            return "turned off"
        except RuntimeError as exc:
            return str(exc)
        finally:
            use_provider_keys(ProviderKeys())
        return "fetched"

    assert asyncio.run(ask(alice[0].id)) == "the library was asked"
    assert asyncio.run(ask(bob[0].id)) == "turned off"
    assert current_provider_keys().restricted_sources is False
    assert asyncio.run(restricted_sources_allowed()) is False


def test_the_admin_can_turn_the_etf_estimates_of_style_factors_off_for_everyone(
    monkeypatch: pytest.MonkeyPatch, alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    from app.db.app_settings import style_factors_allowed

    monkeypatch.setattr(get_settings(), "admin_email", "tester@example.com")
    _, alice_key = alice
    _, bob_key = bob

    turned_off = client.put(
        "/api/v1/me/admin", headers=_headers(alice_key), json={"style_factors": False}
    ).json()

    assert turned_off["admin"]["style_factors"] is False
    assert asyncio.run(style_factors_allowed()) is False
    # While Ken French's library is used, every account still has every factor.
    assert client.get("/api/v1/me", headers=_headers(bob_key)).json()["style_factors"] is True
    client.put("/api/v1/me/admin", headers=_headers(alice_key), json={"restricted_sources": False})
    assert client.get("/api/v1/me", headers=_headers(bob_key)).json()["style_factors"] is False
    # The admin's own switch for restricted sources keeps Ken French's, and so every factor.
    mine = client.put(
        "/api/v1/me/admin", headers=_headers(alice_key), json={"own_restricted_sources": True}
    ).json()
    assert mine["style_factors"] is True


def test_deleting_an_account_reaches_every_table_that_holds_its_rows(
    isolated_storage: None,
) -> None:
    """Every table with a ``user_id`` column is cleared when its account is deleted, so a
    table added later cannot keep a deleted account's data."""
    holding = {table.name for table in Base.metadata.tables.values() if "user_id" in table.c}
    deleted: set[str] = set()

    def seen(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        words = statement.split()
        if words[:2] == ["DELETE", "FROM"]:
            deleted.add(words[2].strip('"'))

    async def delete() -> None:
        account = await make_user("leaving@example.com")
        sessionmaker = get_sessionmaker()
        engine = sessionmaker.kw["bind"].sync_engine
        event.listen(engine, "before_cursor_execute", seen)
        try:
            async with sessionmaker() as session:
                assert await delete_user(session, account.id)
        finally:
            event.remove(engine, "before_cursor_execute", seen)

    asyncio.run(delete())
    assert holding - deleted == set()
    assert "users" in deleted


def _filled_row(table: Any, **fixed: Any) -> dict[str, Any]:
    """Values for every column of ``table`` that must have one, plain stand-ins unless
    ``fixed`` gives them."""
    stand_ins: dict[type, Any] = {
        sa_types.String: "x",
        sa_types.Text: "x",
        sa_types.Integer: 0,
        sa_types.Float: 0.0,
        sa_types.Numeric: 0,
        sa_types.Boolean: False,
        sa_types.DateTime: datetime(2026, 12, 1, tzinfo=timezone.utc),
        sa_types.Date: date(2026, 12, 1),
        sa_types.JSON: {},
        sa_types.LargeBinary: b"",
    }
    row: dict[str, Any] = {}
    for column in table.columns:
        if column.name in fixed:
            row[column.name] = fixed[column.name]
        elif not column.nullable and column.default is None and column.server_default is None:
            row[column.name] = next(
                value for kind, value in stand_ins.items() if isinstance(column.type, kind)
            )
    return row


def test_no_route_reads_or_changes_another_accounts_rows_by_id(
    alice: tuple[User, str], bob: tuple[User, str]
) -> None:
    """Alice has a row of each kind a route finds by id, all under one id. Bob, calling
    every such route with that id, is answered with an error each time, and every one of
    Alice's rows is still there, unchanged."""
    owner, _ = alice
    _, bob_key = bob
    shared = str(uuid4())
    tables = [
        "analyses",
        "backtests",
        "simulations",
        "portfolio_analyses",
        "claude_picks",
        "picks_checks",
        "picks_check_prompts",
        "api_keys",
        "identities",
    ]

    async def insert() -> None:
        async with get_sessionmaker()() as session:
            for name in tables:
                table = Base.metadata.tables[name]
                fixed: dict[str, Any] = {"id": shared, "user_id": owner.id}
                if "picks_id" in table.c:
                    fixed["picks_id"] = shared
                await session.execute(table.insert().values(**_filled_row(table, **fixed)))
            await session.commit()

    async def rows() -> dict[str, list[Any]]:
        async with get_sessionmaker()() as session:
            return {
                name: [
                    tuple(row)
                    for row in await session.execute(
                        select(Base.metadata.tables[name]).where(
                            Base.metadata.tables[name].c.id == shared
                        )
                    )
                ]
                for name in tables
            }

    asyncio.run(insert())
    before = asyncio.run(rows())
    assert all(len(found) == 1 for found in before.values())

    called = 0
    for path, operations in app.openapi()["paths"].items():
        if not re.search(r"\{\w*id\}", path):
            continue
        url = re.sub(r"\{\w+\}", shared, path)
        for method in operations:
            response = client.request(method.upper(), url, headers=_headers(bob_key), json={})
            called += 1
            assert response.status_code >= 400, f"{method.upper()} {path}: {response.status_code}"
            assert shared not in response.text or "detail" in response.json(), path
    assert called >= 15
    assert asyncio.run(rows()) == before
