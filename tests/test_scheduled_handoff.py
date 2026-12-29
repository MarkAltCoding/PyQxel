"""The handoff scheduled picks carry from the schedule's previous list: its note and how its
limit buys went, worked into the next list's additional context once its period ended."""

import asyncio
import json
from datetime import date, datetime, time, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pandas as pd
import pytest

from app.api.v1.endpoints import picks as picks_route
from app.data.fetcher import DataFetchError
from app.db.picks import get_picks, save_picks
from app.db.session import get_sessionmaker
from app.db.users import User
from app.models.checks import PicksCheck
from app.models.picks import PicksRequest, PicksResponse, PicksScorecard
from app.stats.handoff import (
    HANDOFF_END,
    ORDERS_HEADING,
    checks_text,
    gap_note,
    handoff_block,
    SCORECARD_LAST_LINE,
    handoff_with_orders,
    scorecard_text,
    with_handoff,
)
from tests.test_picks_performance import _picks

MADE = datetime(2026, 11, 29, 14, tzinfo=timezone.utc)  # Sunday, Nov 29
"""When the previous weekly list was made; its week ends Friday, Dec 4."""


def test_the_block_matches_the_webs_and_replaces_an_older_one() -> None:
    block = handoff_block("Watch BIG's earnings.", MADE)
    assert block.splitlines()[0] == "From Claude’s Picks of Nov 29, 2026: its handoff for this list"
    assert block.endswith(HANDOFF_END)
    older = handoff_block("An older note.", datetime(2026, 11, 22, 14, tzinfo=timezone.utc))
    context = f"My notes.\n\n{older}\n\nMore notes."
    assert with_handoff(context, block) == f"My notes.\n\n{block}\n\nMore notes."
    assert with_handoff("My notes.\n", block) == f"My notes.\n\n{block}"
    assert with_handoff(None, block) == block
    # Too long: the rest is cut from its start, the handoff kept whole.
    cut = with_handoff("x" * 100, block, most=len(block) + 10)
    assert cut.endswith(block) and len(cut) == len(block) + 10


GAP = (
    "PyQxel’s note: this list was for one week, and about one more week went by with no list "
    "after it. Go by the portfolio for what is held now, and weigh what changed since."
)


def test_a_skipped_period_is_said_as_the_web_says_it() -> None:
    # The same cases as web/src/lib/handoff.test.ts.
    made = datetime(2026, 12, 14, 15, tzinfo=timezone.utc)

    def note(day: date, weeks: float = 1) -> str:
        return gap_note(made, weeks, datetime.combine(day, time(17), timezone.utc)) or ""

    assert note(date(2026, 12, 21)) == note(date(2026, 12, 24)) == ""
    assert note(date(2026, 12, 27)) == GAP
    assert "about 2 more weeks went by" in note(date(2027, 1, 4))
    assert note(date(2027, 1, 13), 4) == ""
    assert "was for 4 weeks, and about 4 more weeks" in note(date(2027, 2, 8), 4)
    assert note(date(2026, 12, 27), 0.2) == ""


def test_the_note_and_the_orders_join_either_alone() -> None:
    assert (
        handoff_with_orders("Note.", "- BIG filled.") == f"Note.\n\n{ORDERS_HEADING}\n- BIG filled."
    )
    assert handoff_with_orders(None, "- BIG filled.") == f"{ORDERS_HEADING}\n- BIG filled."
    assert handoff_with_orders(" Note. ", "  ") == "Note."
    assert handoff_with_orders(None, None) is None


def _previous(recurring: bool = True, handoff: str | None = "Watch BIG.") -> PicksResponse:
    picks = _picks(MADE, weeks=1)
    return picks.model_copy(
        update={
            "report": picks.report.model_copy(update={"handoff": handoff}),
            "context": picks.context.model_copy(
                update={
                    "horizon": "1 week",
                    "holding_until": datetime(2026, 12, 4, 21, tzinfo=timezone.utc),
                    "profile": picks.context.profile.model_copy(update={"recurring": recurring}),
                }
            ),
        }
    )


