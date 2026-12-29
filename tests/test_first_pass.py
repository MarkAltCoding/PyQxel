"""Tests for weighing the whole screener in Claude's Picks: the first pass's parts, quotas,
and shortlist (``app.stats.first_pass``), its routes, and how the main pass uses it."""

import asyncio
import json
from datetime import date, timedelta
from collections.abc import Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.ai.claude import Written
from app.ai.picks import LONG_LINE, lined_json
from app.api.v1.endpoints import picks as picks_route
from app.api.v1.endpoints import portfolio as portfolio_route
from app.api.v1.endpoints.picks import HoldingFacts
from app.main import app
from app.models.markets import EarningsEvent
from app.models.first_pass import MAX_REASON_CHARS, FirstPassAnswer, FirstPassPick
from app.db.session import get_sessionmaker
from app.models.picks import (
    FirstPassContext,
    PickCandidate,
    PicksContext,
    PicksHolding,
    PicksRequest,
)
from app.models.portfolio_analysis import PortfolioContext
from app.models.screener import ScreenedStock
from app.stats import first_pass as first_pass_stats
from app.stats.first_pass import eligible, merge_answers, quotas, split_parts
from app.stats.picks import screener_facts
from tests.test_picks import PICKS, REPORT, STOCKS, _store, unpriced
from tests.test_picks import screener  # noqa: F401
from tests.test_portfolio_review import _save, market  # noqa: F401
from tests.test_screener_api import _stock

client = TestClient(app)

# Beyond the leaders: two banks and an energy company no lens ranks.
EXTRA = [
    _stock("BANKA", 10, sector="Finance", avg_dollar_volume=2e7),
    _stock("BANKB", 11, sector="Finance", avg_dollar_volume=2e7),
    _stock("OIL", 12, sector="Energy", avg_dollar_volume=2e7, max_drawdown=-0.6),
]


