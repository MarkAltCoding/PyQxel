"""Tests for each list of picks' kept outcome: frozen once its holding period is over and
its prices are final, never before, and read back alone after that, by one list's
performance, the saved lists, the record, and the record over years.

Prices and the Treasury's bill rates are faked; lists are stored directly.
"""

import asyncio
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.v1.endpoints import picks as picks_route
from app.data.fetcher import DataFetchError
from app.data.panel import ClosePanel
from app.db.checks import delete_check
from app.db.picks import save_picks
from app.db.session import get_sessionmaker
from app.db.tables import PicksCheckRecord, PicksRecord
from app.main import app
from app.models.picks import PicksResponse
from app.db.users import User
from app.stats.picks_outcome import OUTCOME_VERSION, thawed, variant_key
from tests.test_picks import PICKS
from tests.test_picks_performance import CLOSES, _picks

client = TestClient(app)

PRICED = CLOSES.assign(VTI=[200.0, 202.0, 204.0, 206.0])
"""Every pick priced, and the benchmark a session past a two-day list's end."""

MADE = datetime(2026, 11, 16, 22, tzinfo=timezone.utc)
"""After the 16th's close: a two-day list ends on the 18th."""

TWO_DAYS = 2 / 7


def _save(user_id: str, picks: PicksResponse) -> UUID:
    async def save() -> UUID:
        async with get_sessionmaker()() as session:
            saved = await save_picks(session, user_id, "key", picks, "model", "high")
            assert saved.id is not None
            return saved.id

    return asyncio.run(save())


def _outcome(picks_id: UUID) -> dict[str, Any] | None:
    async def read() -> dict[str, Any] | None:
        async with get_sessionmaker()() as session:
            outcome: dict[str, Any] | None = await session.scalar(
                select(PicksRecord.outcome).where(PicksRecord.id == str(picks_id))
            )
            return outcome

    return asyncio.run(read())


def _market(
    monkeypatch: pytest.MonkeyPatch,
    today: date = date(2026, 11, 30),
    closes: pd.DataFrame = PRICED,
    bills: bool = True,
) -> list[list[str]]:
    """Fake today, the prices, and the bill rates; return the symbols priced, each time."""
    asked: list[list[str]] = []

    async def panel(
        symbols: list[str], period: str, interval: str, tolerate_failures: bool = False
    ) -> ClosePanel:
        asked.append(symbols)
        kept = [s for s in symbols if s in closes.columns]
        return ClosePanel(closes=closes[kept], timezones={s: "America/New_York" for s in kept})

    async def rates(start: object) -> pd.Series:
        if not bills:
            raise DataFetchError("No bills.")
        return pd.Series(0.0001, index=closes.index)

    monkeypatch.setattr(picks_route, "fetch_close_panel", panel)
    monkeypatch.setattr(picks_route, "fetch_bill_returns", rates)
    monkeypatch.setattr(picks_route, "market_today", lambda: today)
    return asked


def _no_whole_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail if a list is loaded whole or priced."""

    async def whole(*args: object) -> None:
        raise AssertionError("the list was loaded whole")

    async def priced(*args: object, **kwargs: object) -> None:
        raise AssertionError("the list was priced again")

    monkeypatch.setattr(picks_route, "get_picks", whole)
    monkeypatch.setattr(picks_route, "fetch_close_panel", priced)


def test_an_ended_list_is_frozen_and_then_read_from_its_outcome_alone(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    picks_id = _save(user.id, _picks(MADE, weeks=TWO_DAYS))
    _market(monkeypatch)

    first = client.get(f"{PICKS}/{picks_id}/performance")

    assert first.status_code == 200, first.text
    assert first.json()["ended"] and first.json()["as_of"] == "2026-11-18"
    stored = _outcome(picks_id)
    # Its twin is measured with it and kept too: this list has none, kept as absent.
    assert stored is not None and set(stored) == {
        variant_key("SPY", "portfolio", False),
        picks_route.twin_key("SPY"),
    }
    assert stored[variant_key("SPY", "portfolio", False)]["version"] == OUTCOME_VERSION
    assert first.json()["twin"] == {"performance": None, "claude_return": None, "versus": None}

    # The record measures each list's twin too, the first time; this list has none.
    first_record = client.post(f"{PICKS}/record", json={"ids": [str(picks_id)]})
    assert first_record.status_code == 200, first_record.text
    assert first_record.json()["twin"] is None

    _no_whole_lists(monkeypatch)
    second = client.get(f"{PICKS}/{picks_id}/performance")
    saved = client.get(f"{PICKS}/performance")
    record = client.post(f"{PICKS}/record", json={"ids": [str(picks_id)]})

    assert second.status_code == 200, second.text
    assert second.json() == first.json()
    assert saved.status_code == 200, saved.text
    item = saved.json()["items"][0]
    assert item["total_return"] == first.json()["total_return"] and item["ended"]
    assert item["horizon_weeks"] == pytest.approx(TWO_DAYS)
    assert record.status_code == 200, record.text
    assert record.json()["total_return"] == pytest.approx(first.json()["total_return"])


def test_each_way_of_measuring_is_kept_apart(monkeypatch: pytest.MonkeyPatch, user: User) -> None:
    picks_id = _save(user.id, _picks(MADE, weeks=TWO_DAYS))
    _market(monkeypatch)

    client.get(f"{PICKS}/{picks_id}/performance")
    client.get(f"{PICKS}/{picks_id}/performance", params={"benchmark": "VTI"})
    # Measured to the next open: never kept, since it is not the period's own record.
    client.get(f"{PICKS}/{picks_id}/performance", params={"through_next_open": "true"})

    stored = _outcome(picks_id)
    assert stored is not None
    assert set(stored) == {
        variant_key("SPY", "portfolio", False),
        variant_key("VTI", "portfolio", False),
        picks_route.twin_key("SPY"),
        picks_route.twin_key("VTI"),
    }


def test_a_running_list_is_never_frozen(monkeypatch: pytest.MonkeyPatch, user: User) -> None:
    picks_id = _save(user.id, _picks(MADE, weeks=TWO_DAYS))

    # Its last day: the period is not over until the day after, so nothing is kept.
    _market(monkeypatch, today=date(2026, 11, 18))
    running = client.get(f"{PICKS}/{picks_id}/performance")
    listed = client.get(f"{PICKS}/performance")
    recorded = client.post(f"{PICKS}/record", json={"ids": [str(picks_id)]})
    over_years = client.get(f"{PICKS}/track-record")

    assert running.status_code == 200 and not running.json()["ended"]
    assert listed.status_code == recorded.status_code == over_years.status_code == 200
    assert _outcome(picks_id) is None


def test_an_ended_list_waits_for_final_prices_before_it_is_frozen(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    picks_id = _save(user.id, _picks(MADE, weeks=TWO_DAYS))

    def own(picks_id: UUID) -> object:
        """The list's own outcome; that it has no twin is kept as soon as it has ended."""
        return (_outcome(picks_id) or {}).get(variant_key("SPY", "portfolio", False))

    # The prices stop at the period's last day: its close may not be final yet.
    _market(monkeypatch, closes=PRICED.iloc[:3])
    client.get(f"{PICKS}/{picks_id}/performance")
    assert own(picks_id) is None

    # A pick without prices.
    _market(monkeypatch, closes=CLOSES)
    client.get(f"{PICKS}/{picks_id}/performance")
    assert own(picks_id) is None

    # No bill rates, so the ratios are not final.
    _market(monkeypatch, bills=False)
    client.get(f"{PICKS}/{picks_id}/performance")
    assert own(picks_id) is None

    _market(monkeypatch)
    client.get(f"{PICKS}/{picks_id}/performance")
    assert own(picks_id) is not None


