"""Tests for how stored lists of Claude's picks have done: each pick's and the list's
gain since it was made, against a benchmark, until the holding period ends.

Prices are faked; the picks are stored through the picks routes with Claude faked.
"""

from datetime import date, datetime, timezone
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import picks as picks_route
from app.data.fetcher import DataFetchError
from app.data.panel import ClosePanel
from app.main import app
from app.models.picks import PickOrder, PicksHolding, PickSell, PicksResponse
from app.stats.picks_performance import ends_on, history_period, start_day, track
from tests.test_picks import PICKS, REPORT, screener  # noqa: F401

client = TestClient(app)

DAYS = pd.to_datetime(["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19"])
CLOSES = pd.DataFrame(
    {
        "BIG": [100.0, 110.0, 120.0, 130.0],
        "CHEAP": [50.0, 50.0, 45.0, 40.0],
        "STEADY": [10.0, 10.0, 10.0, 11.0],
        "SPY": [400.0, 404.0, 408.0, 412.0],
    },
    index=DAYS,
)


def _picks(generated_at: datetime, weeks: float = 52.18) -> PicksResponse:
    return PicksResponse.model_validate(
        {
            "id": "00000000-0000-0000-0000-000000000001",
            "report": REPORT.model_copy(
                update={
                    "picks": [
                        p.model_copy(update={"symbol": p.symbol.upper()}) for p in REPORT.picks
                    ]
                }
            ).model_dump(),
            "context": {
                "profile": {},
                "horizon": "1 year",
                "horizon_weeks": weeks,
                "today": "2026-11-16",
                "universe": {"securities": 1, "own": False, "has_etfs": False},
                "candidates": [],
            },
            "model": "claude-opus-5-5",
            "generated_at": generated_at.isoformat(),
        }
    )


def test_a_list_is_measured_from_the_last_close_before_it_was_made() -> None:
    # 10 a.m. Eastern on the 17th: the 17th's close came later, so the 16th's is the start.
    assert start_day(datetime(2026, 11, 17, 15, tzinfo=timezone.utc)) == date(2026, 11, 16)
    # 6 p.m. Eastern: that day's close counts.
    assert start_day(datetime(2026, 11, 17, 23, tzinfo=timezone.utc)) == date(2026, 11, 17)


def test_each_pick_and_the_list_gain_since_the_start_against_the_benchmark() -> None:
    picks = _picks(datetime(2026, 11, 17, 15, tzinfo=timezone.utc))

    result = track(picks, CLOSES, "SPY", date(2026, 11, 19))

    gains = {p.symbol: p.gain for p in result.picks}
    assert gains["BIG"] == pytest.approx(0.3) and gains["CHEAP"] == pytest.approx(-0.2)
    assert gains["VTI"] is None, "no prices for it"
    # BIG 0.5, CHEAP 0.25, STEADY 0.15 of the 0.9 priced.
    expected = (0.5 * 0.3 + 0.25 * -0.2 + 0.15 * 0.1) / 0.9
    assert result.total_return == pytest.approx(expected, abs=1e-6)
    assert result.benchmark_return == pytest.approx(0.03)
    assert result.excess_return == pytest.approx(expected - 0.03, abs=1e-6)
    assert result.start == date(2026, 11, 16) and result.as_of == date(2026, 11, 19)
    assert result.series[0].picks == 0 and result.series[-1].picks == pytest.approx(
        expected, abs=1e-6
    )
    assert not result.ended and result.notice is not None and "VTI" in result.notice


def test_tracking_stops_when_the_holding_period_ends() -> None:
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=2 / 7)  # two days

    result = track(picks, CLOSES, "SPY", date(2026, 11, 30))

    assert result.ended and result.ends_on == ends_on(picks) == date(2026, 11, 18)
    assert result.as_of == date(2026, 11, 18), "the 19th is after the period"
    assert {p.symbol: p.gain for p in result.picks}["BIG"] == pytest.approx(0.2)


def test_the_history_reaches_back_before_the_oldest_list() -> None:
    assert history_period(date(2026, 11, 1), date(2026, 11, 19)) == "1mo"
    assert history_period(date(2025, 1, 1), date(2026, 11, 19)) == "2y"
    assert history_period(date(2018, 1, 1), date(2026, 11, 19)) == "10y"


def _priced(monkeypatch: pytest.MonkeyPatch, asked: list[list[str]] | None = None) -> None:
    async def closes(
        symbols: list[str], period: str, interval: str, tolerate_failures: bool = False
    ) -> ClosePanel:
        if asked is not None:
            asked.append(symbols)
        kept = [s for s in symbols if s in CLOSES.columns]
        return ClosePanel(closes=CLOSES[kept], timezones={s: "America/New_York" for s in kept})

    monkeypatch.setattr(picks_route, "fetch_close_panel", closes)


