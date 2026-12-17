"""Tests for the score-only twin of each list of picks: which stocks it holds, how it
carries over and spreads over sectors, how it is sized and limited, and how the record
measures it beside Claude's list.
"""

import asyncio
from datetime import date, datetime, timezone
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import picks as picks_route
from app.data.panel import ClosePanel
from app.db.picks import get_picks, save_picks
from app.db.session import get_sessionmaker
from app.db.users import User
from app.main import app
from app.models.picks import (
    PickCandidate,
    PicksContext,
    PicksResponse,
    PicksTwin,
    TwinHolding,
)
from app.stats.picks_taxes import list_trades
from app.stats.picks_twin import (
    MIN_TWIN_STOCKS,
    chained_twins,
    chosen_stocks,
    eligible_stocks,
    list_twin,
    twin_list,
    twin_of,
    twin_turnover,
)
from tests.test_picks import PICKS, REPORT, _pick
from tests.test_picks_performance import CLOSES, _picks

client = TestClient(app)


def _candidate(
    symbol: str, score: float | None, sector: str = "Technology", **fields: Any
) -> PickCandidate:
    values: dict[str, Any] = {
        "symbol": symbol,
        "name": f"{symbol} Inc.",
        "price": 50.0,
        "avg_dollar_volume": 1e8,
        "market_cap": 1e10,
        "asset_type": "stock",
        "sector": sector,
        "volatility": 0.25,
        "composite_score": score,
        "lenses": [],
    }
    return PickCandidate(**(values | fields))


SECTORS = ["Technology", "Finance", "Health Care", "Energy", "Industrials"]


def _universe(count: int = 20) -> list[PickCandidate]:
    """``count`` stocks scored from 99 down, spread over five sectors in turn."""
    return [_candidate(f"S{at:02d}", 99.0 - at, SECTORS[at % len(SECTORS)]) for at in range(count)]


def _context(candidates: list[PickCandidate], tolerance: str | None = "moderate") -> PicksContext:
    return PicksContext.model_validate(
        {
            "profile": {"risk_tolerance": tolerance},
            "horizon": "1 week",
            "horizon_weeks": 1,
            "today": "2026-11-16",
            "universe": {"securities": len(candidates), "own": False, "has_etfs": True},
            "candidates": [c.model_dump() for c in candidates],
        }
    )


def test_only_easily_traded_scored_stocks_are_eligible_best_first() -> None:
    found = eligible_stocks(
        [
            _candidate("LOW", 40.0),
            _candidate("TOP", 90.0),
            _candidate("NONE", None),
            _candidate("THIN", 95.0, avg_dollar_volume=1e6),
            _candidate("PENNY", 95.0, price=1.0),
            _candidate("SMALL", 95.0, market_cap=1e8),
            _candidate("FUND", 99.0, asset_type="etf"),
        ]
    )

    assert [c.symbol for c in found] == ["TOP", "LOW"]


def test_the_twin_holds_as_many_stocks_as_claude_at_least_eight() -> None:
    report = REPORT.model_copy(
        update={"picks": [_pick("A", 0.6), _pick("B", 0.3), _pick("VTI", 0.1, kind="etf")]}
    )

    twin = twin_of(report, _context(_universe()))

    assert twin is not None
    stocks = [h for h in twin.holdings if h.kind == "stock"]
    assert len(stocks) == MIN_TWIN_STOCKS
    assert twin.holdings[0] == TwinHolding(symbol="VTI", name="VTI Inc.", kind="etf", weight=0.1)
    assert sum(h.weight for h in twin.holdings) == pytest.approx(1.0, abs=1e-5)
    assert [h.symbol for h in stocks] == [f"S{at:02d}" for at in range(8)], "best first"


def test_a_previous_twins_stock_is_kept_while_it_ranks_within_twice_the_size() -> None:
    ranked = _universe(30)
    # Eight stocks: ranks up to 16 are kept from the previous twin, others not.
    chosen = chosen_stocks(ranked, 8, {"S14", "S20"}, 1.0)

    symbols = [c.symbol for c in chosen]
    assert "S14" in symbols and "S20" not in symbols
    assert symbols == ["S00", "S01", "S02", "S03", "S04", "S05", "S06", "S14"]