@pytest.fixture
def whole(
    screener: list[PicksContext], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> list[PicksContext]:
    """The picks' fakes, a screener with securities no lens leads on (the leaders are
    BIG and MKT alone), and parts of two securities, so the first pass has three parts."""
    _store([*STOCKS, *EXTRA])
    picks_route.clear_leaders_memory()

    async def two_leaders(session: Any, universe: Any, kinds: Any) -> list[PickCandidate]:
        found = {s.symbol: s for s in STOCKS}
        return [
            PickCandidate(**screener_facts(found[symbol]).model_dump(), lenses=[lens])
            for symbol, lens in (("BIG", "12-month momentum"), ("MKT", "ETF dollar volume"))
        ]

    real_split = first_pass_stats.split_parts
    monkeypatch.setattr(picks_route, "_leaders", two_leaders)
    monkeypatch.setattr(picks_route, "split_parts", lambda rows: real_split(rows, 3))
    return screener


def _answer(*symbols: str, wild: Sequence[str] = ()) -> FirstPassAnswer:
    return FirstPassAnswer(
        shortlist=[
            FirstPassPick(symbol=s, reason=f"{s} looks good.", wildcard=s in wild) for s in symbols
        ]
    )


# The parts, quotas, and shortlist.


def test_only_securities_that_could_be_picked_are_read() -> None:
    kept = {s.symbol for s in eligible([*STOCKS, *EXTRA])}
    # THIN trades too little and TINY is too small, as for the screener's leaders.
    assert "THIN" not in kept and "TINY" not in kept
    assert {"BIG", "CHEAP", "MKT", "OIL"} <= kept
    assert {s.symbol for s in eligible(STOCKS, kinds=["etf"])} == {"MKT"}


def test_parts_follow_the_sectors_and_stay_small() -> None:
    rows = eligible([*STOCKS, *EXTRA])
    parts = split_parts(rows, 3)
    assert all(len(part.stocks) <= 3 for part in parts)
    assert sum(len(part.stocks) for part in parts) == len(rows)
    finance = next(part for part in parts if "Finance" in part.sectors)
    assert {"CHEAP", "BANKA", "BANKB"} <= {s.symbol for s in finance.stocks}
    # ETFs come last, in a group of their own.
    assert parts[-1].sectors[-1] == "ETFs"
    assert split_parts([], 3) == []


def test_quotas_share_the_shortlist_by_size() -> None:
    assert quotas([3, 1], 2) == [1, 1]
    assert quotas([300, 100], 100) == [75, 25]
    assert sum(quotas([7, 5, 3], 9)) == 9
    # Never more than a part holds, nor more than all of them.
    assert quotas([2, 1], 50) == [2, 1]


def test_answers_join_taking_turns_and_unknown_tickers_are_dropped() -> None:
    parts = split_parts(eligible([*STOCKS, *EXTRA]), 3)
    symbols = [[s.symbol for s in part.stocks] for part in parts]
    answers = [_answer(*names[:2], "NOPE") for names in symbols]
    joined = merge_answers(answers, parts, [2] * len(parts))
    firsts = [names[0] for names in symbols]
    assert [p.symbol for p in joined.picks[: len(parts)]] == firsts
    assert joined.dropped == ["NOPE"]
    # A part names no more than its quota.
    capped = merge_answers(answers, parts, [1] * len(parts))
    assert [p.symbol for p in capped.picks] == firsts


def test_a_wildcard_gets_its_news_before_the_likeliest_picks() -> None:
    stocks = [
        PickCandidate(**screener_facts(s).model_dump(), lenses=["x"] * (5 - i))
        for i, s in enumerate([*STOCKS[:4], *EXTRA])
    ]
    held: list[PicksHolding] = []
    order, groups = picks_route.fetch_order(stocks, ["GROW"], held, [], wildcards=["OIL"])
    assert [c.symbol for c in order[:2]] == ["GROW", "OIL"]
    assert groups[:2] == [("Tickers you added", 1), ("First pass's wildcards", 1)]


# The routes.


def test_the_estimate_says_what_the_whole_screener_costs(whole: list[PicksContext]) -> None:
    found = client.post(f"{PICKS}/first-pass/estimate", json={"shortlist_size": 50})
    assert found.status_code == 200, found.text
    estimate = found.json()
    assert estimate["needed"] and estimate["securities"] == 10 and estimate["eligible"] == 8
    assert estimate["parts"] == 3
    assert estimate["first_pass_model"] == "claude-sonnet-5-5"
    assert estimate["first_pass_tokens"] > 0 and estimate["first_pass_cost"] >= 0
    assert estimate["first_pass_seconds"] > 0
    assert estimate["main_pass_added_candidates"] == 8
    assert len(whole) == 0, "nothing was sent to Claude"


def test_outside_the_app_the_first_pass_comes_first_then_the_main_prompt(
    whole: list[PicksContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    unpriced(monkeypatch)
    request = {"whole_screener": True, "shortlist_size": 50}
    blocked = client.post(f"{PICKS}/prompt", json=request)
    assert blocked.status_code == 409

    exported = client.post(f"{PICKS}/first-pass/prompt", json=request).json()
    assert exported["needed"] and len(exported["parts"]) == 3
    tables = [part["prompt"] for part in exported["parts"]]
    assert "OIL," in "".join(tables) and "THIN," not in "".join(tables)
    first = exported["parts"][0]
    assert first["filename"] == "pyqxel-first-pass-part-1-of-3-prompt.md"
    assert "first pass of a two-pass" in first["prompt"]

    def answer(part: dict[str, Any], wild: Sequence[str] = ()) -> str:
        names = [line.split(",")[0] for line in part["prompt"].split("\n") if "," in line]
        mine = [
            n for n in names if n in {"BANKA", "BANKB", "CHEAP", "OIL", "STEADY", "GROW", "MKT"}
        ]
        return _answer(*mine, "ZZZ", wild=wild).model_dump_json()

    too_few = client.post(
        f"{PICKS}/first-pass/import",
        json={"request": request, "responses": [answer(exported["parts"][0])]},
    )
    assert too_few.status_code == 422 and "3 parts" in too_few.json()["detail"]
    garbled = client.post(
        f"{PICKS}/first-pass/import",
        json={"request": request, "responses": ["no json", "{}", "{}"]},
    )
    assert garbled.status_code == 422 and "Part 1" in garbled.json()["detail"]

    made = client.post(
        f"{PICKS}/first-pass/import",
        json={
            "request": request,
            "effort_used": "low",
            "responses": [answer(part, wild=["OIL"]) for part in exported["parts"]],
        },
    )
    assert made.status_code == 200, made.text
    result = made.json()
    assert result["outside"] and result["effort"] == "low" and result["dropped"] == ["ZZZ"]
    shortlisted = [pick["symbol"] for pick in result["shortlist"]]
    assert "OIL" in shortlisted and "BANKA" in shortlisted

    main = client.post(f"{PICKS}/prompt", json={**request, "first_pass": result})
    assert main.status_code == 200, main.text
    context = main.json()["context"]
    assert context["first_pass"]["effort"] == "low"
    ranks = {c["symbol"]: c["first_pass_rank"] for c in context["candidates"]}
    assert ranks["OIL"] is not None and ranks["BIG"] is None, "a leader is kept, unranked"
    table = main.json()["prompt"].split("<candidates>")[1]
    assert "lenses,first_pass_rank," in table.split("\n")[1], "the table ranks the shortlist"
    # Each reason is on a line of its own in a table, after the candidates, and the
    # snapshot is JSON over many short lines, so a reader that cuts long lines misses none.
    shortlist = main.json()["prompt"].split("<first_pass_shortlist>\n")[1].split("\n</")[0]
    rows = shortlist.splitlines()
    assert rows[0] == "symbol,first_pass_rank,wildcard,reason"
    assert len(rows) == len(result["shortlist"]) + 1 and rows[1] == "CHEAP,1,no,CHEAP looks good."
    assert any(row.startswith("OIL,") and ",yes,OIL looks good." in row for row in rows)
    snapshot = main.json()["prompt"].split("<snapshot>\n")[1].split("\n</snapshot>")[0]
    parsed = json.loads(snapshot)
    assert "shortlist" not in parsed["first_pass"] and parsed["first_pass"]["effort"] == "low"
    assert max(len(line) for line in snapshot.splitlines()) < 20_000

    saved = client.post(
        f"{PICKS}/import",
        json={
            "request": {**request, "first_pass": result},
            "context": context,
            "effort_used": "high",
            "response": REPORT.model_dump_json(),
        },
    ).json()
    # Both passes' efforts are kept: the main one on the list, the first in its context.
    assert saved["effort"] == "high" and saved["context"]["first_pass"]["effort"] == "low"
    assert len(whole) == 0, "nothing was sent to Claude"


def test_in_the_app_the_first_pass_runs_on_the_cheaper_model(
    whole: list[PicksContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, str, list[FirstPassContext]]] = []
    tables: list[PickCandidate] = []

    async def calendar(start: date, end: date) -> list[EarningsEvent]:
        return [EarningsEvent(symbol="BANKA", date=start + timedelta(days=3))]

    async def members(session: Any, universe: Any) -> set[str]:
        return {"BANKB"}

    monkeypatch.setattr(picks_route, "fetch_earnings_calendar", calendar)
    monkeypatch.setattr(picks_route, "_sp500", members)

    async def read_parts(
        parts: Sequence[tuple[FirstPassContext, Sequence[PickCandidate]]],
        *,
        client: Any,
        model: str,
        effort: str,
    ) -> list[Written[FirstPassAnswer]]:
        asked.append((model, effort, [context for context, _ in parts]))
        tables.extend(row for _, rows in parts for row in rows)
        return [
            Written(
                output=_answer(*[row.symbol for row in rows], wild=["OIL"]),
                model="claude-sonnet-5-5",
            )
            for _, rows in parts
        ]

    monkeypatch.setattr(picks_route, "read_parts", read_parts)

    made = client.post(PICKS, json={"whole_screener": True, "shortlist_size": 50})

    assert made.status_code == 200, made.text
    model, effort, contexts = asked[0]
    assert model == "claude-sonnet-5-5" and effort == "medium"
    assert [c.part for c in contexts] == [1, 2, 3] and contexts[0].quota >= 1
    # Each row says when the company reports next and whether the S&P 500 holds it.
    rows = {row.symbol: row for row in tables}
    assert rows["BANKA"].next_earnings is not None and rows["BANKB"].next_earnings is None
    assert rows["BANKB"].sp500 is True and rows["OIL"].sp500 is False
    first = whole[-1].first_pass
    assert first is not None and not first.outside and first.weighed == 8
    assert any(pick.wildcard for pick in first.shortlist)
    symbols = {c.symbol for c in whole[-1].candidates}
    assert {"BANKA", "BANKB", "OIL", "BIG"} <= symbols
    # A small screener the leaders already cover needs no first pass.
    asked.clear()
    _store(STOCKS[:1])
    picks_route.clear_leaders_memory()
    small = client.post(
        f"{PICKS}/first-pass/estimate", json={"whole_screener": True, "refresh": True}
    ).json()
    assert small["needed"] is False and small["parts"] == 0


def test_the_whole_screener_plans_its_waits_for_the_shortlist(whole: list[PicksContext]) -> None:
    plans = client.post(
        f"{PICKS}/wait-plans", json={"whole_screener": True, "shortlist_size": 50}
    ).json()
    groups = {group["name"]: group for group in plans["choices"][-1]["groups"]}
    assert "First pass's shortlist" in groups
    # Its favorites are the likeliest picks, which get more articles each than the rest.
    likeliest = groups["Likeliest picks"]
    assert likeliest["stocks"] == 25
    assert likeliest["articles_each"] >= 4
    assert likeliest["articles_each"] >= groups["First pass's shortlist"]["articles_each"]


def test_a_first_pass_answer_parses_from_a_pasted_reply() -> None:
    text = (
        "Here:\n```json\n"
        + json.dumps({"shortlist": [{"symbol": "brk.b", "reason": "x"}]})
        + "\n```"
    )
    from app.ai.external import parse_response

    parsed = parse_response(text, FirstPassAnswer)
    assert parsed.shortlist[0].symbol == "BRK.B"
    long = FirstPassPick(symbol="A", reason="word " * 200)
    assert len(long.reason) <= MAX_REASON_CHARS + 1 and long.reason.endswith("…")


def test_screened_stock_round_trip_for_tables() -> None:
    # Every eligible row becomes a candidate the first-pass table can print.
    stock: ScreenedStock = EXTRA[0]
    candidate = PickCandidate(**screener_facts(stock).model_dump(), lenses=[])
    assert candidate.first_pass_rank is None


# Reviews that weigh the whole screener for their candidates.

REVIEW = "/api/v1/portfolio/analysis"


def _named(part: dict[str, Any], wild: Sequence[str] = ()) -> str:
    """An answer naming every ticker in ``part``'s table, and one it does not hold."""
    names = [line.split(",")[0] for line in part["prompt"].split("\n") if "," in line]
    mine = [n for n in names if n in {"BANKA", "BANKB", "CHEAP", "OIL", "STEADY", "GROW"}]
    return _answer(*mine, "ZZZ", wild=wild).model_dump_json()


@pytest.fixture
def offered(market: list[PortfolioContext], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The review's faked facts, keeping the screener candidates it is given."""

    async def facts(*args: Any, **kwargs: Any) -> HoldingFacts:
        given = args[6] if len(args) > 6 else kwargs.get("candidates", [])
        return HoldingFacts(
            figures=[], sectors=[], events=[], backdrop=None, notices=[], candidates=list(given)
        )

    monkeypatch.setattr(portfolio_route, "holding_facts", facts)


def test_a_review_weighs_the_whole_screener_in_two_passes_outside_the_app(
    whole: list[PicksContext], market: list[PortfolioContext], offered: None  # noqa: F811
) -> None:
    _save({"AAPL": 10, "XOM": 20})
    request = {"candidates": {"whole_screener": True, "shortlist_size": 50, "count": 5}}

    assert client.post(f"{REVIEW}/first-pass/estimate", json={}).status_code == 422
    estimate = client.post(f"{REVIEW}/first-pass/estimate", json=request).json()
    assert estimate["needed"] and estimate["eligible"] == 8 and estimate["parts"] == 3
    assert client.post(f"{REVIEW}/prompt", json=request).status_code == 409

    exported = client.post(f"{REVIEW}/first-pass/prompt", json=request).json()
    first = exported["parts"][0]
    assert first["filename"] == "pyqxel-review-first-pass-part-1-of-3-prompt.md"
    assert '"purpose":"review"' in first["prompt"]
    made = client.post(
        f"{REVIEW}/first-pass/import",
        json={
            "request": request,
            "effort_used": "low",
            "responses": [_named(part, wild=["OIL"]) for part in exported["parts"]],
        },
    )
    assert made.status_code == 200, made.text
    result = made.json()
    assert result["dropped"] == ["ZZZ"] and result["effort"] == "low"

    asked = {"candidates": {**request["candidates"], "first_pass": result}}
    main = client.post(f"{REVIEW}/prompt", json=asked)
    assert main.status_code == 200, main.text
    context = main.json()["context"]
    assert context["screener_first_pass"]["effort"] == "low"
    ranks = {c["symbol"]: c["first_pass_rank"] for c in context["screener_candidates"]}
    assert ranks["OIL"] is not None and {"BANKA", "BANKB"} <= set(ranks)
    assert list(ranks)[0] == "OIL", "a wildcard first, so its news is fetched"
    table = main.json()["prompt"].split("<screener_candidates>\n")[-1]
    assert "lenses,first_pass_rank," in table.split("\n")[0]
    assert len(market) == 0, "nothing was sent to Claude"


def test_a_review_makes_its_first_pass_in_the_app(
    whole: list[PicksContext],
    market: list[PortfolioContext],  # noqa: F811
    offered: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def read_parts(
        parts: Sequence[tuple[FirstPassContext, Sequence[PickCandidate]]],
        *,
        client: Any,
        model: str,
        effort: str,
    ) -> list[Written[FirstPassAnswer]]:
        assert all(context.purpose == "review" for context, _ in parts)
        return [
            Written(output=_answer(*[row.symbol for row in rows]), model="claude-sonnet-5-5")
            for _, rows in parts
        ]

    monkeypatch.setattr(picks_route, "read_parts", read_parts)
    _save({"AAPL": 10, "XOM": 20})

    made = client.post(
        REVIEW, json={"candidates": {"whole_screener": True, "shortlist_size": 50, "count": 5}}
    )

    assert made.status_code == 200, made.text
    first = market[-1].screener_first_pass
    assert first is not None and not first.outside and first.weighed == 8
    assert {"BANKA", "OIL"} <= {c.symbol for c in market[-1].screener_candidates}
    plans = client.post(
        f"{REVIEW}/wait-plans",
        json={"candidates": {"whole_screener": True, "shortlist_size": 50}},
    ).json()
    assert "First pass's shortlist" in [g["name"] for g in plans["choices"][0]["groups"]]


def test_a_review_holds_no_database_session_while_it_asks_providers_or_claude(
    whole: list[PicksContext],
    market: list[PortfolioContext],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A review that weighs the whole screener fetches the earnings calendar, asks Claude
    for the first pass, and gathers its holdings' data with no database session holding a
    connection, in the app and for a prompt outside it: a long wait may outlast an idle
    connection, which the database then closes."""
    holding: set[Session] = set()
    held: list[str] = []
    reached: set[str] = set()

    def began(session: Session, transaction: Any, connection: Any) -> None:
        holding.add(session)

    def ended(session: Session, transaction: Any) -> None:
        if transaction.parent is None:
            holding.discard(session)

    def note(step: str) -> None:
        reached.add(step)
        held.extend(f"{step}: {session!r}" for session in holding)

    async def calendar(start: date, end: date) -> list[EarningsEvent]:
        note("earnings calendar")
        return []

    async def read_parts(
        parts: Sequence[tuple[FirstPassContext, Sequence[PickCandidate]]], **options: Any
    ) -> list[Written[FirstPassAnswer]]:
        note("first pass")
        return [
            Written(output=_answer(*[row.symbol for row in rows]), model="claude-sonnet-5-5")
            for _, rows in parts
        ]

    real_gather = picks_route.plan_requests

    async def plan_requests(*args: Any, **kwargs: Any) -> Any:
        # Reached only after the stored screener is read, as providers are about to be asked.
        note("gathering")
        return await real_gather(*args, **kwargs)

    async def none(*args: Any, **kwargs: Any) -> Any:
        note("gathering")
        return {}

    async def market_backdrop(*args: Any, **kwargs: Any) -> Any:
        note("gathering")
        return None, None

    # The review's real gathering, which the market fixture fakes.
    monkeypatch.setattr(portfolio_route, "holding_facts", picks_route.holding_facts)
    monkeypatch.setattr(picks_route, "fetch_earnings_calendar", calendar)
    monkeypatch.setattr(picks_route, "read_parts", read_parts)
    monkeypatch.setattr(picks_route, "plan_requests", plan_requests)
    monkeypatch.setattr(picks_route, "_market", market_backdrop)
    monkeypatch.setattr(picks_route, "_signals", none)
    monkeypatch.setattr(picks_route, "_peer_lists", none)

    async def no_events(*args: Any, **kwargs: Any) -> list[Any]:
        note("gathering")
        return []

    monkeypatch.setattr(picks_route, "_candidate_events", no_events)
    _save({"AAPL": 10, "XOM": 20})
    request = {"candidates": {"whole_screener": True, "shortlist_size": 50, "count": 5}}

    event.listen(Session, "after_begin", began)
    event.listen(Session, "after_transaction_end", ended)
    try:
        made = client.post(REVIEW, json=request)
        first = made.json()["context"]["screener_first_pass"] if made.status_code == 200 else None
        asked = {"candidates": {**request["candidates"], "first_pass": first}}
        exported = client.post(f"{REVIEW}/prompt", json=asked)
    finally:
        event.remove(Session, "after_begin", began)
        event.remove(Session, "after_transaction_end", ended)

    assert made.status_code == 200, made.text
    assert exported.status_code == 200, exported.text
    assert first is not None and not first["outside"]
    assert reached == {"earnings calendar", "first pass", "gathering"}
    assert held == [], "no session is held open while providers or Claude are asked"


def test_a_plan_without_tables_answers_the_same_need(
    whole: list[PicksContext], user: Any  # noqa: F811
) -> None:
    """A caller that reads only whether a first pass is needed gets the same answer
    without its tables being built."""
    request = PicksRequest.model_validate({"shortlist_size": 50, "whole_screener": True})

    async def plans() -> tuple[Any, Any]:
        async with get_sessionmaker()() as session:
            universe = await picks_route._universe(session, user.id)
            assert universe is not None
            full = await picks_route.first_pass_plan(session, user.id, universe, request)
            bare = await picks_route.first_pass_plan(
                session, user.id, universe, request, tables=False
            )
            return full, bare

    full, bare = asyncio.run(plans())
    assert (bare.needed, bare.eligible, bare.securities) == (
        full.needed,
        full.eligible,
        full.securities,
    )
    assert full.parts and not bare.parts


def test_a_long_part_inside_the_snapshot_is_broken_over_short_lines() -> None:
    """The market's headlines and earnings dates sit inside one field, which as a single
    line of some 58,000 characters was cut short by a reader of the prompt file."""
    headline = {"headline": "Fed holds rates — “steady”", "summary": "s" * 300, "source": "X"}
    data = {
        "today": "2026-12-28",
        "market": {
            "indexes": {"SPY": 1.5},
            "headlines": [headline] * 80,
            "earnings": [{"symbol": f"S{n}", "date": "2026-12-29"} for n in range(100)],
            "empty": [],
        },
        "notices": ["one", "two"],
        "sectors": {},
    }
    text = lined_json(data)
    assert json.loads(text) == data, "the same data, only over more lines"
    lines = text.splitlines()
    assert max(len(line) for line in lines) <= LONG_LINE + 20
    assert sum(line.startswith('{"headline"') for line in lines) == 80, "a headline a line"
    assert '"indexes":{"SPY":1.5},' in lines, "what is short stays on one line"