def _stored(monkeypatch: pytest.MonkeyPatch, lists: list[PicksResponse], review: Any) -> None:
    async def recent(session: Any, user_id: str, limit: int = 20) -> list[PicksResponse]:
        return lists

    async def closes(lists: Any, benchmark: str) -> tuple[pd.DataFrame, dict[str, Any]]:
        if isinstance(review, Exception):
            raise review
        return pd.DataFrame(), {}

    async def no_checks(session: Any, user_id: str, picks_id: Any) -> list[Any]:
        return []

    async def no_scorecard(*args: Any) -> PicksScorecard:
        # The scorecard reads the routine's kept outcomes, each list measured once: tested
        # in tests/test_scorecard.py.
        return PicksScorecard()

    monkeypatch.setattr(picks_route, "recent_picks", recent)
    monkeypatch.setattr(picks_route, "checks_of", no_checks)
    monkeypatch.setattr(picks_route, "list_scorecard", no_scorecard)
    monkeypatch.setattr(picks_route, "_closes", closes)
    monkeypatch.setattr(
        picks_route, "track", lambda *args, **kwargs: SimpleNamespace(order_review=review)
    )


WEEKLY = PicksRequest.model_validate(
    {"profile": {"horizon": {"weeks": 1}, "recurring": True}, "extra_context": "My notes."}
)


def test_a_scheduled_list_gets_the_last_lists_handoff_once_its_week_is_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored(monkeypatch, [_previous()], "- BIG, limit $50.00: filled Dec 1.")
    after = datetime(2026, 12, 6, 14, tzinfo=timezone.utc)  # the next Sunday

    request = asyncio.run(picks_route.with_scheduled_handoff("u", WEEKLY, after))

    assert request.extra_context is not None
    assert request.extra_context.startswith("My notes.\n\nFrom Claude’s Picks of Nov 29, 2026")
    assert "Watch BIG." in request.extra_context
    assert f"{ORDERS_HEADING}\n- BIG, limit $50.00: filled Dec 1." in request.extra_context
    assert "PyQxel’s note" not in request.extra_context, "on time"
    late = datetime(2026, 12, 13, 14, tzinfo=timezone.utc)  # one Sunday later
    skipped = asyncio.run(picks_route.with_scheduled_handoff("u", WEEKLY, late))
    assert f"its handoff for this list\n{GAP}\n\nWatch BIG." in (skipped.extra_context or "")
    # The next week's replaces it rather than piling up.
    again = asyncio.run(picks_route.with_scheduled_handoff("u", request, after))
    assert again.extra_context == request.extra_context


def test_no_handoff_while_the_last_lists_week_is_still_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored(monkeypatch, [_previous()], "- BIG filled.")
    during = datetime(2026, 12, 4, 15, tzinfo=timezone.utc)  # Friday, before the close

    assert asyncio.run(picks_route.with_scheduled_handoff("u", WEEKLY, during)) == WEEKLY


def test_a_list_for_another_period_or_without_prices_still_hands_on_its_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    yearly = _picks(MADE)  # held a year: not this schedule's
    _stored(monkeypatch, [yearly], "- ignored")
    after = datetime(2026, 12, 6, 14, tzinfo=timezone.utc)
    assert asyncio.run(picks_route.with_scheduled_handoff("u", WEEKLY, after)) == WEEKLY

    _stored(monkeypatch, [_previous()], DataFetchError("no key prices them"))
    request = asyncio.run(picks_route.with_scheduled_handoff("u", WEEKLY, after))
    assert request.extra_context is not None and "Watch BIG." in request.extra_context
    assert ORDERS_HEADING not in request.extra_context

    _stored(monkeypatch, [_previous(recurring=False, handoff=None)], "- BIG filled.")
    assert asyncio.run(picks_route.with_scheduled_handoff("u", WEEKLY, after)) == WEEKLY


def _fixture() -> dict[str, Any]:
    path = Path(__file__).parents[1] / "web" / "src" / "lib" / "handoff_checks.fixture.json"
    fixture: dict[str, Any] = json.loads(path.read_text())
    return fixture


def test_checks_are_written_into_the_handoff_as_the_web_writes_them() -> None:
    # web/src/lib/handoff.test.ts reads the same fixture, so the two agree.
    fixture = _fixture()
    checks = [
        PicksCheck.model_validate({"id": str(uuid4()), "picks_id": str(uuid4())} | item)
        for item in fixture["checks"]
    ]
    assert checks_text(checks) == fixture["text"]
    assert checks_text([]) is None
    assert handoff_with_orders("Watch BIG.", None, fixture["text"]) == (
        f"Watch BIG.\n\n{fixture['text']}"
    )