def test_saved_picks_are_listed_with_how_they_did(
    screener: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    made = client.post(PICKS, json={}).json()
    asked: list[list[str]] = []
    _priced(monkeypatch, asked)

    listed = client.get(f"{PICKS}/performance", params={"benchmark": "QQQ"})
    detail = client.get(f"{PICKS}/{made['id']}/performance")
    unknown = client.get(f"{PICKS}/00000000-0000-0000-0000-000000000009/performance")

    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["benchmark_name"] == "Nasdaq-100 (QQQ)"
    assert body["items"][0]["id"] == made["id"] and not body["items"][0]["ended"]
    assert body["items"][0]["symbols"] == ["BIG", "CHEAP", "STEADY", "VTI"]
    assert asked[0][-1] == "QQQ"
    assert detail.status_code == 200, detail.text
    assert detail.json()["benchmark"] == "SPY" and len(detail.json()["picks"]) == 4
    assert unknown.status_code == 404
    assert body["items"][0]["scope"] == "portfolio"

    # One switch sets every list, and a list chosen apart is measured the other way.
    flipped = client.get(
        f"{PICKS}/performance", params={"scope": "picks", "other_scope": [made["id"]]}
    )
    record = client.post(
        f"{PICKS}/record", json={"ids": [made["id"]], "scope": "picks", "other_scope": []}
    )

    assert flipped.json()["scope"] == "picks"
    assert flipped.json()["items"][0]["scope"] == "portfolio"
    assert record.status_code == 200, record.text
    assert record.json()["scope"] == "picks"


def test_saved_picks_stay_listed_when_they_cannot_be_priced(
    screener: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    client.post(PICKS, json={})

    async def down(*args: object, **kwargs: object) -> ClosePanel:
        raise DataFetchError("Every key refused.")

    monkeypatch.setattr(picks_route, "fetch_close_panel", down)
    listed = client.get(f"{PICKS}/performance").json()

    assert len(listed["items"]) == 1 and listed["items"][0]["total_return"] is None
    assert "could not be priced" in listed["notice"]


def test_a_list_counts_its_picks_that_beat_the_benchmark_and_its_drawdown() -> None:
    picks = _picks(datetime(2026, 11, 17, 15, tzinfo=timezone.utc))

    stats = track(picks, CLOSES, "SPY", date(2026, 11, 19)).stats

    assert stats is not None
    # BIG +30% and STEADY +10% beat SPY's +3%; CHEAP fell 20%.
    assert (stats.beat_benchmark, stats.priced) == (2, 3)
    assert (stats.best_symbol, stats.worst_symbol) == ("BIG", "CHEAP")
    assert stats.picks.trading_days == 3 and stats.picks.max_drawdown is not None
    assert stats.picks.sharpe_ratio is None, "three days are too few for a ratio"
    assert stats.benchmark is not None and stats.benchmark.max_drawdown == 0


def test_ratios_need_a_month_of_days_and_measure_against_cash_and_the_benchmark() -> None:
    from app.stats.picks_stats import MIN_RATIO_DAYS, risk_stats

    days = pd.bdate_range("2026-01-02", periods=60)
    bench = pd.Series([0.01 if i % 2 else -0.005 for i in range(60)], index=days)
    doubled = bench * 2

    short = risk_stats(doubled.iloc[: MIN_RATIO_DAYS - 1])
    stats = risk_stats(doubled, pd.Series(0.0001, index=days), bench)

    assert short.sharpe_ratio is None and short.max_drawdown is not None
    assert stats.beta == pytest.approx(2.0)
    assert stats.volatility == pytest.approx(float(doubled.std(ddof=1)) * 252**0.5)
    excess = doubled - 0.0001
    assert stats.sharpe_ratio == pytest.approx(
        float(excess.mean() / doubled.std(ddof=1)) * 252**0.5
    )
    assert stats.information_ratio is not None and stats.information_ratio > 0


def test_lists_one_after_another_chain_and_overlapping_ones_are_blended() -> None:
    from app.stats.picks_stats import blended_returns

    first = pd.Series([0.01, 0.02], index=pd.to_datetime(["2026-11-16", "2026-11-17"]))
    second = pd.Series([0.03, -0.01], index=pd.to_datetime(["2026-11-17", "2026-11-18"]))

    blended = blended_returns([first, second])

    assert list(blended) == pytest.approx([0.01, 0.025, -0.01])


def test_chosen_lists_are_measured_as_one_record(
    screener: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    made = client.post(PICKS, json={}).json()
    _priced(monkeypatch)

    found = client.post(f"{PICKS}/record", json={"ids": [made["id"]], "benchmark": "SPY"})
    unknown = client.post(f"{PICKS}/record", json={"ids": ["00000000-0000-0000-0000-000000000009"]})

    assert found.status_code == 200, found.text
    body = found.json()
    assert body["lists"] == 1 and body["benchmark_name"]
    assert unknown.status_code == 404


MARKET = {"order_type": "market", "time_in_force": "day", "if_unfilled": "skip"}
OPENS = {
    "BIG": [100.0, 105.0, 115.0, 125.0],
    "CHEAP": [50.0, 48.0, 50.0, 45.0],
    "STEADY": [10.0, 10.0, 10.0, 10.5],
    "OLD": [20.0, 19.0, 18.0, 18.0],
    "SPY": [400.0, 402.0, 406.0, 410.0],
}
WITH_OLD = CLOSES.assign(OLD=[20.0, 18.0, 18.0, 18.0])


def _daily_bars(symbols: list[str]) -> dict[str, pd.DataFrame]:
    bars = {}
    for symbol in symbols:
        close = WITH_OLD[symbol]
        opened = pd.Series(OPENS[symbol], index=DAYS)
        bars[symbol] = pd.DataFrame(
            {
                "Open": opened,
                "High": pd.concat([opened, close], axis=1).max(axis=1),
                "Low": pd.concat([opened, close], axis=1).min(axis=1),
                "Close": close,
            }
        )
    return bars


def _with_orders(picks: PicksResponse, **context: Any) -> PicksResponse:
    """``picks`` with a market order on every pick, placed for the 17th's open, and the
    context changed by ``context``."""
    order = {**MARKET, "cancel_after": "2026-11-17"}
    report = picks.report.model_copy(
        update={
            "picks": [
                p.model_copy(update={"order": PickOrder.model_validate(order)})
                for p in picks.report.picks
            ],
            "sells": context.pop("sells", []),
        }
    )
    return picks.model_copy(
        update={"report": report, "context": picks.context.model_copy(update=context)}
    )


def test_the_benchmark_goes_in_when_the_picks_orders_do() -> None:
    # Made after Monday's close: the market orders fill at Tuesday's open, and so does
    # the benchmark's money, not at Monday's close.
    picks = _with_orders(_picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc)))

    result = track(picks, WITH_OLD, "SPY", date(2026, 11, 19), _daily_bars(["BIG", "SPY"]))

    found = {p.symbol: p for p in result.picks}
    assert found["BIG"].gain == pytest.approx(130 / 105 - 1, abs=1e-6)
    # CHEAP and STEADY have no bars, so they count from Monday's close, and that share of
    # the benchmark does too.
    from_close = (0.25 + 0.15) / 0.9
    expected = from_close * (412 / 400) + (1 - from_close) * (412 / 402) - 1
    assert result.benchmark_return == pytest.approx(expected, abs=1e-6)


def test_a_rebuild_counts_what_was_held_from_the_close_whether_kept_or_sold() -> None:
    sell = PickSell(
        symbol="OLD",
        name="Old Co.",
        action="sell",
        target_weight=0,
        reason="Not among the picks.",
        order_type="market",
        time_in_force="day",
        cancel_after=date(2026, 11, 17),
    )
    holdings = [
        PicksHolding(symbol="BIG", shares=5, accounts=["One: 5"], value=500.0, price=100.0),
        PicksHolding(symbol="CHEAP", shares=2, accounts=["One: 2"], value=100.0, price=50.0),
        PicksHolding(symbol="OLD", shares=10, accounts=["One: 10"], value=200.0, price=20.0),
    ]
    picks = _with_orders(
        _picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc)),
        rebuild=True,
        portfolio_value=1000.0,
        holdings=holdings,
        sells=[sell],
    )
    bars = _daily_bars(["BIG", "CHEAP", "STEADY", "OLD", "SPY"])

    result = track(picks, WITH_OLD, "SPY", date(2026, 11, 19), bars)

    found = {p.symbol: p for p in result.picks}
    # BIG was held at its weight: no order, counted from Monday's close, the gap included.
    assert found["BIG"].gain == pytest.approx(0.3) and found["BIG"].status == "held"
    assert "Already held" in (found["BIG"].note or "")
    # CHEAP: 10% of the money was held (from the close), 15% bought at Tuesday's open.
    cheap = 0.4 * (40 / 50) + 0.6 * (40 / 48) - 1
    assert found["CHEAP"].gain == pytest.approx(cheap, abs=1e-6)
    assert "40% of it was already held" in (found["CHEAP"].note or "")
    # OLD, 20% of the money, sold at Tuesday's open: its move from Monday's close counts.
    sold = 0.2 * (19 / 20 - 1)
    expected = (0.5 * 0.3 + 0.25 * cheap + 0.15 * 0.1) / 0.9 + sold
    assert result.total_return == pytest.approx(expected, abs=1e-6)
    assert result.series[-1].picks == pytest.approx(expected, abs=1e-6)
    assert "OLD" in (result.notice or "")
    from_close = (0.5 + 0.25 * 0.4) / 0.9 + 0.2
    bench = from_close * (412 / 400) + (1 - from_close) * (412 / 402) - 1
    assert result.benchmark_return == pytest.approx(bench, abs=1e-6)
    assert result.rebuild and result.sales_return == pytest.approx(sold)

    # Counting only what Claude said to hold leaves the sale out, of the benchmark too.
    only = track(picks, WITH_OLD, "SPY", date(2026, 11, 19), bars, scope="picks")

    assert only.scope == "picks" and only.sales_return == pytest.approx(sold)
    assert only.total_return == pytest.approx(expected - sold, abs=1e-6)
    assert only.series[-1].picks == pytest.approx(expected - sold, abs=1e-6)
    assert "left out" in (only.notice or "")
    held = (0.5 + 0.25 * 0.4) / 0.9
    bench = held * (412 / 400) + (1 - held) * (412 / 402) - 1
    assert only.benchmark_return == pytest.approx(bench, abs=1e-6)