def test_no_sector_takes_more_than_its_share_of_the_stocks() -> None:
    ranked = [_candidate(f"T{at}", 99.0 - at, "Technology") for at in range(10)] + [
        _candidate(f"{sector[:2]}{at}", 50.0 - at, sector)
        for sector in SECTORS[1:]
        for at in range(3)
    ]

    chosen = chosen_stocks(ranked, 8, (), 0.35)

    by_sector = pd.Series([c.sector for c in chosen]).value_counts()
    assert len(chosen) == 8 and by_sector.max() == 2, "two of eight is within 35%"
    assert by_sector["Technology"] == 2, "the best sector no more than its share"
    # Too few sectors to spread over: the best of those passed fill the rest.
    alone = chosen_stocks(ranked[:10], 8, (), 0.35)
    assert [c.symbol for c in alone] == [f"T{at}" for at in range(8)]


def test_stocks_are_sized_by_risk_within_the_limits() -> None:
    calm = _candidate("CALM", 90.0, "Finance", volatility=0.15)
    wild = _candidate("WILD", 89.0, "Energy", volatility=0.45)
    rest = [_candidate(f"S{at}", 80.0 - at, SECTORS[at % 5], volatility=0.3) for at in range(10)]
    report = REPORT.model_copy(update={"picks": [_pick("A", 1.0)]})

    twin = twin_of(report, _context([calm, wild, *rest], tolerance="moderate"))

    assert twin is not None
    weights = {h.symbol: h.weight for h in twin.holdings}
    assert weights["CALM"] > weights["WILD"]
    # Moderate: no stock over 15%, and a 45% volatility stock at most 4% / 0.45.
    assert max(weights.values()) <= 0.15 + 1e-6
    assert weights["WILD"] <= 0.04 / 0.45 + 1e-6
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-5)


def test_no_scored_stock_means_no_twin_and_old_lists_are_scored_from_their_percentiles() -> None:
    assert twin_of(REPORT, _context([_candidate("A", None)])) is None
    # A list saved before the scores were kept: computed from its sector percentiles.
    old = _candidate("OLD", None, momentum_12_1_sector_pct=80.0, volatility_sector_pct=20.0)
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=1)
    picks = picks.model_copy(update={"context": _context([old])})

    twin = list_twin(picks)

    assert twin is not None and [h.symbol for h in twin.holdings][-1] == "OLD"
    assert twin.holdings[-1].composite_score == pytest.approx(80.0)


def test_turnover_counts_half_of_every_weight_moved() -> None:
    before = PicksTwin(
        holdings=[TwinHolding(symbol=s, kind="stock", weight=0.5) for s in ("A", "B")]
    )
    after = PicksTwin(
        holdings=[TwinHolding(symbol=s, kind="stock", weight=0.5) for s in ("A", "C")]
    )

    assert twin_turnover(after, before) == pytest.approx(0.5)
    assert twin_turnover(after, None) is None


def test_the_twin_is_measured_as_market_buys_of_new_money() -> None:
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=1)
    twin = PicksTwin(holdings=[TwinHolding(symbol="BIG", kind="stock", weight=1.0)])

    as_bought = twin_list(picks, twin)

    assert [p.symbol for p in as_bought.report.picks] == ["BIG"]
    order = as_bought.report.picks[0].order
    assert order is not None and order.order_type == "market"
    assert not as_bought.context.rebuild and as_bought.report.sells == []
    assert as_bought.generated_at == picks.generated_at


def test_the_record_measures_each_lists_twin_beside_it(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    candidates = [
        _candidate("BIG", 90.0, "Technology"),
        _candidate("CHEAP", 80.0, "Finance"),
        _candidate("STEADY", 70.0, "Consumer Staples"),
    ]
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=2 / 7)
    picks = picks.model_copy(
        update={"context": picks.context.model_copy(update={"candidates": candidates})}
    )
    priced = CLOSES.assign(VTI=[200.0, 202.0, 204.0, 206.0])
    bars_asked: list[list[str]] = []

    async def panel(
        symbols: list[str], period: str, interval: str, tolerate_failures: bool = False
    ) -> ClosePanel:
        bars_asked.append(symbols)
        kept = [s for s in symbols if s in priced.columns]
        return ClosePanel(closes=priced[kept], timezones={s: "America/New_York" for s in kept})

    async def rates(start: object) -> pd.Series:
        return pd.Series(0.0001, index=priced.index)

    monkeypatch.setattr(picks_route, "fetch_close_panel", panel)
    monkeypatch.setattr(picks_route, "fetch_bill_returns", rates)
    monkeypatch.setattr(picks_route, "market_today", lambda: date(2026, 11, 30))

    async def save() -> PicksResponse:
        async with get_sessionmaker()() as session:
            return await save_picks(session, user.id, "key", picks, "model", "high")

    saved = asyncio.run(save())
    body = client.post(f"{PICKS}/record", json={"ids": [str(saved.id)]}).json()

    twin = body["twin"]
    assert twin is not None and twin["lists"] == 1
    assert {"BIG", "CHEAP", "STEADY"} <= set(bars_asked[0]), "the twin's stocks are priced"
    assert twin["total_return"] is not None and twin["claude_return"] == pytest.approx(
        body["total_return"]
    )
    assert twin["versus"] == pytest.approx(twin["claude_return"] - twin["total_return"], abs=1e-6)
    assert twin["versus_each"] == [pytest.approx(twin["versus"])]
    # Everything is sold at the end, in an account whose type was never said: taxed.
    assert body["after_tax_return"] is not None
    assert body["after_tax_return"] <= body["total_return"] + 1e-9

    # Kept with the list's outcome once its period is over, and read back alone.
    async def whole(*args: object) -> None:
        raise AssertionError("loaded whole")

    monkeypatch.setattr(picks_route, "get_picks", whole)
    again = client.post(f"{PICKS}/record", json={"ids": [str(saved.id)]}).json()
    assert again["twin"]["total_return"] == twin["total_return"]
    assert again["after_tax_return"] == body["after_tax_return"], "the trades were kept"


