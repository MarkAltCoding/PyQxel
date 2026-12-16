"""PyQxel's scorecard of a routine's recent lists, for the handoff: each figure on
hand-built lists, and the route that measures a stored routine."""

import asyncio
import math
import statistics
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import picks as picks_route
from app.data.panel import ClosePanel
from app.db.picks import save_picks
from app.db.session import get_sessionmaker
from app.db.users import User
from app.main import app
from app.models.picks import PickPerformance, PicksPerformance, PicksResponse
from app.stats.picks_taxes import ListTrades, PickRange, Trade
from app.stats.scorecard import SCORECARD_LISTS, scorecard
from tests.conftest import make_user
from tests.test_picks import PICKS
from tests.test_picks_performance import CLOSES, _picks

client = TestClient(app)
START = date(2026, 9, 1)


def _performance(
    start: date, excess: float | None, ended: bool = True, **fields: object
) -> PicksPerformance:
    return PicksPerformance.model_validate(
        {
            "id": str(uuid4()),
            "benchmark": "SPY",
            "benchmark_name": "S&P 500 (SPY)",
            "start": start,
            "ends_on": start + timedelta(days=7),
            "ended": ended,
            "excess_return": excess,
        }
        | fields
    )


def _trades(start: date, **fields: object) -> ListTrades:
    return ListTrades.model_validate({"start": start, "taxed": True, "money": 1000.0} | fields)


def test_the_excess_its_noise_band_and_turnover_count_only_ended_lists() -> None:
    lists = [
        (_performance(START, 0.01, turnover=0.2), None),
        (_performance(START + timedelta(days=7), -0.01, turnover=0.1), None),
        (_performance(START + timedelta(days=14), 0.03), None),
        (_performance(START + timedelta(days=21), 0.5, ended=False), None),
    ]

    card = scorecard(lists)

    assert card.lists == 3 and card.excess == pytest.approx(0.01)
    assert card.noise == pytest.approx(2 * statistics.stdev([0.01, -0.01, 0.03]) / math.sqrt(3))
    assert card.turnover == pytest.approx(0.15)


def test_only_the_last_thirteen_lists_are_counted() -> None:
    lists = [(_performance(START + timedelta(days=7 * at), 0.01 * at), None) for at in range(15)]

    card = scorecard(lists)

    assert card.lists == SCORECARD_LISTS
    assert card.excess == pytest.approx(0.01 * sum(range(2, 15)) / SCORECARD_LISTS)


def test_picks_outside_their_ranges_and_the_correlation_with_expected_returns() -> None:
    gains = [0.3, -0.2, 0.05, 0.02, 0.0, 0.01]
    rows = [
        PickPerformance(symbol=f"S{at}", weight=0.1, gain=gain, status="held")
        for at, gain in enumerate(gains)
    ] + [PickPerformance(symbol="LATE", weight=0.1, gain=None, status="waiting")]
    ranges = [
        PickRange(symbol=f"S{at}", expected=gain / 2, upside=0.1, downside=-0.1)
        for at, gain in enumerate(gains)
    ] + [PickRange(symbol="LATE", expected=0.05, upside=0.1, downside=-0.1)]

    card = scorecard([(_performance(START, 0.0, picks=rows), _trades(START, ranges=ranges))])

    assert card.ranged_picks == 6, "a pick never bought has no outcome"
    assert card.above_upside == pytest.approx(1 / 6, abs=1e-6)
    assert card.below_downside == pytest.approx(1 / 6, abs=1e-6)
    assert card.limit_correlation == pytest.approx(1.0)


