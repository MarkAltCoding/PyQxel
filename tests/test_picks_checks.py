"""Automatic checks on runs of Claude's Picks: what they flag, when they run, the keys they
run on, the switch on each run, and the evening's email.

Prices, news, earnings dates, and EDGAR are faked on the checks job's module.
"""

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.db import checks as storage
from app.db.session import get_sessionmaker
from app.db.tables import CheckCredentialsRecord, PicksCheckRecord, PicksCheckSettingsRecord
from app.db.users import User, delete_user
from app.jobs import checks as job
from app.main import app
from app.models.alternative import SecFiling
from app.models.checks import CheckFlag
from app.models.news import CompanyNews, NewsArticle
from app.models.picks import PickPerformance
from app.models.signals import EarningsDate
from app.stats import checks as rules
from tests.test_nightly_refresh import (  # noqa: F401 (encryption is a fixture)
    FINNHUB,
    TIINGO,
    _headers,
    _key_for,
    encryption,
)
from tests.test_picks import PICKS, screener  # noqa: F401

client = TestClient(app)

UTC = timezone.utc


# What a check flags.


def test_the_evening_reads_the_latest_session_whose_prices_are_ready() -> None:
    # Tuesday, Dec 8, 2026: 5 p.m. New York is before prices are ready, 7 p.m. after.
    assert rules.check_day(datetime(2026, 12, 8, 22, tzinfo=UTC)) == date(2026, 12, 7)
    assert rules.check_day(datetime(2026, 12, 9, 0, tzinfo=UTC)) == date(2026, 12, 8)
    # Saturday and Christmas Day read the last session before.
    assert rules.check_day(datetime(2026, 12, 12, 23, tzinfo=UTC)) == date(2026, 12, 11)
    assert rules.check_day(datetime(2026, 12, 26, 0, tzinfo=UTC)) == date(2026, 12, 24)


def _performance(symbol: str, **fields: Any) -> PickPerformance:
    return PickPerformance.model_validate(
        {"symbol": symbol, "weight": 0.5, "status": "held"} | fields
    )


def test_an_exit_is_flagged_once_on_the_day_it_was_reached() -> None:
    picks = [
        _performance("BIG", status="sold", sold_on="2026-12-08", sold_by="stop_loss"),
        _performance("CHEAP", status="sold", sold_on="2026-12-03", sold_by="take_profit"),
        _performance("STEADY"),
    ]

    flags = rules.exit_flags(picks, date(2026, 12, 7), date(2026, 12, 8))

    assert [(f.symbol, f.kind) for f in flags] == [("BIG", "stop_loss")]
    assert flags[0].title == "Reached its stop-loss on Tue, Dec 8"


def test_events_are_flagged_within_their_windows() -> None:
    today, last = date(2026, 12, 8), date(2026, 12, 31)
    soon = rules.earnings_flag(
        "BIG", EarningsDate(date=date(2026, 12, 10), hour="amc"), today, last
    )
    assert soon is not None and soon.title == "Reports earnings Thu, Dec 10, after the close"
    far = EarningsDate(date=date(2026, 12, 20))
    assert rules.earnings_flag("BIG", far, today, last) is None, "more than a week off"
    after_run = EarningsDate(date=date(2026, 12, 11))
    assert rules.earnings_flag("BIG", after_run, today, date(2026, 12, 10)) is None

    filings = [
        SecFiling(
            form="8-K",
            filed=date(2026, 12, 8),
            url="https://sec.example/1",
            items=["Results of operations"],
        ),
        SecFiling(form="4", filed=date(2026, 12, 8), url="https://sec.example/2"),
        SecFiling(form="10-Q", filed=date(2026, 11, 1), url="https://sec.example/3"),
    ]
    flagged = rules.filing_flags("BIG", filings, date(2026, 12, 7))
    assert [f.title for f in flagged] == ["Filed an 8-K with the SEC on Tue, Dec 8"]
    assert flagged[0].detail == "Results of operations"

    since = datetime(2026, 12, 7, 23, tzinfo=UTC)
    articles = [
        NewsArticle(
            published_at=since + timedelta(hours=h),
            headline=f"News {h}",
            source="Wire",
            url=f"https://n/{h}",
            importance=max(h, 0) / 10,
        )
        for h in (-2, 1, 2, 3)
    ]
    news = rules.news_flags("BIG", articles, since)
    assert [f.title for f in news] == ["News 3", "News 2"], "the most important two, all new"


