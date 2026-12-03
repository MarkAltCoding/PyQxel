"""Tests for choosing the share class that stands for a company (``app.stats.share_classes``)
and for its use in Claude's Picks, reviews, peers, and the screener."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.picks import PicksContext
from app.stats.peers import choose_peers
from app.stats.share_classes import main_class_first, main_classes, other_classes
from tests.test_picks import PICKS, STOCKS, _store
from tests.test_picks import screener  # noqa: F401, F811
from tests.test_screener_api import _stock

client = TestClient(app)

# Alphabet's two listed classes: GOOGL (Class A, votes) trades more than GOOG (Class C).
GOOGL = _stock("GOOGL", 5, avg_dollar_volume=8e9, momentum_12_1=0.9, sector="Technology")
GOOG = _stock("GOOG", 5, avg_dollar_volume=6e9, momentum_12_1=0.95, sector="Technology")
BRK_A = _stock("BRK-A", 7, avg_dollar_volume=5e8, price=700_000.0)
BRK_B = _stock("BRK-B", 7, avg_dollar_volume=1.5e9)


def test_the_most_traded_class_stands_for_the_company() -> None:
    chosen = main_classes([GOOGL, GOOG, BRK_A, BRK_B, STOCKS[0]])
    assert chosen == {"GOOGL": "GOOGL", "GOOG": "GOOGL", "BRK-A": "BRK-B", "BRK-B": "BRK-B"}
    # A class held, or added by hand, stays as it is.
    assert main_classes([GOOGL, GOOG], kept={"GOOG"})["GOOGL"] == "GOOG"
    # Holding one class and adding the other keeps both.
    both = main_classes([GOOGL, GOOG], kept={"GOOG", "GOOGL"})
    assert both == {"GOOGL": "GOOGL", "GOOG": "GOOG"}
    assert other_classes([GOOGL, GOOG])["GOOG"] == ["GOOGL"]
    assert main_class_first(["GOOG", "GOOGL"], {"GOOG": 6e9, "GOOGL": 8e9}) == ["GOOGL", "GOOG"]


def test_picks_weigh_one_class_of_each_company(screener: list[PicksContext]) -> None:  # noqa: F811
    _store([*STOCKS, GOOGL, GOOG])

    assert client.post(PICKS, json={}).status_code == 200

    context = screener[-1]
    symbols = [c.symbol for c in context.candidates]
    assert "GOOGL" in symbols and "GOOG" not in symbols
    googl = next(c for c in context.candidates if c.symbol == "GOOGL")
    assert googl.other_classes == ["GOOG"]
    # GOOG led on momentum; that lens now counts for the company, as GOOGL.
    assert "12-month momentum" in googl.lenses


def test_an_added_class_stays_as_it_is(screener: list[PicksContext]) -> None:  # noqa: F811
    _store([*STOCKS, GOOGL, GOOG])

    client.post(PICKS, json={"added_symbols": ["GOOG"]})

    symbols = [c.symbol for c in screener[-1].candidates]
    assert "GOOG" in symbols and "GOOGL" not in symbols


def test_screener_lists_the_most_traded_class_first() -> None:
    _store([*STOCKS, GOOG, GOOGL])
    body: dict[str, Any] = client.post(
        "/api/v1/screener",
        json={"sort": {"field": "momentum_12_1", "descending": True}, "limit": 3},
    ).json()
    symbols = [item["symbol"] for item in body["items"]]
    # GOOG has the higher momentum, but GOOGL stands for the company and is listed first.
    assert symbols.index("GOOGL") < symbols.index("GOOG")


@pytest.mark.parametrize("held", [(), ("GOOG",)])
def test_peers_count_a_company_once(held: tuple[str, ...]) -> None:
    meta = _stock("META", 9, sector="Technology", industry="Internet")
    peers = choose_peers(
        "META",
        meta.market_cap,
        [],
        ["GOOG", "GOOGL"],
        [],
        {"GOOG": GOOG, "GOOGL": GOOGL},
        own_cik=meta.cik,
    )
    assert [peer.symbol for peer in peers] == ["GOOGL"]