def _routine(
    when: datetime, candidates: list[PickCandidate], twin: PicksTwin | None
) -> PicksResponse:
    from uuid import uuid4

    picks = _picks(when, weeks=1)
    profile = picks.context.profile.model_copy(update={"recurring": True, "sell_at_end": False})
    context = picks.context.model_copy(
        update={"candidates": candidates, "profile": profile, "horizon_weeks": 1.0}
    )
    return picks.model_copy(update={"id": uuid4(), "context": context, "twin": twin})


def test_an_older_lists_twin_carries_over_its_routines_previous_twin() -> None:
    ranked = _universe(30)
    first = _routine(datetime(2026, 11, 2, 22, tzinfo=timezone.utc), ranked, None)
    # A week later the scores moved: S07 fell to 15th, still within twice the size.
    later = [
        c.model_copy(update={"composite_score": 84.5}) if c.symbol == "S07" else c for c in ranked
    ]
    second = _routine(datetime(2026, 11, 9, 22, tzinfo=timezone.utc), later, None)

    twins = chained_twins([second, first])
    assert first.id is not None and second.id is not None
    one, two = twins[first.id], twins[second.id]
    assert one is not None and two is not None
    assert one.turnover is None, "no list before the first"
    assert "S07" in {h.symbol for h in two.holdings}, "kept from the previous twin"
    assert "S07" not in {h.symbol for h in (list_twin(second) or one).holdings}, "built alone"
    assert two.turnover is not None and two.spread_cost is not None

    # A stored twin is used as it is, and the chain goes on across batches.
    chain: dict[float, PicksTwin | None] = {}
    chained_twins([first], chain)
    assert chained_twins([second], chain)[second.id] == two
    stored = PicksTwin(holdings=[TwinHolding(symbol="S00", kind="stock", weight=1.0)])
    assert chained_twins([first.model_copy(update={"twin": stored})])[first.id] == stored


def test_a_single_lists_twin_is_measured_beside_it_and_kept(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    candidates = [
        _candidate("BIG", 90.0, "Technology"),
        _candidate("CHEAP", 80.0, "Finance"),
        _candidate("STEADY", 70.0, "Consumer Staples"),
    ]
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=2 / 7)
    picks = picks.model_copy(
        update={"context": picks.context.model_copy(update={"candidates": candidates})}
    )
    priced = CLOSES.assign(VTI=[200.0, 202.0, 204.0, 206.0])

    async def panel(
        symbols: list[str], period: str, interval: str, tolerate_failures: bool = False
    ) -> ClosePanel:
        kept = [s for s in symbols if s in priced.columns]
        return ClosePanel(closes=priced[kept], timezones={s: "America/New_York" for s in kept})

    async def rates(start: object) -> pd.Series:
        return pd.Series(0.0001, index=priced.index)

    monkeypatch.setattr(picks_route, "fetch_close_panel", panel)
    monkeypatch.setattr(picks_route, "fetch_bill_returns", rates)
    monkeypatch.setattr(picks_route, "market_today", lambda: date(2026, 11, 30))

    async def save() -> PicksResponse:
        async with get_sessionmaker()() as session:
            return await save_picks(session, user.id, "key", picks, "model", "high")

    saved = asyncio.run(save())
    assert client.get(f"{PICKS}/00000000-0000-0000-0000-000000000000/twin").status_code == 404
    body = client.get(f"{PICKS}/{saved.id}/twin").json()
    twin = body["performance"]
    assert twin is not None and {p["symbol"] for p in twin["picks"]} >= {"BIG", "CHEAP"}
    record = client.post(f"{PICKS}/record", json={"ids": [str(saved.id)]}).json()
    assert twin["total_return"] == pytest.approx(record["twin"]["total_return"])
    assert body["versus"] == pytest.approx(body["claude_return"] - twin["total_return"], abs=1e-6)

    # Kept once the period is over, and read back without loading the list.
    async def whole(*args: object) -> None:
        raise AssertionError("loaded whole")

    monkeypatch.setattr(picks_route, "get_picks", whole)
    assert client.get(f"{PICKS}/{saved.id}/twin").json() == body