def test_the_record_over_years_reads_every_list_of_its_period(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    first = _save(user.id, _picks(MADE, weeks=TWO_DAYS))
    _save(user.id, _picks(datetime(2026, 11, 17, 22, tzinfo=timezone.utc), weeks=52.18))
    _market(monkeypatch)

    short = client.get(f"{PICKS}/track-record", params={"horizon_weeks": TWO_DAYS})
    every = client.get(f"{PICKS}/track-record")
    later = client.get(f"{PICKS}/track-record", params={"since": "2026-11-17"})
    weekly = client.get(f"{PICKS}/track-record", params={"horizon_weeks": 1})

    assert short.status_code == 200, short.text
    assert short.json()["lists"] == 1
    assert short.json()["first_made"].startswith("2026-11-16T22:00")
    assert every.json()["lists"] == 2
    assert later.json()["lists"] == 1
    assert weekly.json()["lists"] == 0 and weekly.json()["first_made"] is None
    # The ended list was kept on the way; the yearly one, still running, was not.
    assert _outcome(first) is not None

    _no_whole_lists(monkeypatch)
    again = client.get(f"{PICKS}/track-record", params={"horizon_weeks": TWO_DAYS})
    assert again.json()["total_return"] == short.json()["total_return"]


def test_routine_lists_alone_can_be_asked_for(monkeypatch: pytest.MonkeyPatch, user: User) -> None:
    routine = _picks(MADE, weeks=TWO_DAYS)
    routine = routine.model_copy(
        update={
            "context": routine.context.model_copy(
                update={"profile": routine.context.profile.model_copy(update={"recurring": True})}
            )
        }
    )
    _save(user.id, routine)
    _save(user.id, _picks(datetime(2026, 11, 17, 22, tzinfo=timezone.utc), weeks=TWO_DAYS))
    _market(monkeypatch)

    found = client.get(f"{PICKS}/track-record", params={"recurring_only": "true"})
    saved = client.get(f"{PICKS}/performance").json()["items"]

    assert found.json()["lists"] == 1
    assert [item["recurring"] for item in saved] == [False, True]


def test_deleting_a_claude_check_forgets_the_outcome(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    picks_id = _save(user.id, _picks(MADE, weeks=TWO_DAYS))
    _market(monkeypatch)
    client.get(f"{PICKS}/{picks_id}/performance")
    assert _outcome(picks_id) is not None

    async def check_and_delete() -> None:
        async with get_sessionmaker()() as session:
            session.add(
                PicksCheckRecord(
                    id="00000000-0000-0000-0000-0000000000c1",
                    picks_id=str(picks_id),
                    user_id=user.id,
                    created_at=MADE,
                    market_day=date(2026, 11, 17),
                    kind="claude",
                    flags=[],
                    advice=[],
                    buys=[],
                )
            )
            await session.commit()
            deleted = await delete_check(
                session, user.id, picks_id, UUID("00000000-0000-0000-0000-0000000000c1")
            )
            assert deleted == 1

    asyncio.run(check_and_delete())
    assert _outcome(picks_id) is None


def test_an_outcome_of_another_version_is_measured_again() -> None:
    assert thawed({"version": OUTCOME_VERSION + 1, "performance": {}}) is None
    assert thawed(None) is None
    assert thawed({"version": OUTCOME_VERSION, "performance": "broken"}) is None
