"""Tests for how stored lists of Claude's picks have done: each pick's and the list's
gain since it was made, against a benchmark, until the holding period ends.

Prices are faked; the picks are stored through the picks routes with Claude faked.
"""

from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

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
    # The chart starts at the stake, nothing gained, as one list's does.
    if body["series"]:
        assert body["series"][0]["picks"] == 0.0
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


def test_a_holding_kept_or_trimmed_is_never_bought_again() -> None:
    """BIG held at 70% and picked at 50% (trimmed), CHEAP held at its 25% (kept as it is):
    neither is bought, so a limit far under the price, which never fills, changes nothing."""
    never = {**MARKET, "order_type": "limit", "limit_price": 1.0, "if_unfilled": "skip"}
    holdings = [
        PicksHolding(symbol="BIG", shares=7, accounts=["One: 7"], value=700.0, price=100.0),
        PicksHolding(symbol="CHEAP", shares=5, accounts=["One: 5"], value=250.0, price=50.0),
    ]
    picks = _with_orders(
        _picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc)),
        rebuild=True,
        portfolio_value=1000.0,
        holdings=holdings,
    )
    report = picks.report.model_copy(
        update={
            "picks": [
                p.model_copy(update={"order": PickOrder.model_validate(never), "no_order": True})
                for p in picks.report.picks
            ]
        }
    )
    picks = picks.model_copy(update={"report": report})

    result = track(
        picks, CLOSES, "SPY", date(2026, 11, 19), _daily_bars(["BIG", "CHEAP", "STEADY", "SPY"])
    )

    found = {p.symbol: p for p in result.picks}
    for symbol in ("BIG", "CHEAP"):
        assert found[symbol].status == "held", symbol
        assert "Already held" in (found[symbol].note or ""), symbol
    assert found["STEADY"].status != "held", "a pick not held waits on its limit"


def _cheap_stopped(holding_value: float, weeks: float = 52.18) -> PicksResponse:
    """A rebuild holding ``holding_value`` of CHEAP in a $1,000 portfolio, its pick (a
    quarter of the money) guarded by a stop-loss at $46, which CHEAP falls through on the
    18th (its low that day is $45)."""
    picks = _with_orders(
        _picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc), weeks=weeks),
        rebuild=True,
        portfolio_value=1000.0,
        holdings=[
            PicksHolding(
                symbol="CHEAP",
                shares=holding_value / 50,
                accounts=["One"],
                value=holding_value,
                price=50.0,
            )
        ],
    )
    report = picks.report.model_copy(
        update={
            "picks": [
                (
                    p.model_copy(update={"order": p.order.model_copy(update={"stop_loss": 46.0})})
                    if p.symbol == "CHEAP" and p.order is not None
                    else p
                )
                for p in picks.report.picks
            ]
        }
    )
    return picks.model_copy(update={"report": report})


def test_a_kept_pick_is_sold_by_its_stop_loss_mid_week() -> None:
    bars = _daily_bars(["BIG", "CHEAP", "STEADY", "SPY"])

    # Held at its whole weight: no order, but the list's stop-loss still watches it.
    whole = track(_cheap_stopped(250.0), CLOSES, "SPY", date(2026, 11, 19), bars)
    cheap = {p.symbol: p for p in whole.picks}["CHEAP"]

    assert cheap.status == "sold" and cheap.sold_by == "stop_loss"
    assert cheap.sold_on == date(2026, 11, 18)
    assert cheap.gain == pytest.approx(46 / 50 - 1), "not the 20% fall to the 19th's close"
    assert cheap.latest_price == pytest.approx(46.0)
    assert "Already held" in (cheap.note or "") and "stop-loss sold it Nov 18" in (cheap.note or "")
    assert whole.order_cost is not None, "the other picks' orders are still costed"

    # 40% held: that part from Monday's close, the rest bought at Tuesday's open, $48, both
    # sold at $46 on the 18th.
    part = track(_cheap_stopped(100.0), CLOSES, "SPY", date(2026, 11, 19), bars)
    cheap = {p.symbol: p for p in part.picks}["CHEAP"]

    assert cheap.status == "sold" and cheap.sold_on == date(2026, 11, 18)
    assert cheap.gain == pytest.approx(0.4 * 46 / 50 + 0.6 * 46 / 48 - 1, abs=1e-6)
    assert "stop-loss sold that part Nov 18 at $46.00" in (cheap.note or "")


def test_a_kept_part_an_exit_sold_stays_in_cash_to_the_next_open() -> None:
    bars = _daily_bars(["BIG", "CHEAP", "STEADY", "SPY"])
    # CHEAP bounces to $50 at the open after the period, which ends on the 18th.
    bars["CHEAP"].loc[pd.Timestamp("2026-11-19"), "Open"] = 50.0

    for held in (250.0, 100.0):
        result = track(
            _cheap_stopped(held, weeks=2 / 7),
            CLOSES,
            "SPY",
            date(2026, 11, 20),
            bars,
            through_next_open=True,
        )
        cheap = {p.symbol: p for p in result.picks}["CHEAP"]
        before = track(_cheap_stopped(held, weeks=2 / 7), CLOSES, "SPY", date(2026, 11, 20), bars)

        assert result.next_open == date(2026, 11, 19)
        assert cheap.status == "sold"
        assert cheap.gain == pytest.approx(
            {p.symbol: p for p in before.picks}["CHEAP"].gain, abs=1e-9
        )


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


