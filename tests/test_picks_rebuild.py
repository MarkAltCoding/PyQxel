"""Tests for rebuilding a portfolio into Claude's Picks: valuing the holdings with cash,
the sells that pay for the buys, and what the request needs."""

import asyncio
from datetime import date, datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import picks as picks_route
from app.api.v1.endpoints.picks import (
    RebuildValues,
    _request_key,
    rebuild_values,
    settle_report,
    with_sells,
)
from app.data.fetcher import SymbolNotFoundError
from app.main import app
from app.models.picks import (
    Horizon,
    Pick,
    PickCandidate,
    PicksContext,
    PickSell,
    PicksHolding,
    PicksProfile,
    PicksReport,
    PicksRequest,
    PicksUniverse,
)
from app.models.quote import Quote

client = TestClient(app)


def _pick(symbol: str, weight: float) -> Pick:
    return Pick(
        symbol=symbol,
        name=f"{symbol} Inc.",
        kind="stock",
        conviction="medium",
        weight=weight,
        thesis="Leads its lens.",
        risk="It could fall.",
        entry="Buy at market.",
        exit="At the end of the period.",
    )


def _holding(symbol: str, shares: float, value: float | None, **extra: Any) -> PicksHolding:
    return PicksHolding(symbol=symbol, shares=shares, accounts=["Main"], value=value, **extra)


def _context(holdings: list[PicksHolding], rebuild: bool = True) -> PicksContext:
    return PicksContext(
        profile=PicksProfile(horizon=Horizon(years=1)),
        horizon="1 year",
        horizon_weeks=52.18,
        today=date(2026, 12, 2),
        universe=PicksUniverse(securities=1, own=True, has_etfs=False),
        candidates=[],
        holdings=holdings,
        rebuild=rebuild,
    )


def test_a_rebuild_values_cash_at_a_dollar_and_quotes_what_the_screener_lacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def quote(symbol: str) -> Quote:
        if symbol == "GONE":
            raise SymbolNotFoundError("No such symbol.")
        return Quote(symbol=symbol, price=50.0, as_of=datetime.now(timezone.utc), source="test")

    monkeypatch.setattr(picks_route, "fetch_quote", quote)
    held = [
        _holding("AAPL", 10, 2_000.0),
        _holding("SPAXX", 1_000, None),
        _holding("ABROAD", 20, None),
        _holding("GONE", 5, None),
    ]

    found = asyncio.run(rebuild_values(held, cash_available=500.0))

    assert isinstance(found, RebuildValues)
    # $1,000 in SPAXX and $500 to trade are the cash; ABROAD is quoted at $50.
    assert found.cash == 1_500.0 and found.total == 4_500.0
    assert found.unpriced == ["GONE"]
    by_symbol = {h.symbol: h for h in found.holdings}
    assert by_symbol["SPAXX"].money_market and by_symbol["SPAXX"].value == 1_000.0
    assert by_symbol["ABROAD"].value == 1_000.0 and by_symbol["ABROAD"].price == 50.0
    assert by_symbol["AAPL"].weight == pytest.approx(2_000 / 4_500)
    assert [h.symbol for h in found.holdings][0] == "AAPL"


def test_every_holding_below_its_target_is_sold_or_trimmed_sells_first() -> None:
    context = _context(
        [
            _holding("KEEP", 10, 3_000.0, weight=0.3, price=300.0),
            _holding("TRIM", 10, 4_000.0, weight=0.4, price=400.0),
            _holding("DROP", 10, 1_000.0, weight=0.1, price=100.0),
            _holding("BIG", 10, 1_500.0, weight=0.15, price=150.0),
            _holding("SPAXX", 500, 500.0, weight=0.05, price=1.0, money_market=True),
        ]
    )
    report = PicksReport(
        headline="h",
        market_view="m",
        approach="a",
        passed_over=[],
        considerations=[],
        data_limitations=[],
        picks=[_pick("KEEP", 0.3), _pick("TRIM", 0.2), _pick("NEW", 0.5)],
        sells=[
            PickSell(
                symbol="drop",
                name="Drop Inc.",
                action="trim",
                target_weight=0.5,
                reason="Its growth has stalled.",
                order_type="limit",
                limit_price=99.5,
                time_in_force="gtc",
                good_for_days=3,
            ),
            # Claude may not sell a holding that is not one, or the cash.
            PickSell(
                symbol="SPAXX",
                name="Cash",
                action="sell",
                target_weight=0,
                reason="r",
                order_type="market",
                time_in_force="day",
            ),
        ],
    )

    sells = with_sells(report, context).sells

    # Whole sales first, largest first, then trims; KEEP is unchanged and has no sell.
    assert [(s.symbol, s.action) for s in sells] == [
        ("BIG", "sell"),
        ("DROP", "sell"),
        ("TRIM", "trim"),
    ]
    drop = sells[1]
    assert (drop.target_weight, drop.order_type, drop.limit_price) == (0.0, "limit", 99.5)
    assert drop.time_in_force == "gtc" and drop.cancel_after is not None
    assert drop.reason == "Its growth has stalled."
    # One Claude left out is sold at market, for the day.
    assert (sells[0].order_type, sells[0].time_in_force) == ("market", "day")
    assert sells[2].target_weight == 0.2