def test_the_summary_names_the_exits_and_counts_the_events() -> None:
    flags = [
        CheckFlag(
            kind="stop_loss", symbol="BIG", title="Reached its stop-loss on Tue, Dec 8", key="a"
        ),
        CheckFlag(kind="news", symbol="CHEAP", title="News", key="b"),
        CheckFlag(kind="filing", symbol="CHEAP", title="Filed", key="c"),
    ]
    assert rules.summary(flags) == "BIG reached its stop-loss on Tue, Dec 8; 2 events for CHEAP."


# The switch on each run, and the keys.


def _list(headers: dict[str, str] | None = None, **request: Any) -> str:
    body = {"profile": {"horizon": {"months": 1}}} | request
    made = client.post(PICKS, json=body, headers=headers or {})
    assert made.status_code == 200, made.text
    return str(made.json()["id"])


def _settings(picks_id: str) -> PicksCheckSettingsRecord | None:
    async def read() -> PicksCheckSettingsRecord | None:
        async with get_sessionmaker()() as session:
            return await session.get(PicksCheckSettingsRecord, picks_id)

    return asyncio.run(read())


def _stored_keys(user: User) -> CheckCredentialsRecord | None:
    async def read() -> CheckCredentialsRecord | None:
        async with get_sessionmaker()() as session:
            return await session.get(CheckCredentialsRecord, user.id)

    return asyncio.run(read())


@pytest.mark.usefixtures("real_auth", "encryption")
def test_turning_checks_on_stores_market_keys_with_consent_and_off_deletes_them(
    screener: Any, user: User  # noqa: F811
) -> None:
    headers = _headers(_key_for(user), finnhub=FINNHUB, tiingo=TIINGO, anthropic="sk-ant-x")
    picks_id = _list(headers)
    url = f"{PICKS}/{picks_id}/checks"

    before = client.get(url, headers=headers).json()
    assert before["automatic"] is False and before["running"] is True
    assert before["keys"] == {"stored": False, "source": None, "providers": [], "prices": False}

    on = client.put(f"{url}/automatic", headers=headers, json={"enabled": True, "store_keys": True})
    assert on.status_code == 200, on.text
    assert on.json()["automatic"] is True
    assert on.json()["keys"] == {
        "stored": True,
        "source": "checks",
        "providers": ["finnhub", "tiingo"],
        "prices": True,
    }
    stored = _stored_keys(user)
    assert stored is not None and FINNHUB not in stored.credentials, "encrypted"
    assert "anthropic" not in stored.providers

    status = client.get(f"{PICKS}/checks/keys", headers=headers).json()
    assert status["runs"] == 1 and status["available"] is True

    off = client.put(f"{url}/automatic", headers=headers, json={"enabled": False})
    assert off.json()["automatic"] is False
    assert _stored_keys(user) is None, "no run needs them any more"


@pytest.mark.usefixtures("real_auth", "encryption")
def test_a_list_asked_with_checks_has_them_on_and_reuses_the_refreshs_keys(
    screener: Any, user: User  # noqa: F811
) -> None:
    headers = _headers(_key_for(user), finnhub=FINNHUB, anthropic="sk-ant-x")
    settings = {"refresh_time": "20:00", "time_zone": "America/New_York"}
    assert (
        client.put("/api/v1/me/nightly-refresh", headers=headers, json=settings).status_code == 200
    )

    picks_id = _list(headers, automatic_checks=True)

    setting = _settings(picks_id)
    assert setting is not None and setting.automatic
    assert _stored_keys(user) is None, "the nightly refresh's keys serve"
    shown = client.get(f"{PICKS}/{picks_id}/checks", headers=headers).json()
    assert shown["keys"]["source"] == "nightly_refresh"