def test_a_lists_trades_come_from_its_plan_even_when_measured_with_checks(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=2 / 7)

    async def panel(
        symbols: list[str], period: str, interval: str, tolerate_failures: bool = False
    ) -> ClosePanel:
        kept = [s for s in symbols if s in CLOSES.columns]
        return ClosePanel(closes=CLOSES[kept], timezones={s: "America/New_York" for s in kept})

    async def rates(start: object) -> pd.Series:
        return pd.Series(0.0001, index=CLOSES.index)

    seen: list[bool] = []
    real = list_trades

    def spied(listed: PicksResponse, performance: Any) -> Any:
        seen.append(performance.include_checks)
        return real(listed, performance)

    monkeypatch.setattr(picks_route, "fetch_close_panel", panel)
    monkeypatch.setattr(picks_route, "fetch_bill_returns", rates)
    monkeypatch.setattr(picks_route, "market_today", lambda: date(2026, 11, 30))
    monkeypatch.setattr(picks_route, "list_trades", spied)

    async def save() -> PicksResponse:
        async with get_sessionmaker()() as session:
            return await save_picks(session, user.id, "key", picks, "model", "high")

    saved = asyncio.run(save())
    body = client.post(
        f"{PICKS}/record", json={"ids": [str(saved.id)], "include_checks": True}
    ).json()

    assert body["include_checks"] is True
    assert seen == [False], "the trades were written from the plan alone"


def test_a_lists_performance_carries_its_twin_so_the_list_is_loaded_once(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    candidates = [
        _candidate("BIG", 90.0, "Technology"),
        _candidate("CHEAP", 80.0, "Finance"),
        _candidate("STEADY", 70.0, "Consumer Staples"),
    ]
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=2 / 7)
    picks = picks.model_copy(
        update={"context": picks.context.model_copy(update={"candidates": candidates})}
    )
    priced = CLOSES.assign(VTI=[200.0, 202.0, 204.0, 206.0])

    async def panel(
        symbols: list[str], period: str, interval: str, tolerate_failures: bool = False
    ) -> ClosePanel:
        kept = [s for s in symbols if s in priced.columns]
        return ClosePanel(closes=priced[kept], timezones={s: "America/New_York" for s in kept})

    async def rates(start: object) -> pd.Series:
        return pd.Series(0.0001, index=priced.index)

    monkeypatch.setattr(picks_route, "fetch_close_panel", panel)
    monkeypatch.setattr(picks_route, "fetch_bill_returns", rates)
    monkeypatch.setattr(picks_route, "market_today", lambda: date(2026, 11, 30))

    async def save() -> PicksResponse:
        async with get_sessionmaker()() as session:
            return await save_picks(session, user.id, "key", picks, "model", "high")

    saved = asyncio.run(save())
    loads: list[object] = []

    async def counted(*args: Any) -> Any:
        loads.append(args)
        return await get_picks(*args)

    monkeypatch.setattr(picks_route, "get_picks", counted)
    url = f"{PICKS}/{saved.id}"
    performance = client.get(f"{url}/performance").json()
    assert len(loads) == 1, "measured with its twin, the list is loaded once"
    twin = performance["twin"]
    assert twin is not None and twin["performance"] is not None
    assert twin["claude_return"] == pytest.approx(performance["total_return"])
    assert twin["performance"]["twin"] is None
    # /twin, kept for released apps, answers the same, read back from what was kept.
    assert client.get(f"{url}/twin").json() == twin
    assert len(loads) == 1
    # Kept, both come back without loading the list.
    assert client.get(f"{url}/performance").json()["twin"] == twin
    assert len(loads) == 1
    # Adjusted by checks or carried to the next open, the twin is left to /twin.
    assert client.get(f"{url}/performance", params={"include_checks": True}).json()["twin"] is None
    assert (
        client.get(f"{url}/performance", params={"through_next_open": True}).json()["twin"] is None
    )