def _opening_bars(gaps: dict[str, float]) -> dict[str, pd.DataFrame]:
    """Bars for every column of ``CLOSES``, each opening at the last close but on the 19th,
    which opens ``gaps[symbol]`` times the 18th's close."""
    bars = {}
    for symbol in CLOSES.columns:
        close = CLOSES[symbol]
        opened = close.shift(1).fillna(close)
        opened.iloc[-1] = close.iloc[-2] * gaps.get(symbol, 1.0)
        bars[symbol] = pd.DataFrame({"Open": opened, "High": close, "Low": close, "Close": close})
    return bars


def test_a_list_can_be_measured_to_the_open_after_its_period() -> None:
    # Two days from the 16th's close: the period ends with the 18th's close.
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=2 / 7)
    bars = _opening_bars({"BIG": 1.05, "SPY": 1.01})

    off = track(picks, CLOSES, "SPY", date(2026, 11, 20), bars)
    on = track(picks, CLOSES, "SPY", date(2026, 11, 20), bars, through_next_open=True)

    assert off.as_of == date(2026, 11, 18) and not off.through_next_open and off.next_open is None
    assert on.through_next_open and on.next_open == date(2026, 11, 19)
    assert on.as_of == date(2026, 11, 19)
    gains = {p.symbol: p.gain for p in on.picks}
    # BIG closed the 18th at 120 and opened the 19th at 126; the rest opened flat.
    assert gains["BIG"] == pytest.approx(0.26) and gains["CHEAP"] == pytest.approx(-0.1)
    assert {p.symbol: p.latest_price for p in on.picks}["BIG"] == pytest.approx(126.0)
    assert on.benchmark_return == pytest.approx(408 * 1.01 / 400 - 1)
    expected = (0.5 * 0.26 + 0.25 * -0.1 + 0.15 * 0.0) / 0.9
    assert on.total_return == pytest.approx(expected, abs=1e-6)
    assert off.total_return == pytest.approx((0.5 * 0.2 - 0.25 * 0.1) / 0.9, abs=1e-6)
    assert on.notice is not None and "has not happened" not in on.notice


def test_the_next_open_still_to_come_measures_to_the_last_close() -> None:
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=2 / 7)
    bars = _opening_bars({"BIG": 1.05})

    early = track(picks, CLOSES, "SPY", date(2026, 11, 18), bars, through_next_open=True)
    # The 19th has come, but no bar prices its open yet.
    unpriced = {s: frame.iloc[:-1] for s, frame in bars.items()}
    later = track(picks, CLOSES, "SPY", date(2026, 11, 19), unpriced, through_next_open=True)

    for result in (early, later):
        assert result.through_next_open and result.next_open is None
        assert {p.symbol: p.gain for p in result.picks}["BIG"] == pytest.approx(0.2)
        assert "The next open, on Nov 19, has not happened yet" in (result.notice or "")
    assert "has no prices yet" in (later.notice or "")


def test_a_sale_still_open_at_the_end_is_measured_to_the_next_open() -> None:
    picks = _with_orders(
        _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=2 / 7),
        rebuild=True,
        portfolio_value=1000.0,
        holdings=[PicksHolding(symbol="OLD", shares=10, accounts=["Main: 10"], value=200.0)],
        sells=[
            PickSell(
                symbol="OLD",
                name="Old",
                action="sell",
                target_weight=0.0,
                reason="r",
                order_type="limit",
                limit_price=30.0,
                time_in_force="gtc",
                good_for_days=5,
                cancel_after=date(2026, 11, 20),
            )
        ],
    )
    bars = _daily_bars(["BIG", "CHEAP", "STEADY", "OLD", "SPY"])
    bars["OLD"].loc[pd.Timestamp("2026-11-19"), "Open"] = 18.0 * 1.1

    off = track(picks, WITH_OLD, "SPY", date(2026, 11, 20), bars)
    on = track(picks, WITH_OLD, "SPY", date(2026, 11, 20), bars, through_next_open=True)

    # OLD's limit never filled by the 18th: 20 to 18, then to the 19th's open, 19.80.
    assert off.sales_return == pytest.approx(0.2 * (18 / 20 - 1), abs=1e-6)
    assert on.sales_return == pytest.approx(0.2 * (19.8 / 20 - 1), abs=1e-6)