def test_checks_cannot_start_after_the_period_and_go_with_the_list(
    screener: Any, user: User  # noqa: F811
) -> None:
    picks_id = _list()
    url = f"{PICKS}/{picks_id}/checks"
    assert client.put(f"{url}/automatic", json={"enabled": True}).json()["automatic"] is True

    async def end() -> None:
        async with get_sessionmaker()() as session:
            await storage.set_automatic(
                session, user.id, UUID(picks_id), date(2020, 1, 31), True, date(2020, 1, 1)
            )

    asyncio.run(end())
    record = _settings(picks_id)
    assert record is not None and record.ends_on == date(2020, 1, 31)
    assert client.get(f"{PICKS}/00000000-0000-0000-0000-000000000009/checks").status_code == 404

    assert client.delete(f"{PICKS}/{picks_id}").status_code == 204
    assert _settings(picks_id) is None


# The evening's check.


def _fake_sources(
    monkeypatch: pytest.MonkeyPatch,
    performances: list[PickPerformance],
    as_of: date,
    reports_on: date | None = None,
) -> list[Any]:
    sent: list[Any] = []

    async def closes(lists: Any, benchmark: str) -> tuple[pd.DataFrame, dict[str, Any]]:
        return pd.DataFrame(), {}

    async def earnings(
        symbols: list[str], today: date, days: int
    ) -> dict[str, EarningsDate | None]:
        return {"CHEAP": EarningsDate(date=reports_on or today + timedelta(days=2))}

    async def news(symbol: str, days: int = 14) -> CompanyNews:
        return CompanyNews(
            symbol=symbol, start=as_of, end=as_of, articles=[], fetched_at=datetime.now(UTC)
        )

    class Edgar:
        async def __aenter__(self) -> "Edgar":
            return self

        async def __aexit__(self, *rest: object) -> None:
            return None

    async def cik(symbol: str, client: object) -> int:
        return 1

    async def filings(cik: int, since: date, client: object) -> list[SecFiling]:
        return []

    async def send(user: User, flagged: list[Any]) -> None:
        sent.append(flagged)

    monkeypatch.setattr(job, "_closes", closes)
    monkeypatch.setattr(
        job, "track", lambda *args, **kwargs: SimpleNamespace(picks=performances, as_of=as_of)
    )
    monkeypatch.setattr(job, "fetch_next_earnings_dates", earnings)
    monkeypatch.setattr(job, "fetch_company_news", news)
    monkeypatch.setattr(job, "edgar_client", lambda: Edgar())
    monkeypatch.setattr(job, "cik_for", cik)
    monkeypatch.setattr(job, "fetch_company_filings", filings)
    monkeypatch.setattr(job, "_send", send)
    return sent


def _checks(picks_id: str) -> list[PicksCheckRecord]:
    async def read() -> list[PicksCheckRecord]:
        async with get_sessionmaker()() as session:
            rows = await session.scalars(
                select(PicksCheckRecord).where(PicksCheckRecord.picks_id == picks_id)
            )
            return list(rows)

    return asyncio.run(read())


def _evening(picks_id: str) -> tuple[datetime, date]:
    """An evening a few sessions into the run, and the session it reads."""
    record = _settings(picks_id)
    assert record is not None
    now = datetime.now(UTC) + timedelta(days=4)
    now = now.replace(hour=23, minute=30)
    return now, rules.check_day(now)