def test_the_names_sold_and_newly_bought_are_followed_for_four_weeks() -> None:
    days = pd.bdate_range("2026-09-01", periods=30)
    closes = pd.DataFrame(
        {
            "OLD": [100.0] * 20 + [90.0] * 10,
            "NEW": [50.0] * 20 + [55.0] * 10,
            "KEPT": [10.0] * 20 + [20.0] * 10,
        },
        index=days,
    )
    trades = _trades(
        START,
        held=["KEPT", "OLD"],
        trades=[
            Trade(symbol="OLD", day=START, side="sell", price=100.0, dollars=100.0),
            Trade(symbol="NEW", day=START, side="buy", price=50.0, dollars=100.0),
            # Adding to a holding is not a new name.
            Trade(symbol="KEPT", day=START, side="buy", price=10.0, dollars=50.0),
        ],
    )
    recent = _trades(
        date(2026, 10, 6),
        trades=[Trade(symbol="NEW", day=date(2026, 10, 6), side="buy", price=55.0, dollars=1.0)],
    )

    card = scorecard(
        [
            (_performance(START, 0.0), trades),
            (_performance(date(2026, 10, 6), 0.0), recent),
        ],
        closes,
    )

    assert card.follow_lists == 1, "four weeks have not passed after the second list"
    assert card.sold_return == pytest.approx(-0.1) and card.bought_return == pytest.approx(0.1)


def test_a_routines_scorecard_is_measured_from_its_stored_lists(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=2 / 7)
    profile = picks.context.profile.model_copy(update={"recurring": True})
    picks = picks.model_copy(
        update={"context": picks.context.model_copy(update={"profile": profile})}
    )

    async def panel(
        symbols: list[str], period: str, interval: str, tolerate_failures: bool = False
    ) -> ClosePanel:
        kept = [s for s in symbols if s in CLOSES.columns]
        return ClosePanel(closes=CLOSES[kept], timezones={s: "America/New_York" for s in kept})

    async def rates(start: object) -> pd.Series:
        return pd.Series(0.0001, index=CLOSES.index)

    monkeypatch.setattr(picks_route, "fetch_close_panel", panel)
    monkeypatch.setattr(picks_route, "fetch_bill_returns", rates)
    monkeypatch.setattr(picks_route, "market_today", lambda: date(2026, 11, 30))

    async def save() -> PicksResponse:
        async with get_sessionmaker()() as session:
            return await save_picks(session, user.id, "key", picks, "model", "high")

    saved = asyncio.run(save())
    assert client.get(f"{PICKS}/{uuid4()}/scorecard").status_code == 404

    body = client.get(f"{PICKS}/{saved.id}/scorecard").json()

    assert body["lists"] == 1 and body["excess"] is not None
    assert body["noise"] is None, "one list has no spread"


def test_another_accounts_list_has_no_twin_or_scorecard_here(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=2 / 7)

    async def stranger_list() -> PicksResponse:
        stranger = await make_user("stranger@example.com")
        async with get_sessionmaker()() as session:
            return await save_picks(session, stranger.id, "key", picks, "model", "high")

    async def never(*args: object, **kwargs: object) -> ClosePanel:
        raise AssertionError("another account's list was priced")

    monkeypatch.setattr(picks_route, "fetch_close_panel", never)
    theirs = asyncio.run(stranger_list())

    for route in ("twin", "scorecard"):
        answer = client.get(f"{PICKS}/{theirs.id}/{route}")
        assert answer.status_code == 404, route


def test_a_list_still_running_is_not_loaded_for_the_scorecard(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    # Made just now and held a week: its period cannot be over.
    picks = _picks(datetime.now(timezone.utc), weeks=1)
    profile = picks.context.profile.model_copy(update={"recurring": True})
    picks = picks.model_copy(
        update={"context": picks.context.model_copy(update={"profile": profile})}
    )

    async def save() -> PicksResponse:
        async with get_sessionmaker()() as session:
            return await save_picks(session, user.id, "key", picks, "model", "high")

    async def never(*args: object, **kwargs: object) -> object:
        raise AssertionError("a running list was measured")

    saved = asyncio.run(save())
    monkeypatch.setattr(picks_route, "_record_outcomes", never)

    assert client.get(f"{PICKS}/{saved.id}/scorecard").json()["lists"] == 0