def test_the_next_open_is_asked_of_one_list_and_refused_in_the_record(
    screener: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    made = client.post(PICKS, json={}).json()
    _priced(monkeypatch)

    refused = client.post(f"{PICKS}/record", json={"ids": [made["id"]], "through_next_open": True})
    detail = client.get(f"{PICKS}/{made['id']}/performance", params={"through_next_open": True})
    plain = client.get(f"{PICKS}/{made['id']}/performance")

    assert refused.status_code == 422, "the record would count the next open twice"
    assert detail.status_code == 200, detail.text
    assert detail.json()["through_next_open"] is True and detail.json()["next_open"] is None
    assert "has not happened yet" in detail.json()["notice"]
    assert plain.json()["through_next_open"] is False


def test_the_record_adds_up_the_lists_order_costs() -> None:
    from app.stats.picks_performance import measure, record

    first = _picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc))
    order = PickOrder.model_validate(
        {
            "order_type": "limit",
            "limit_price": 50.0,
            "time_in_force": "gtc",
            "good_for_days": 2,
            "if_unfilled": "skip",
            "cancel_after": "2026-11-18",
        }
    )
    report = first.report.model_copy(
        update={
            "picks": [
                p.model_copy(update={"order": order}) if p.symbol == "BIG" else p
                for p in first.report.picks
            ]
        }
    )
    first = first.model_copy(update={"report": report})
    second = first.model_copy(update={"id": "00000000-0000-0000-0000-000000000002"})
    bars = _opening_bars({})

    measured = [measure(p, CLOSES, "SPY", date(2026, 11, 19), bars) for p in (first, second)]
    result = record(measured, "SPY")

    one = measured[0][0]
    assert one.order_cost is not None and one.order_cost < 0
    assert result.order_cost == pytest.approx(2 * one.order_cost, abs=1e-6)
    assert len(result.order_costs) == 2
    assert result.idle_sessions == pytest.approx(
        (one.idle_money or 0) * (one.idle_sessions or 0), abs=0.01
    )


# Planned turnover.


def _rebuild(
    held: dict[str, float], picked: dict[str, float], cash: float = 0.0, money_market: str = ""
) -> PicksResponse:
    """A rebuild of a $1,000 portfolio holding ``held`` (weights) and ``cash`` dollars,
    into ``picked`` (weights); ``money_market`` names a holding that counts as cash."""
    picks = _picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc), weeks=1)
    holdings = [
        PicksHolding(
            symbol=symbol,
            shares=1,
            accounts=["One: 1"],
            value=weight * 1000,
            weight=weight,
            price=weight * 1000,
            money_market=symbol == money_market,
        )
        for symbol, weight in held.items()
    ]
    report = picks.report.model_copy(
        update={
            "picks": [
                REPORT.picks[0].model_copy(update={"symbol": symbol, "weight": weight})
                for symbol, weight in picked.items()
            ]
        }
    )
    context = picks.context.model_copy(
        update={"rebuild": True, "holdings": holdings, "cash": cash, "portfolio_value": 1000.0}
    )
    return picks.model_copy(update={"report": report, "context": context})


def test_turnover_is_half_of_every_weight_and_cash_moved() -> None:
    from app.stats.picks_performance import planned_turnover

    kept = _rebuild({"A": 0.5, "B": 0.5}, {"A": 0.5, "B": 0.5})
    swapped = _rebuild({"A": 0.5, "B": 0.4, "C": 0.1}, {"A": 0.5, "B": 0.4, "NEW": 0.1})
    invested = _rebuild({"A": 0.8}, {"A": 0.8, "NEW": 0.2}, cash=200.0)
    # A money-market fund is cash already: counted once, in cash.
    fund = _rebuild({"A": 0.8, "SPAXX": 0.2}, {"A": 0.8, "NEW": 0.2}, 200.0, "SPAXX")
    new_money = _picks(datetime(2026, 11, 16, 23, tzinfo=timezone.utc))

    assert planned_turnover(kept) == 0
    assert planned_turnover(swapped) == pytest.approx(0.10)
    assert planned_turnover(invested) == pytest.approx(0.20)
    assert planned_turnover(fund) == pytest.approx(0.20)
    assert planned_turnover(new_money) is None


def test_the_record_averages_turnover_and_counts_it_over_a_year() -> None:
    from app.models.picks import PicksPerformance
    from app.stats.picks_performance import record

    def measured(turnover: float | None) -> tuple[PicksPerformance, pd.DataFrame]:
        performance = PicksPerformance(
            id=UUID("00000000-0000-0000-0000-000000000001"),
            benchmark="SPY",
            benchmark_name="S&P 500 (SPY)",
            ends_on=date(2026, 11, 20),
            ended=True,
            turnover=turnover,
        )
        return performance, pd.DataFrame()

    weekly = record([measured(0.1), measured(0.2), measured(None)], "SPY", horizons=[1, 1, 1])
    mixed = record([measured(0.1), measured(0.2)], "SPY", horizons=[1, 4])
    unknown = record([measured(0.1)], "SPY")
    none = record([measured(None)], "SPY", horizons=[1])

    assert weekly.average_turnover == pytest.approx(0.15), "lists that rebuilt nothing skipped"
    assert weekly.annual_turnover == pytest.approx(0.15 * 52)
    assert mixed.annual_turnover == pytest.approx((0.1 * 52 + 0.2 * 13) / 2)
    assert unknown.average_turnover == pytest.approx(0.1) and unknown.annual_turnover is None
    assert none.average_turnover is None and none.annual_turnover is None