@pytest.mark.usefixtures("real_auth", "encryption")
def test_an_evening_flags_an_exit_and_an_event_once_and_emails_them(
    screener: Any, user: User, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    headers = _headers(_key_for(user), tiingo=TIINGO, anthropic="sk-ant-x")
    picks_id = _list(headers)
    client.put(
        f"{PICKS}/{picks_id}/checks/automatic",
        headers=headers,
        json={"enabled": True, "store_keys": True},
    )
    now, day = _evening(picks_id)
    performances = [
        _performance("BIG", status="sold", sold_on=day.isoformat(), sold_by="stop_loss"),
        _performance("CHEAP"),
        _performance("STEADY"),
    ]
    sent = _fake_sources(monkeypatch, performances, day, day + timedelta(days=3))

    assert asyncio.run(job.run_due_checks(now)) == 1

    saved = _checks(picks_id)
    assert len(saved) == 1
    assert {(f["symbol"], f["kind"]) for f in saved[0].flags} == {
        ("BIG", "stop_loss"),
        ("CHEAP", "earnings"),
    }
    assert saved[0].summary is not None and rules.EVENT_ADVICE in saved[0].summary
    assert len(sent) == 1
    record = _settings(picks_id)
    assert record is not None and record.checked_through == day and record.priced_through == day

    # The same evening again checks nothing; a later one raises nothing already raised.
    assert asyncio.run(job.run_due_checks(now)) == 0
    later = now + timedelta(days=1)
    while rules.check_day(later) == day:
        later += timedelta(days=1)
    _fake_sources(monkeypatch, performances, rules.check_day(later), day + timedelta(days=3))
    asyncio.run(job.run_due_checks(later))
    assert len(_checks(picks_id)) == 1, "nothing new, so nothing kept or sent"

    shown = client.get(f"{PICKS}/{picks_id}/checks", headers=headers).json()
    assert len(shown["checks"]) == 1 and shown["checks"][0]["kind"] == "automatic"
    check_id = shown["checks"][0]["id"]
    seen = client.post(f"{PICKS}/{picks_id}/checks/{check_id}/seen", headers=headers)
    assert seen.status_code == 204
    assert client.get(f"{PICKS}/{picks_id}/checks", headers=headers).json()["checks"][0]["seen"]


@pytest.mark.usefixtures("real_auth", "encryption")
def test_without_a_price_key_it_still_reads_filings_and_says_so(
    screener: Any, user: User, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    headers = _headers(_key_for(user), anthropic="sk-ant-x")
    picks_id = _list(headers)
    client.put(f"{PICKS}/{picks_id}/checks/automatic", headers=headers, json={"enabled": True})
    now, day = _evening(picks_id)
    _fake_sources(monkeypatch, [], day)

    async def filings(cik: int, since: date, client: object) -> list[SecFiling]:
        return [SecFiling(form="8-K", filed=day, url="https://sec.example/8k")]

    monkeypatch.setattr(job, "fetch_company_filings", filings)

    asyncio.run(job.run_due_checks(now))

    saved = _checks(picks_id)
    assert saved and any(flag["kind"] == "filing" for flag in saved[0].flags)
    assert saved[0].notice is not None and saved[0].notice.startswith(job.NO_PRICE_KEY)


@pytest.mark.parametrize(
    "item",
    [
        "Bankruptcy or receivership",
        "Impairment",
        "Delisting notice or listing transfer",
        "Auditor changed",
        "Earlier financial statements no longer to be relied on",
        "Director or officer departure or appointment",
    ],
)
def test_each_serious_8k_item_marks_its_filing_serious(item: str) -> None:
    day = date(2026, 12, 7)
    filings = [
        SecFiling(form="8-K", filed=day, items=["Results of operations", item], url="u1"),
        SecFiling(form="8-K/A", filed=day, items=[item], url="u2"),
        SecFiling(form="10-Q", filed=day, items=[item], url="u3"),
        SecFiling(form="8-K", filed=day, items=["Results of operations"], url="u4"),
    ]

    flags = rules.filing_flags("BIG", filings, day)

    assert [flag.serious for flag in flags] == [True, True, False, False], "8-Ks alone"
    assert flags[0].title.startswith("Filed an 8-K") and flags[2].title.startswith("Filed a 10-Q")


def test_serious_filings_come_first_and_lead_the_summary() -> None:
    news = CheckFlag(kind="news", symbol="CHEAP", title="CHEAP wins", key="n")
    stop = CheckFlag(kind="stop_loss", symbol="BIG", title="Reached its stop-loss", key="s")
    filing = CheckFlag(kind="filing", symbol="STEADY", title="Filed", key="f", serious=True)

    ordered = rules.serious_first([news, stop, filing])

    assert ordered == [filing, news, stop]
    assert rules.summary(ordered) == (
        "A serious filing for STEADY; BIG reached its stop-loss; 2 events for STEADY and CHEAP."
    )
    assert not CheckFlag(kind="filing", symbol="X", title="Filed", key="k").serious, "a default"


def test_the_email_asks_for_a_claude_check_on_a_serious_filing(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "public_url", "https://pyqxel.example")
    picks = SimpleNamespace(
        id="abc",
        generated_at=datetime(2026, 12, 6, 14, tzinfo=UTC),
        context=SimpleNamespace(horizon="1 week"),
    )
    serious = CheckFlag(
        kind="filing",
        symbol="BIG",
        title="Filed an 8-K with the SEC on Dec 7",
        detail="Auditor changed",
        key="k",
        serious=True,
    )
    check = SimpleNamespace(flags=[serious])

    email = job.flags_email(user, [job.Flagged(picks, check)])  # type: ignore[arg-type]

    assert email is not None
    assert (
        "- BIG: Filed an 8-K with the SEC on Dec 7 (Auditor changed). "
        "Ask Claude to check this holding now." in email.text
    )


@pytest.mark.usefixtures("real_auth", "encryption")
def test_an_evening_raises_a_serious_filing_first(
    screener: Any, user: User, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    headers = _headers(_key_for(user), anthropic="sk-ant-x")
    picks_id = _list(headers)
    client.put(f"{PICKS}/{picks_id}/checks/automatic", headers=headers, json={"enabled": True})
    now, day = _evening(picks_id)
    _fake_sources(monkeypatch, [], day)

    async def filings(cik: int, since: date, client: object) -> list[SecFiling]:
        return [
            SecFiling(form="10-Q", filed=day, url="https://sec.example/10q"),
            SecFiling(
                form="8-K",
                filed=day,
                items=["Earlier financial statements no longer to be relied on"],
                url="https://sec.example/8k",
            ),
        ]

    monkeypatch.setattr(job, "fetch_company_filings", filings)

    asyncio.run(job.run_due_checks(now))

    [saved] = _checks(picks_id)
    marks = [bool(flag.get("serious")) for flag in saved.flags]
    assert True in marks and False in marks
    assert marks == sorted(marks, reverse=True), "every holding's serious filing first"
    assert all(flag["url"].endswith("8k") for flag in saved.flags if flag.get("serious"))
    assert saved.summary is not None and saved.summary.startswith("A serious filing for ")


def test_the_email_lists_each_runs_flags_with_a_link(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "public_url", "https://pyqxel.example")
    picks = SimpleNamespace(
        id="abc",
        generated_at=datetime(2026, 12, 6, 14, tzinfo=UTC),
        context=SimpleNamespace(horizon="1 week"),
    )
    check = SimpleNamespace(
        flags=[CheckFlag(kind="news", symbol="BIG", title="BIG wins a contract", key="k")]
    )

    email = job.flags_email(user, [job.Flagged(picks, check)])  # type: ignore[arg-type]

    assert email is not None and email.to == user.email
    assert email.subject == "PyQxel: 1 thing to look at in your picks"
    assert "Your picks of Dec 6, to hold for 1 week:\n- BIG: BIG wins a contract" in email.text
    assert "https://pyqxel.example/picks?list=abc#checks" in email.text
    assert rules.EVENT_ADVICE in email.text and "never trades" in email.text


def test_deleting_the_account_deletes_its_checks_and_keys(user: User) -> None:
    async def run() -> None:
        async with get_sessionmaker()() as session:
            session.add(
                CheckCredentialsRecord(
                    user_id=user.id,
                    credentials="x",
                    providers=[],
                    created_at=datetime.now(UTC),
                    keys_updated_at=datetime.now(UTC),
                )
            )
            await session.commit()
            await delete_user(session, user.id)
            assert await session.get(CheckCredentialsRecord, user.id) is None

    asyncio.run(run())
