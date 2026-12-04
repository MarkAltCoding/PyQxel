"""Tests for naming each stock's closest competitors in Claude's Picks and portfolio
reviews (``app.stats.competitors``), and for the table that carries their figures."""

import asyncio
from datetime import datetime, timezone
from typing import cast

import pytest

from app.ai.picks import COMPETITOR_COLUMNS, competitors_section, picks_messages
from app.data.fetcher import DataFetchError
from app.db.session import get_sessionmaker
from app.db.users import User
from app.models.first_pass import FirstPassPick, FirstPassResult
from app.models.picks import PickCandidate, PicksContext
from app.models.security_facts import MAX_COMPETITOR_FIGURES
from app.stats.competitors import with_competitors
from app.api.v1.endpoints import picks as picks_route
from app.stats.picks import screener_facts
from tests.test_picks import screener  # noqa: F401
from tests.test_screener_api import _stock, _store

# Four chipmakers of falling size, a bank, and an ETF.
CHIPS = [
    _stock("NVDA", 1, industry="Semiconductors", sector="Technology"),
    _stock("AVGO", 2, industry="Semiconductors", sector="Technology"),
    _stock("AMD", 4, industry="Semiconductors", sector="Technology"),
    _stock("INTC", 9, industry="Semiconductors", sector="Technology"),
    _stock("JPM", 3, industry="Banks", sector="Finance"),
]
# NVDA's other share class: the same company, never its rival.
NVDA_B = _stock("NVDB", 1, industry="Semiconductors", sector="Technology", avg_dollar_volume=1e5)


def _rows(*symbols: str) -> list[PickCandidate]:
    found = {s.symbol: s for s in [*CHIPS, NVDA_B]}
    return [
        PickCandidate(**screener_facts(found[symbol]).model_dump(), lenses=[]) for symbol in symbols
    ]


def test_each_stock_is_named_with_its_industrys_nearest_in_size() -> None:
    rows, rivals = with_competitors(_rows("AMD", "JPM"), [*CHIPS, NVDA_B], {"AMD", "JPM"})

    amd = rows[0].competitors
    assert len(amd) == 3 and set(amd) <= {"NVDA", "AVGO", "INTC"}
    assert amd[0] in {"AVGO", "INTC"}, "the nearest in size first"
    assert rows[1].competitors == [], "a bank with no other bank has none"
    # Every rival not already a row gets its figures, once.
    assert sorted(stock.symbol for stock in rivals) == sorted(amd)


def test_a_stock_not_asked_for_and_another_class_are_left_alone() -> None:
    rows, rivals = with_competitors(_rows("NVDA", "AMD"), [*CHIPS, NVDA_B], {"NVDA"}, {"INTC"})

    assert "NVDB" not in rows[0].competitors, "its own other class is no rival"
    assert rows[1].competitors == [], "only the stocks asked for"
    assert "AMD" not in {s.symbol for s in rivals}, "already a row"
    assert "INTC" not in {s.symbol for s in rivals}, "already in another table"


def test_the_rivals_figures_are_a_table_of_their_own() -> None:
    figures = [screener_facts(CHIPS[3])]
    section = competitors_section(figures)

    assert section.startswith("\n\n<competitor_figures>\n" + ",".join(COMPETITOR_COLUMNS))
    assert "INTC" in section
    assert competitors_section([]) == ""


def test_picks_name_the_likeliest_stocks_rivals_and_give_their_figures(
    screener: list[PicksContext],  # noqa: F811
) -> None:
    from tests.test_picks import PICKS, client

    _store([*CHIPS, *(_stock(f"CHIP{n}", 20 + n, industry="Semiconductors") for n in range(3))])
    picks_route.clear_leaders_memory()

    made = client.post(PICKS, json={"refresh": True})

    assert made.status_code == 200, made.text
    context = screener[-1]
    named = {c.symbol: c.competitors for c in context.candidates}
    assert named["AMD"] and named["JPM"] == []
    shown = {c.symbol for c in context.candidates}
    assert all(f.symbol not in shown for f in context.competitor_figures)
    message = cast(str, picks_messages(context)[0]["content"])
    assert ("<competitor_figures>" in message) == bool(context.competitor_figures)
    assert '"competitor_figures"' not in message, "the table, not the JSON"


def test_a_whole_screener_run_names_every_candidates_rivals(
    screener: list[PicksContext],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    user: User,
) -> None:
    """Past the likeliest few, only a run weighing the whole screener names rivals: its
    shortlisted stocks have little else to set them against their competitors."""
    from tests.test_picks import PICKS, client

    chips = [_stock(f"CHIP{n}", 20 + n, industry="Semiconductors") for n in range(3)]
    _store([*CHIPS, *chips])
    picks_route.clear_leaders_memory()
    monkeypatch.setattr(picks_route, "COMPETITOR_STOCKS", 1)

    def named() -> int:
        return sum(1 for c in screener[-1].candidates if c.competitors)

    client.post(PICKS, json={"refresh": True})
    assert named() == 1
    first = FirstPassResult(
        shortlist=[FirstPassPick(symbol="CHIP0", reason="Cheap.")],
        weighed=8,
        parts=1,
        model="claude-sonnet-5-5",
        made_at=datetime.now(timezone.utc),
    )
    request = {"refresh": True, "whole_screener": True, "first_pass": first.model_dump(mode="json")}
    made = client.post(PICKS, json=request)
    assert made.status_code == 200, made.text
    assert named() > 1 and len(screener[-1].competitor_figures) <= MAX_COMPETITOR_FIGURES

    # A review's candidates likewise.
    async def shown(session: object) -> bool:
        return True

    monkeypatch.setattr(picks_route, "shows_universe", shown)

    async def facts(every: bool) -> int:
        async with get_sessionmaker()() as session:
            offered = await picks_route.screener_candidates(
                session, user.id, ["stock"], set(), set(), 10
            )
            found = await picks_route.holding_facts(
                session, user.id, [], candidates=offered, every_competitor=every
            )
            return sum(1 for c in found.candidates if c.competitors)

    assert asyncio.run(facts(False)) == 1
    assert asyncio.run(facts(True)) > 1


def test_finnhubs_list_names_a_rival_the_industry_match_misses() -> None:
    """A long wait's peer list from Finnhub comes first, as on the Stock page: here a bank
    Finnhub lists as a chipmaker's rival, which no industry match would name."""
    rows, rivals = with_competitors(
        _rows("AMD"), [*CHIPS, NVDA_B], {"AMD"}, listed={"AMD": ["JPM", "AMD"]}
    )

    assert rows[0].competitors[0] == "JPM" and len(rows[0].competitors) == 3
    assert "JPM" in {stock.symbol for stock in rivals}, "its figures come too"


def test_a_long_wait_asks_finnhub_for_peer_lists_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    async def peers(symbol: str) -> list[str]:
        asked.append(symbol)
        if symbol == "BAD":
            raise DataFetchError("down")
        return [] if symbol == "NONE" else ["RIVAL"]

    monkeypatch.setattr(picks_route, "fetch_finnhub_peers", peers)
    monkeypatch.setattr(picks_route, "finnhub_key", lambda: "f")

    found = asyncio.run(picks_route._peer_lists(["AMD", "BAD", "NONE"]))

    assert found == {"AMD": ["RIVAL"]}, "a failure or an empty list is left to the screener"
    assert sorted(asked) == ["AMD", "BAD", "NONE"]
    assert asyncio.run(picks_route._peer_lists([])) == {}