def test_a_small_holding_left_out_of_the_picks_is_still_sold() -> None:
    # TINY is under the half-percent least trim, but it is not a pick, so leaving it out
    # would keep it with no word in the plan; NUDGE is a pick trimmed by too little to
    # be worth an order.
    context = _context(
        [
            _holding("NUDGE", 10, 5_020.0, weight=0.502, price=502.0),
            _holding("TINY", 1, 30.0, weight=0.003, price=30.0),
        ]
    )
    report = PicksReport(
        headline="h",
        market_view="m",
        approach="a",
        passed_over=[],
        considerations=[],
        data_limitations=[],
        picks=[_pick("NUDGE", 0.5), _pick("NEW", 0.5)],
        sells=[],
    )

    sells = with_sells(report, context).sells

    assert [(s.symbol, s.action, s.target_weight) for s in sells] == [("TINY", "sell", 0.0)]


def test_a_list_that_rebuilds_nothing_has_no_sells() -> None:
    report = PicksReport(
        headline="h",
        market_view="m",
        approach="a",
        passed_over=[],
        considerations=[],
        data_limitations=[],
        picks=[_pick("A", 0.4), _pick("B", 0.3), _pick("C", 0.3)],
        sells=[
            PickSell(
                symbol="A",
                name="A",
                action="sell",
                target_weight=0,
                reason="r",
                order_type="market",
                time_in_force="day",
            )
        ],
    )
    assert settle_report(report, _context([], rebuild=False)).sells == []


def test_a_rebuild_may_keep_more_positions_than_new_picks() -> None:
    picks = [_pick(f"S{i}", 1 / 20) for i in range(20)]
    report = PicksReport(
        headline="h",
        market_view="m",
        approach="a",
        passed_over=[],
        considerations=[],
        data_limitations=[],
        picks=picks,
    )
    assert len(settle_report(report, _context([])).picks) == 20
    assert len(settle_report(report, _context([], rebuild=False)).picks) == 15


def test_a_recurring_rebuild_is_held_within_its_limits_without_a_taxed_sale() -> None:
    held = [
        _holding("TAXED", 10, 22_000.0, weight=0.22, price=2_200.0, sales_taxed=True),
        _holding("FREE", 10, 22_000.0, weight=0.22, price=2_200.0, sales_taxed=False),
    ]
    others = [f"S{i}" for i in range(8)]
    context = _context(held).model_copy(
        update={
            "profile": PicksProfile(
                horizon=Horizon(weeks=1),
                risk_tolerance="moderate",
                recurring=True,
                sell_at_end=False,
                weights="clean",
                # The limits alone, on Claude's weights; sizing by risk is tested apart.
                sizing="claude",
            ),
            "horizon_weeks": 1,
            "candidates": [
                PickCandidate(
                    symbol=symbol,
                    name=symbol,
                    price=50.0,
                    avg_dollar_volume=1e8,
                    volatility=0.2,
                    sector=f"Sector {symbol}",
                    lenses=[],
                )
                for symbol in ["TAXED", "FREE", *others]
            ],
            "portfolio_value": 100_000.0,
            "cash": 56_000.0,
        }
    )
    report = PicksReport(
        headline="h",
        market_view="m",
        approach="a",
        passed_over=[],
        considerations=[],
        data_limitations=[],
        picks=[_pick("TAXED", 0.22), _pick("FREE", 0.22), *(_pick(s, 0.07) for s in others)],
    )

    settled = settle_report(report, context)

    weights = {pick.symbol: pick.weight for pick in settled.picks}
    assert weights["TAXED"] == 0.2, "kept at 22%, then rounded to its 5% step"
    assert weights["FREE"] == 0.15, "cut to the 15% cap"
    assert all(round(w * 20) == pytest.approx(w * 20) for w in weights.values())
    assert "FREE from 22% to 15%" in (settled.limits_notice or "")
    assert "TAXED" not in (settled.limits_notice or "")
    assert {sell.symbol for sell in settled.sells} == {"TAXED", "FREE"}, "trims to the steps"
    trims = {sell.symbol: sell.target_weight for sell in settled.sells}
    assert trims == {"TAXED": 0.2, "FREE": 0.15}


