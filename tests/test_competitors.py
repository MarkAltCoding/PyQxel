"""Tests for naming each stock's closest competitors in Claude's Picks and portfolio
reviews (``app.stats.competitors``), and for the table that carries their figures."""

from typing import cast

from app.ai.picks import COMPETITOR_COLUMNS, competitors_section, picks_messages
from app.models.picks import PickCandidate, PicksContext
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