def test_a_sell_limit_fills_at_the_limit_or_at_market_after_it_is_canceled() -> None:
    from app.stats.picks_orders import replay_sale

    bars = _daily_bars(["OLD"])["OLD"]
    limit = {
        "symbol": "OLD",
        "name": "Old Co.",
        "action": "sell",
        "target_weight": 0,
        "reason": "Not among the picks.",
        "order_type": "limit",
        "time_in_force": "gtc",
    }
    reached = PickSell.model_validate({**limit, "limit_price": 19.0, "cancel_after": "2026-11-18"})
    missed = PickSell.model_validate({**limit, "limit_price": 25.0, "cancel_after": "2026-11-18"})
    first, finish = date(2026, 11, 17), date(2026, 11, 19)

    assert replay_sale(reached, bars, first, finish) == (date(2026, 11, 17), 19.0)
    assert replay_sale(missed, bars, first, finish) == (date(2026, 11, 19), 18.0)
    assert replay_sale(missed, bars, first, date(2026, 11, 18)) is None


def test_a_buy_paid_for_by_a_later_sale_counts_from_the_day_the_sale_filled() -> None:
    # The whole portfolio is OLD, sold with a limit at $20 that never fills, so it sells
    # at market on Thursday the 19th; the buys placed on the 17th have no money until then.
    sell = PickSell(
        symbol="OLD",
        name="Old Co.",
        action="sell",
        target_weight=0,
        reason="Not among the picks.",
        order_type="limit",
        limit_price=20.0,
        time_in_force="gtc",
        good_for_days=2,
        cancel_after=date(2026, 11, 18),
    )
    holdings = [
        PicksHolding(
            symbol="OLD", shares=50, accounts=["One: 50"], value=1000.0, price=20.0, weight=1.0
        )
    ]
    picks = _with_orders(
        _picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc)),
        rebuild=True,
        portfolio_value=1000.0,
        cash=0.0,
        holdings=holdings,
        sells=[sell],
    )
    bars = _daily_bars(["BIG", "CHEAP", "STEADY", "OLD", "SPY"])

    result = track(picks, WITH_OLD, "SPY", date(2026, 11, 19), bars)

    found = {p.symbol: p for p in result.picks}
    # Every buy waited for the sale, so each counts from the open on the 19th.
    assert found["BIG"].gain == pytest.approx(130 / 125 - 1, abs=1e-6)
    assert found["STEADY"].gain == pytest.approx(11 / 10.5 - 1, abs=1e-6)
    assert "came from sales that filled on Nov 19" in (found["BIG"].note or "")

    # With the cash on hand, nothing waits.
    funded = picks.model_copy(update={"context": picks.context.model_copy(update={"cash": 1000.0})})
    found = {p.symbol: p for p in track(funded, WITH_OLD, "SPY", date(2026, 11, 19), bars).picks}
    assert found["BIG"].gain == pytest.approx(130 / 105 - 1, abs=1e-6)
