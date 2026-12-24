"""Tests for the peer table: choosing a stock's competitors, their figures, the route,
its load estimate, and the stock report's waits that allow for it."""

import asyncio
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.stats.evidence import reading_seconds, report_articles
from app.api.v1.endpoints import peers as peers_route
from app.api.v1.endpoints import research
from app.core.credentials import ProviderKeys, use_provider_keys
from app.data import estimates
from app.data import peers as peers_data
from app.data.fetcher import ProviderNotConfiguredError, ProviderPlanError
from app.db.screener import finish_run, replace_universe, start_run
from app.db.session import get_sessionmaker
from app.main import app
from app.models.metrics import CompanyMetrics, KeyMetrics
from app.models.peers import ListedPeer, us_peer_symbol
from app.models.screener import ScreenedStock
from app.stats.peers import LISTED_FIRST, PEER_TABLE_SIZE, choose_peers, size_distance

client = TestClient(app)


def _stock(symbol: str, cap: float, industry: str = "Beverages", **metrics: Any) -> ScreenedStock:
    """A company in ``industry`` worth ``cap``, with its own CIK."""
    fields: dict[str, Any] = {
        "symbol": symbol,
        "name": f"{symbol} Inc.",
        "exchange": "NYSE",
        "cik": abs(hash(symbol)) % 10**9,
        "market_cap_source": "provider",
        "market_cap_rank": 1,
        "price": 50.0,
        "market_cap": cap,
        "avg_dollar_volume": 1e7,
        "sector": "Consumer Defensive",
        "industry": industry,
    }
    return ScreenedStock(**(fields | metrics))


def test_us_peer_symbols_keep_share_classes_and_drop_listings_abroad() -> None:
    assert us_peer_symbol("brk.b") == "BRK-B"
    assert us_peer_symbol("PEP") == "PEP"
    assert us_peer_symbol("002241.SZ") is None
    assert us_peer_symbol("^GSPC") is None
    assert us_peer_symbol(" ") is None


def test_fmp_peers_keep_us_listings_once_with_their_size() -> None:
    payload = [
        {"symbol": "PEP", "companyName": "PepsiCo, Inc.", "mktCap": 2e11},
        {"symbol": "002241.SZ", "companyName": "Goertek", "mktCap": 7e10},
        {"symbol": "PEP", "companyName": "PepsiCo again", "mktCap": 1},
        {"symbol": "BRK-B", "companyName": " ", "mktCap": None},
        "junk",
    ]
    assert peers_data._listed(payload) == [
        ListedPeer(symbol="PEP", name="PepsiCo, Inc.", market_cap=2e11),
        ListedPeer(symbol="BRK-B", name=None, market_cap=None),
    ]


def test_size_distance_is_symmetric_in_ratio() -> None:
    assert size_distance(200.0, 100.0) == pytest.approx(size_distance(50.0, 100.0))
    assert size_distance(None, 100.0) == float("inf")


def test_peers_listed_by_both_providers_come_first_then_the_nearest_in_size() -> None:
    own_cap = 100e9
    industry = [_stock(f"I{i}", own_cap * (1 + i)) for i in range(10)]
    screened = {stock.symbol: stock for stock in industry}
    screened["KOB"] = _stock("KOB", 1e9, cik=42)  # The stock's other share class.
    chosen = choose_peers(
        "KO",
        own_cap,
        industry,
        finnhub=["KO", "PEP", "TINY", "KOB", "I3"],
        fmp=[
            ListedPeer(symbol="PEP", market_cap=200e9),
            ListedPeer(symbol="NEAR", market_cap=90e9),
            ListedPeer(symbol="TINY2", market_cap=1e9),
        ],
        screened=screened,
        own_cik=42,
    )

    symbols = [peer.symbol for peer in chosen]
    assert len(chosen) == PEER_TABLE_SIZE
    # PEP is listed by both; NEAR is the listed company nearest in size; I3, also in the
    # screener's industry, says so; the other share class and the stock itself are left out.
    assert symbols[:LISTED_FIRST] == ["PEP", "NEAR", "I3", "TINY2"]
    assert chosen[0].reasons == ("finnhub", "fmp")
    assert chosen[2].reasons == ("industry", "finnhub")
    assert "KO" not in symbols and "KOB" not in symbols
    # The rest are the screener's stocks of the same industry nearest in size.
    assert symbols[LISTED_FIRST:] == ["I0", "I1"]
    assert all(peer.reasons == ("industry",) for peer in chosen[LISTED_FIRST:])


def test_listed_peers_fill_in_when_the_screener_has_too_few() -> None:
    chosen = choose_peers(
        "KO",
        None,
        [],
        finnhub=["A", "B", "C", "D", "E", "F", "G"],
        fmp=[],
        screened={},
    )
    assert [peer.symbol for peer in chosen] == ["A", "B", "C", "D", "E", "F"]


def _store_universe(stocks: list[ScreenedStock]) -> None:
    async def run() -> None:
        async with get_sessionmaker()() as session:
            await replace_universe(session, stocks)
            run_id = await start_run(session)
            await finish_run(
                session, run_id, stocks=len(stocks), prices_as_of=date(2026, 11, 30), licensed=True
            )

    asyncio.run(run())