def test_the_scorecard_is_written_into_the_handoff_as_the_web_writes_it() -> None:
    # web/src/lib/handoff.test.ts reads the same fixture, with halves at each rounding.
    fixture = _fixture()
    text = scorecard_text(PicksScorecard.model_validate(fixture["scorecard"]))
    assert text == fixture["scorecard_text"]
    assert text is not None and text.endswith(SCORECARD_LAST_LINE)
    assert scorecard_text(PicksScorecard()) is None and scorecard_text(None) is None
    assert handoff_with_orders("Watch BIG.", "- BIG filled.", None, text) == (
        f"Watch BIG.\n\n{ORDERS_HEADING}\n- BIG filled.\n\n{text}"
    )
    # With one list and nothing but its return, only that is said.
    one = scorecard_text(PicksScorecard(lists=1, excess=-0.01))
    assert one == (
        "PyQxel’s scorecard of this routine’s last 1 list whose periods are over, measured "
        "by the app:\n- Against the S&P 500: -1.0 points a list on average.\n" + SCORECARD_LAST_LINE
    )


def test_a_scheduled_handoff_carries_the_last_lists_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored(monkeypatch, [_previous()], None)
    fixture = _fixture()

    async def checks(session: Any, user_id: str, picks_id: Any) -> list[PicksCheck]:
        return [
            PicksCheck.model_validate({"id": str(uuid4()), "picks_id": str(uuid4())} | item)
            for item in fixture["checks"]
        ]

    monkeypatch.setattr(picks_route, "checks_of", checks)
    after = datetime(2026, 12, 6, 14, tzinfo=timezone.utc)

    request = asyncio.run(picks_route.with_scheduled_handoff("u", WEEKLY, after))

    assert request.extra_context is not None and fixture["text"] in request.extra_context


def _save(user_id: str, picks: PicksResponse) -> PicksResponse:
    async def save() -> PicksResponse:
        async with get_sessionmaker()() as session:
            return await save_picks(session, user_id, "key", picks, "model", "high")

    return asyncio.run(save())


def test_the_handoff_reads_only_the_list_it_hands_on(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    # Oldest first: an older weekly list, the previous weekly list, then a yearly one.
    older = _previous(handoff="An older week.")
    _save(
        user.id,
        older.model_copy(update={"generated_at": datetime(2026, 11, 22, 14, tzinfo=timezone.utc)}),
    )
    previous = _save(user.id, _previous())
    _save(user.id, _picks(MADE))
    _stored(monkeypatch, [], "- BIG filled.")
    read: list[Any] = []

    async def counted_get(session: Any, user_id: str, picks_id: Any) -> PicksResponse | None:
        read.append(picks_id)
        return await get_picks(session, user_id, picks_id)

    async def whole(session: Any, user_id: str, limit: int = 20) -> list[PicksResponse]:
        raise AssertionError("the lists were read whole")

    monkeypatch.setattr(picks_route, "get_picks", counted_get)
    monkeypatch.setattr(picks_route, "recent_picks", whole)
    after = datetime(2026, 12, 6, 14, tzinfo=timezone.utc)

    request = asyncio.run(picks_route.with_scheduled_handoff(user.id, WEEKLY, after))

    assert read == [previous.id]
    assert request.extra_context is not None and "Watch BIG." in request.extra_context
    assert "An older week." not in request.extra_context
    # No stored list for the period: nothing more is read.
    monthly = WEEKLY.model_copy(
        update={"profile": WEEKLY.profile.model_copy(update={"horizon": {"months": 1}})}
    )
    monthly = PicksRequest.model_validate(monthly.model_dump())
    assert asyncio.run(picks_route.with_scheduled_handoff(user.id, monthly, after)) == monthly
    assert read == [previous.id]


def test_lists_stored_without_a_period_are_read_whole_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored(monkeypatch, [_previous()], None)

    async def unknown(session: Any, user_id: str, limit: int = 20) -> list[tuple[Any, None]]:
        return [(uuid4(), None)]

    monkeypatch.setattr(picks_route, "recent_horizons", unknown)
    after = datetime(2026, 12, 6, 14, tzinfo=timezone.utc)

    request = asyncio.run(picks_route.with_scheduled_handoff("u", WEEKLY, after))

    assert request.extra_context is not None and "Watch BIG." in request.extra_context