def test_picks_are_reused_only_for_the_same_holdings_and_cash() -> None:
    plain = PicksRequest()
    shown = PicksRequest(holdings_portfolios=[1])
    rebuilt = PicksRequest(holdings_portfolios=[1], rebuild=True, cash_available=100)
    keys = {
        _request_key(plain, None),
        _request_key(shown, None, "a"),
        _request_key(shown, None, "b"),
        _request_key(rebuilt, None, "a"),
        _request_key(rebuilt.model_copy(update={"cash_available": 200}), None, "a"),
        _request_key(rebuilt.model_copy(update={"untaxed_account": True}), None, "a"),
    }
    assert len(keys) == 6


def test_the_reuse_key_holds_each_portfolios_taxed_status(user: Any) -> None:
    """Marking a portfolio untaxed for one list changes the holdings' fingerprint, and an
    unmarked request fingerprints as it always has."""
    from app.api.v1.endpoints.picks import holdings_fingerprint
    from app.db.holdings import replace_holdings
    from app.db.session import get_sessionmaker
    from app.models.portfolio import HoldingShares

    async def prints() -> tuple[str, str, str]:
        async with get_sessionmaker()() as session:
            for number in (1, 2):
                await replace_holdings(
                    session, user.id, [HoldingShares(symbol="AAPL", shares=number)], number
                )
            return (
                await holdings_fingerprint(session, user.id, [1, 2]),
                await holdings_fingerprint(session, user.id, [1, 2], [2]),
                await holdings_fingerprint(session, user.id, [1, 2], [1]),
            )

    plain, second, first = asyncio.run(prints())
    assert len({plain, second, first}) == 3


def test_a_rebuild_needs_a_portfolio(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.db.screener import Universe

    async def a_universe(session: object, user_id: str) -> Universe:
        from datetime import datetime, timezone

        from sqlalchemy import true

        from app.db.tables import ScreenerStockRecord

        return Universe(
            table=ScreenerStockRecord,
            rows=true(),
            refreshed_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
            prices_as_of=date(2026, 12, 1),
            own=True,
        )

    monkeypatch.setattr(picks_route, "_universe", a_universe)
    response = client.post(
        "/api/v1/picks", json={"rebuild": True}, headers={"X-Anthropic-Key": "sk-ant-test-key"}
    )
    assert response.status_code == 422
    assert "portfolios to rebuild" in response.json()["detail"]


def test_sells_are_market_orders_unless_no_buy_needs_their_money() -> None:
    from app.ai.prompts import PICKS_SYSTEM_PROMPT

    prompt = " ".join(PICKS_SYSTEM_PROMPT.split())
    assert "Sell at market by default" in prompt
    assert "A limit sell suits only a holding whose money no buy needs" in prompt
    assert "sold by the app at market" in prompt


def _limit_sell(symbol: str) -> PickSell:
    return PickSell(
        symbol=symbol,
        name=symbol,
        action="sell",
        target_weight=0,
        reason="Sell into strength.",
        order_type="limit",
        limit_price=101.0,
        time_in_force="gtc",
        good_for_days=3,
    )


def _two_sells_report(picks: list[Pick]) -> PicksReport:
    return PicksReport(
        headline="h",
        market_view="m",
        approach="a",
        passed_over=[],
        considerations=[],
        data_limitations=[],
        picks=picks,
        sells=[_limit_sell("BIGSALE"), _limit_sell("SMALL")],
    )


def test_a_limit_sell_whose_money_the_buys_need_is_made_a_market_sell() -> None:
    from app.api.v1.endpoints.picks import with_funded_buys

    context = _context(
        [
            _holding("BIGSALE", 30, 3_000.0, weight=0.3, price=100.0),
            _holding("SMALL", 10, 1_000.0, weight=0.1, price=100.0),
        ]
    ).model_copy(update={"cash": 6_000.0, "portfolio_value": 10_000.0})

    # $6,000 of cash and BIGSALE's $3,000 cover $8,500 of buys, so SMALL may wait.
    sells = with_funded_buys(
        with_sells(_two_sells_report([_pick("NEW", 0.85)]), context), context
    ).sells
    kinds = {s.symbol: s.order_type for s in sells}
    assert kinds == {"BIGSALE": "market", "SMALL": "limit"}
    big = next(s for s in sells if s.symbol == "BIGSALE")
    assert big.limit_price is None and big.time_in_force == "day"

    # $9,500 of buys need both sales' money; $5,000 need neither.
    sells = with_funded_buys(
        with_sells(_two_sells_report([_pick("NEW", 0.95)]), context), context
    ).sells
    assert {s.order_type for s in sells} == {"market"}
    sells = with_funded_buys(
        with_sells(_two_sells_report([_pick("NEW", 0.5)]), context), context
    ).sells
    assert {s.order_type for s in sells} == {"limit"}