def test_the_route_takes_figures_from_the_screener_then_finnhub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Peers the screener holds cost no request; one it lacks gets Finnhub's figures, and
    one Finnhub cannot give keeps FMP's market cap, with a notice."""
    _store_universe(
        [
            _stock("KO", 300e9, net_margin=0.25, pe_ratio=25.0),
            _stock("PEP", 200e9, pe_ratio=-3.0),
            *(_stock(f"I{i}", 50e9 * (i + 1)) for i in range(10)),
        ]
    )

    async def company(symbol: str) -> CompanyMetrics:
        return CompanyMetrics(symbol=symbol, metrics=KeyMetrics(), peers=["PEP", "MNST"])

    async def fmp(symbol: str) -> list[ListedPeer]:
        return [ListedPeer(symbol="CELH", name="Celsius", market_cap=8e9)]

    asked: list[str] = []

    async def key_metrics(symbol: str) -> KeyMetrics:
        asked.append(symbol)
        if symbol == "CELH":
            raise ProviderPlanError("Not on this plan.")
        return KeyMetrics(market_cap=60e9, pe_ttm=30.0, return_52_week=0.1, beta=0.9)

    monkeypatch.setattr(peers_route, "fetch_company_metrics", company)
    monkeypatch.setattr(peers_route, "fetch_fmp_peers", fmp)
    monkeypatch.setattr(peers_route, "fetch_key_metrics", key_metrics)
    monkeypatch.setattr(peers_route, "finnhub_key", lambda: "finnhub-key")

    body = client.get("/api/v1/stocks/ko/peers").json()

    rows = {row["symbol"]: row for row in body["rows"]}
    assert body["rows"][0]["symbol"] == "KO" and body["rows"][0]["subject"] is True
    assert body["industry"] == "Beverages" and body["screener_as_of"] == "2026-11-30"
    assert len(body["rows"]) == 1 + PEER_TABLE_SIZE
    assert rows["KO"]["source"] == "screener" and rows["KO"]["net_margin"] == 0.25
    # A loss leaves the P/E out rather than showing a negative multiple.
    assert rows["PEP"]["source"] == "screener" and rows["PEP"]["pe_ratio"] is None
    assert rows["PEP"]["reasons"] == ["industry", "finnhub"]
    assert rows["MNST"]["source"] == "finnhub" and rows["MNST"]["return_1y"] == 0.1
    assert rows["CELH"] == rows["CELH"] | {"source": "fmp", "market_cap": 8e9, "name": "Celsius"}
    assert sorted(asked) == ["CELH", "MNST"]
    assert "CELH" in body["notice"]
    caps = [row["market_cap"] for row in body["rows"][1:]]
    assert caps == sorted(caps, reverse=True)


def test_the_route_says_where_peers_come_from_when_there_are_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_key(symbol: str) -> object:
        raise ProviderNotConfiguredError("No key.")

    monkeypatch.setattr(peers_route, "fetch_company_metrics", no_key)
    monkeypatch.setattr(peers_route, "fetch_fmp_peers", no_key)
    monkeypatch.setattr(peers_route, "finnhub_key", lambda: "a key")
    keyed = client.get("/api/v1/stocks/KO/peers")
    assert keyed.json()["notice"] == "No peers were found for KO.", "it has the keys already"
    monkeypatch.setattr(peers_route, "finnhub_key", lambda: None)
    monkeypatch.setattr(peers_route, "fmp_key", lambda: None)

    response = client.get("/api/v1/stocks/KO/peers")

    assert response.status_code == 200
    body = response.json()
    assert [row["symbol"] for row in body["rows"]] == ["KO"]
    assert body["rows"][0]["source"] == "none"
    assert "Finnhub or FMP key" in body["notice"]


@pytest.mark.asyncio
async def test_the_estimate_counts_fmps_list_and_each_peers_finnhub_figures() -> None:
    use_provider_keys(ProviderKeys(fmp=SecretStr("fmp-key-1234"), finnhub=SecretStr("fh-key-1234")))

    requests, _, _ = await estimates.estimate([("peers", ["KO"], "1y", "1d")])

    assert requests["fmp"] == 1
    assert requests["finnhub"] == peers_route.PEER_FINNHUB_REQUESTS


@pytest.mark.parametrize(
    ("sent", "needed", "offered", "complete_at"),
    [
        # Room in this minute: only the articles a minute's wait reads are added.
        (0, 30, [0, 60], 0),
        # The minute is mostly spent: one more minute of waiting gets everything.
        (40, 30, [0, 60], 60),
        # Twice the plan's minute, after a busy one: two more minutes.
        (55, 100, [0, 60, 120], 120),
    ],
)
def test_report_waits_offer_only_what_can_add_something(
    monkeypatch: pytest.MonkeyPatch,
    sent: int,
    needed: int,
    offered: list[int],
    complete_at: int,
) -> None:
    async def sent_now(api_key: str) -> int:
        return sent

    async def requests(symbol: str, today: date) -> int:
        return needed

    monkeypatch.setattr(research, "finnhub_key", lambda: "finnhub-key")
    monkeypatch.setattr(research, "finnhub_requests_per_minute", lambda api_key: 55)
    monkeypatch.setattr(research, "finnhub_sent_this_minute", sent_now)
    monkeypatch.setattr(research, "report_finnhub_requests", requests)

    plans = client.get("/api/v1/stocks/KO/analysis/wait-plans").json()["choices"]

    assert [plan["wait_seconds"] for plan in plans if plan["adds"]] == offered
    first_complete = next(plan for plan in plans if plan["complete"])
    assert first_complete["wait_seconds"] == complete_at
    # Waiting adds about half a minute for the next minute, then a minute each.
    extra = 0 if complete_at == 0 else 30 + 60 * (complete_at // 60 - 1)
    reading = reading_seconds(report_articles(complete_at))
    assert first_complete["estimated_seconds"] == research.REPORT_GATHER_SECONDS + extra + reading
    assert all(plan["estimated_seconds"] is not None for plan in plans)


def test_without_finnhub_no_wait_adds_anything(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(research, "finnhub_key", lambda: None)

    body = client.get("/api/v1/stocks/KO/analysis/wait-plans").json()

    assert body["per_minute"] is None
    assert [plan["wait_seconds"] for plan in body["choices"] if plan["adds"]] == [0]
