"""Tests for Claude's review of the saved portfolio: its statistics, routes, and storage.

Claude and the price providers are faked.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import numpy as np
import pandas as pd
import pytest

from app.api.v1.endpoints.picks import HoldingFacts
from fastapi.testclient import TestClient

from app.ai.claude import AIRefusalError, Written
from app.api.v1.endpoints import portfolio
from app.data.panel import ClosePanel
from app.db.session import get_sessionmaker
from app.db.users import User, ai_usage, create_api_key
from app.main import app
from app.models.portfolio_analysis import (
    AccountPlan,
    PortfolioContext,
    PortfolioReview,
    TargetPosition,
)
from app.models.research import AnalysisDelta, RiskFactor
from app.models.stock import TickerInfo
from app.stats.portfolio_risk import portfolio_stats, ranked_pairs
from app.stats.rebalance import Target, plan_trades, tidy_shares
from tests.test_api import _sse_events

client = TestClient(app)


def _signed_in(user: User) -> dict[str, str]:
    """Headers of a real API key for ``user``, with an Anthropic key, as production sends."""

    async def issue() -> str:
        async with get_sessionmaker()() as session:
            return (await create_api_key(session, user.id, "test")).key

    return {"Authorization": f"Bearer {asyncio.run(issue())}", "X-Anthropic-Key": "sk-ant-test-key"}


REVIEW = PortfolioReview(
    headline="Concentrated in technology.",
    risk_level="elevated",
    diversification="fair",
    summary="Two of three holdings are technology stocks.",
    strengths=["Low correlation of XOM with the rest."],
    key_risks=[RiskFactor(name="Sector concentration", severity="high", evidence="70% tech.")],
    plan_summary="Trim technology into an international fund.",
    target_allocation=[
        TargetPosition(symbol="AAPL", target_weight=0.25, order_type="market", rationale="Trim."),
        TargetPosition(symbol="MSFT", target_weight=0.25, order_type="market", rationale="Trim."),
        TargetPosition(symbol="XOM", target_weight=0.3, order_type="market", rationale="Trim."),
        TargetPosition(
            symbol="vxus",
            target_weight=0.2,
            order_type="limit",
            limit_offset_percent=-0.5,
            rationale="Adds international stocks.",
        ),
    ],
    considerations=["Selling in a taxable account realizes gains."],
    data_limitations=["No valuations."],
)

PRICES = {"AAPL": 200.0, "MSFT": 400.0, "XOM": 100.0, "VXUS": 50.0}
SECTORS = {"AAPL": "Technology", "MSFT": "Technology", "XOM": "Energy", "VXUS": None}


def _returns(days: int = 300, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    market = rng.normal(0.0004, 0.01, days)
    index = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=days)
    return pd.DataFrame(
        {
            "AAPL": market + rng.normal(0, 0.008, days),
            "MSFT": market + rng.normal(0, 0.008, days),
            "XOM": rng.normal(0.0002, 0.012, days),
        },
        index=index,
    )


# Statistics.


def test_risk_contributions_sum_to_one_and_concentration_is_measured() -> None:
    returns = _returns()
    weights = pd.Series({"AAPL": 0.5, "MSFT": 0.3, "XOM": 0.2})

    stats = portfolio_stats(returns, weights)

    assert sum(a.risk_contribution for a in stats.assets.values()) == pytest.approx(1.0)
    assert stats.effective_holdings == pytest.approx(1 / (0.25 + 0.09 + 0.04))
    assert stats.diversification_ratio > 1.0
    assert stats.max_drawdown <= stats.current_drawdown <= 0.0
    tech, energy = stats.assets["AAPL"].correlation_to_rest, stats.assets["XOM"].correlation_to_rest
    assert tech is not None and energy is not None
    assert tech > energy


def test_identical_holdings_do_not_diversify() -> None:
    returns = _returns()
    returns["MSFT"] = returns["AAPL"]

    stats = portfolio_stats(returns[["AAPL", "MSFT"]], pd.Series({"AAPL": 0.5, "MSFT": 0.5}))

    assert stats.diversification_ratio == pytest.approx(1.0)
    assert stats.average_correlation == pytest.approx(1.0)


def test_a_single_holding_has_no_correlations() -> None:
    stats = portfolio_stats(_returns()[["XOM"]], pd.Series({"XOM": 1.0}))

    assert stats.average_correlation is None
    assert stats.assets["XOM"].correlation_to_rest is None
    assert stats.assets["XOM"].risk_contribution == pytest.approx(1.0)


def test_cash_is_held_without_correlations() -> None:
    returns = _returns()[["AAPL", "XOM"]].assign(SPAXX=0.0)
    weights = pd.Series({"AAPL": 0.4, "XOM": 0.4, "SPAXX": 0.2})

    stats = portfolio_stats(returns, weights)

    assert list(stats.correlations.columns) == ["AAPL", "XOM"]
    assert stats.average_correlation is not None
    cash = stats.assets["SPAXX"]
    assert cash.correlation_to_rest is None
    assert (cash.volatility, cash.risk_contribution, cash.max_drawdown) == (0.0, 0.0, 0.0)
    assert (
        stats.volatility
        < portfolio_stats(returns[["AAPL", "XOM"]], pd.Series({"AAPL": 0.5, "XOM": 0.5})).volatility
    )


def test_pairs_are_ranked_without_repeating() -> None:
    most, least = ranked_pairs(_returns().corr(), 1)

    assert most[0][:2] == ("AAPL", "MSFT")
    assert least[0] != most[0]


# Trade sizing.


def test_trades_reach_the_targets_in_whole_shares() -> None:
    holdings = {"AAPL": (10.0, 200.0), "XOM": (20.0, 100.0)}  # 2,000 and 2,000
    targets = {
        "AAPL": Target(0.25, "market", None, "Trim."),
        "XOM": Target(0.5, "market", None, "Keep."),
        "VXUS": Target(0.25, "limit", -0.5, "Add."),
    }

    plan = plan_trades(holdings, targets, {"VXUS": 50.0}, cash=1_000.0)

    trades = {t.symbol: t for t in plan.trades}
    assert plan.total_value == 5_000.0
    assert (trades["AAPL"].action, trades["AAPL"].shares) == ("sell", 4)  # 2,000 to 1,250
    assert (trades["XOM"].action, trades["XOM"].shares) == ("buy", 5)  # 2,000 to 2,500
    assert (trades["VXUS"].action, trades["VXUS"].shares) == ("buy", 25)
    assert trades["VXUS"].limit_price == 49.75
    assert [t.action for t in plan.trades] == ["sell", "buy", "buy"]
    assert plan.cash_after == pytest.approx(1_000 + 800 - 500 - 1_250)


def test_a_zero_target_sells_everything_and_omitted_holdings_stay() -> None:
    holdings = {"AAPL": (10.0, 200.0), "XOM": (20.0, 100.0)}

    plan = plan_trades(holdings, {"AAPL": Target(0.0, "market", None, "Exit.")}, {})

    assert [(t.symbol, t.action, t.shares) for t in plan.trades] == [("AAPL", "sell", 10.0)]


def test_an_unpriced_new_symbol_is_planned_by_value() -> None:
    holdings = {"XOM": (10.0, 100.0)}
    targets = {"XOM": Target(0.5, "market", None, ""), "ZZZZ": Target(0.5, "market", None, "")}

    plan = plan_trades(holdings, targets, {"ZZZZ": None}, cash=1_000.0)

    unpriced = next(t for t in plan.trades if t.symbol == "ZZZZ")
    assert unpriced.shares is None and unpriced.value == pytest.approx(1_000.0)
    assert any("ZZZZ" in note for note in plan.notes)


def test_a_fractional_holding_is_sold_in_full_with_broker_notes() -> None:
    """Selling 0.49 shares sells exactly that, flagged, with what brokers allow."""
    holdings = {"AEHR": (0.49, 20.0), "SPY": (10.0, 500.0)}
    targets = {"AEHR": Target(0.0, "limit", -0.5, "Exit."), "SPY": Target(1.0, "market", None, "")}

    plan = plan_trades(holdings, targets, {})

    aehr = next(t for t in plan.trades if t.symbol == "AEHR")
    assert (aehr.action, aehr.shares, aehr.fractional) == ("sell", 0.49, True)
    assert aehr.value == pytest.approx(9.8)
    assert any("Fractional orders (AEHR" in note and "trailing-stop" in note for note in plan.notes)
    assert any("day orders" in note and "Fidelity" in note for note in plan.notes)


def test_a_change_under_one_share_is_a_fraction_not_nothing() -> None:
    """A buy worth less than one share is sized in a fraction; whole shares stay whole."""
    holdings = {"BRK-A": (1.0, 700_000.0), "SPY": (100.0, 500.0)}  # 775,000 with the cash
    targets = {"BRK-A": Target(0.9, "market", None, ""), "SPY": Target(0.1, "market", None, "")}

    plan = plan_trades(holdings, targets, {}, cash=25_000.0)

    trades = {t.symbol: t for t in plan.trades}
    assert trades["BRK-A"].fractional and 0 < (trades["BRK-A"].shares or 0) < 1
    # 27,500 more would need the whole 2,500 of BRK-A sold, but the sale rounds down to
    # 0.0035 of a share, so the buy stops a share short rather than overspend.
    assert trades["SPY"].shares == 54 and not trades["SPY"].fractional
    assert plan.cash_after >= 0
    assert not any("day orders" in note for note in plan.notes)


def test_a_broker_that_trades_fractions_gets_exact_orders() -> None:
    """With fractional shares, each order is sized to the fraction its target needs,
    buys rounding down so the plan never overspends, and flagged with the broker notes."""
    holdings = {"AAPL": (10.0, 200.0), "XOM": (20.0, 100.0)}  # 2,000 and 2,000
    targets = {
        "AAPL": Target(0.3, "market", None, "Trim."),  # 2,000 to 1,500.30
        "XOM": Target(0.4, "market", None, "Trim."),  # 2,000 to 2,000.40
        "VXUS": Target(0.3, "limit", -0.5, "Add."),
    }

    plan = plan_trades(holdings, targets, {"VXUS": 70.0}, cash=1_001.0, fractional=True)

    trades = {t.symbol: t for t in plan.trades}
    assert (trades["AAPL"].action, trades["AAPL"].shares) == ("sell", 2.4985)
    assert (trades["VXUS"].action, trades["VXUS"].shares) == ("buy", 21.4328)
    assert "XOM" not in trades  # Forty cents off target is not worth an order.
    assert all(t.fractional for t in trades.values())
    assert plan.cash_after >= 0
    assert any("Fractional orders (AAPL, VXUS)" in note for note in plan.notes)
    assert any("Fractional limit orders (VXUS)" in note for note in plan.notes)


def test_round_shares_leave_tidy_holdings_near_their_targets() -> None:
    """Holdings land on whole shares or round fractions within a quarter of a percent of the
    portfolio of their targets; one already that close gets no order, and a buy rounds up
    only as far as the cash goes."""
    holdings = {"AAPL": (10.0, 200.0), "XOM": (3.438, 100.0), "MSFT": (0.3, 50.0)}
    targets = {
        "AAPL": Target(0.3, "market", None, ""),
        "XOM": Target(0.2, "market", None, ""),
        "MSFT": Target(0.05, "market", None, ""),
        "VXUS": Target(0.45, "market", None, ""),
    }

    plan = plan_trades(holdings, targets, {"VXUS": 70.0}, cash=1_000.0, fractional=True, tidy=True)

    after = {symbol: shares for symbol, (shares, _) in holdings.items()}
    for trade in plan.trades:
        after[trade.symbol] = after.get(trade.symbol, 0.0) + (
            (trade.shares or 0.0) if trade.action == "buy" else -(trade.shares or 0.0)
        )
    assert {s: round(n, 4) for s, n in after.items()} == {
        "AAPL": 5.0,
        "XOM": 6.75,
        "MSFT": 3.5,
        "VXUS": 21.5,
    }
    assert plan.cash_after >= 0


def test_tidy_shares_prefer_the_coarsest_round_number_close_enough() -> None:
    assert tidy_shares(3.438, 300.0, slack=25.0, most=10.0) == 3.5
    assert tidy_shares(1.002, 300.0, slack=25.0, most=10.0) == 1.0
    assert tidy_shares(3.438, 300.0, slack=5.0, most=10.0) == 3.44
    # Not past what may be bought: 3.5 is out of reach, so a round number below it.
    assert tidy_shares(3.438, 300.0, slack=25.0, most=3.44) == 3.4


def test_without_fractions_orders_stay_in_whole_shares() -> None:
    holdings = {"AAPL": (10.0, 200.0), "XOM": (20.0, 100.0)}
    targets = {"AAPL": Target(0.3, "market", None, ""), "XOM": Target(0.7, "market", None, "")}

    plan = plan_trades(holdings, targets, {}, cash=1_001.0)

    assert all(not t.fractional for t in plan.trades)


def test_cash_left_by_whole_shares_buys_the_extra_shares_that_help() -> None:
    """Rounding down leaves $230; two more XOM shares bring the plan closer to its targets,
    and a third would overshoot, so $90 stays as cash."""
    targets = {"AAPL": Target(0.5, "market", None, ""), "XOM": Target(0.5, "market", None, "")}

    plan = plan_trades({}, targets, {"AAPL": 300.0, "XOM": 70.0}, cash=10_000.0)

    trades = {t.symbol: t.shares for t in plan.trades}
    assert trades == {"AAPL": 16, "XOM": 73}  # 4,800 and 5,110 of 5,000 each
    assert plan.cash_after == pytest.approx(90.0)
    assert any("buys 2 more shares of XOM" in note for note in plan.notes)


def test_extra_whole_shares_respect_the_cash_claude_keeps() -> None:
    targets = {
        "AAPL": Target(0.5, "market", None, ""),
        "XOM": Target(0.3, "market", None, ""),
        "Cash": Target(0.2, "market", None, ""),
    }

    plan = plan_trades({}, targets, {"AAPL": 300.0, "XOM": 70.0}, cash=10_000.0)

    trades = {t.symbol: t.shares for t in plan.trades}
    assert trades == {"AAPL": 17, "XOM": 42}
    assert plan.cash_after == pytest.approx(1_960.0)


def test_cash_stays_when_one_more_share_would_overshoot() -> None:
    targets = {"AAPL": Target(0.5, "market", None, ""), "Cash": Target(0.5, "market", None, "")}

    plan = plan_trades({}, targets, {"AAPL": 70.0}, cash=1_000.0)

    assert [(t.symbol, t.shares) for t in plan.trades] == [("AAPL", 7)]
    assert any(note.startswith("$10.00 is left as cash") for note in plan.notes)
    assert not any("more:" in note for note in plan.notes)


def test_a_broker_with_fractions_gets_no_extra_whole_shares() -> None:
    targets = {"AAPL": Target(0.5, "market", None, ""), "XOM": Target(0.5, "market", None, "")}

    plan = plan_trades({}, targets, {"AAPL": 300.0, "XOM": 70.0}, cash=10_000.0, fractional=True)

    assert not any("Whole-share rounding" in note for note in plan.notes)


# Routes.


@pytest.fixture
def market(monkeypatch: pytest.MonkeyPatch) -> list[PortfolioContext]:
    """Fake prices and Claude; return the contexts Claude was asked about."""

    async def info(symbol: str, client: Any = None) -> TickerInfo:
        if symbol == "SPAXX":
            return TickerInfo(symbol=symbol, price=1.0, quote_type="MONEYMARKET", source="test")
        return TickerInfo(symbol=symbol, price=PRICES[symbol], sector=SECTORS[symbol], source="fmp")

    async def closes(
        symbols: list[str], period: str, interval: str, tolerate_failures: bool = False
    ) -> ClosePanel:
        prices = 100 * (1 + _returns()[symbols]).cumprod()
        return ClosePanel(closes=prices, timezones={s: "America/New_York" for s in symbols})

    asked: list[PortfolioContext] = []

    async def write(context: PortfolioContext, *, client: Any) -> tuple[PortfolioReview, str]:
        asked.append(context)
        return REVIEW, "claude-opus-5-5"

    async def no_facts(
        user_id: str, symbols: list[str], *rest: Any, **options: Any
    ) -> HoldingFacts:
        return HoldingFacts(figures=[], sectors=[], events=[], backdrop=None, notices=[])

    monkeypatch.setattr(portfolio, "fetch_ticker_info", info)
    monkeypatch.setattr(portfolio, "fetch_close_panel", closes)
    monkeypatch.setattr(portfolio, "write_portfolio_review", write)
    monkeypatch.setattr(portfolio, "holding_facts", no_facts)
    return asked


def _save(holdings: dict[str, float], headers: dict[str, str] | None = None) -> None:
    body = {"holdings": [{"symbol": s, "shares": n} for s, n in holdings.items()]}
    response = client.put("/api/v1/portfolio/holdings", headers=headers, json=body)
    assert response.status_code == 200


def test_review_is_grounded_in_the_saved_holdings(market: list[PortfolioContext]) -> None:
    _save({"AAPL": 10, "MSFT": 5, "XOM": 20})

    response = client.post("/api/v1/portfolio/analysis", json={"period": "1y"})

    assert response.status_code == 200
    body = response.json()
    assert body["report"]["headline"] == REVIEW.headline
    assert body["cached"] is False and body["id"]
    context = market[0]
    assert {h.symbol: round(h.weight or 0.0, 4) for h in context.holdings} == {
        "AAPL": 0.3333,
        "MSFT": 0.3333,
        "XOM": 0.3333,
    }
    assert context.sectors == pytest.approx({"Technology": 2 / 3, "Energy": 1 / 3})
    assert context.total_value == pytest.approx(6000.0)
    # Each holding's volatility now, from the prices the review already has.
    assert all(h.recent_volatility is not None for h in context.holdings)
    # 2,000 in each holding of 6,000: to 1,500, 1,500, 1,800 and 1,200 of VXUS, to the
    # fraction of a share, as brokers that trade fractions take by default.
    trades = {t["symbol"]: (t["action"], t["shares"]) for t in body["plan"]["trades"]}
    assert trades == {
        "AAPL": ("sell", 2.5),
        "MSFT": ("sell", 1.25),
        "XOM": ("sell", 2),
        "VXUS": ("buy", 24),
    }
    whole = client.post(
        "/api/v1/portfolio/analysis",
        json={"period": "1y", "profile": {"fractional_shares": False}},
    ).json()
    shares = {t["symbol"]: t["shares"] for t in whole["plan"]["trades"]}
    # Whole-share sales raise 1,000, so the buy is held to 20 shares rather than spend
    # cash the account does not have.
    assert shares == {"AAPL": 2, "MSFT": 1, "XOM": 2, "VXUS": 20}
    assert whole["plan"]["cash_after"] >= 0
    vxus = next(t for t in body["plan"]["trades"] if t["symbol"] == "VXUS")
    assert (vxus["order_type"], vxus["limit_price"]) == ("limit", 49.75)


def test_the_profile_reaches_claude_and_sizes_the_plan(market: list[PortfolioContext]) -> None:
    _save({"AAPL": 10, "MSFT": 5, "XOM": 20})
    profile = {"risk_tolerance": "conservative", "horizon_years": 5, "cash_to_invest": 4000}

    body = client.post("/api/v1/portfolio/analysis", json={"profile": profile}).json()
    again = client.post(
        "/api/v1/portfolio/analysis", json={"profile": {**profile, "notes": "Taxable account."}}
    ).json()

    assert market[0].profile.risk_tolerance == "conservative"
    assert body["plan"]["total_value"] == pytest.approx(10_000.0)
    assert again["cached"] is False, "a different profile is a different review"
    assert market[1].profile.notes == "Taxable account."


def test_a_recent_review_of_the_same_holdings_is_reused(
    market: list[PortfolioContext],
) -> None:
    _save({"AAPL": 10, "XOM": 20})
    first = client.post("/api/v1/portfolio/analysis").json()

    again = client.post("/api/v1/portfolio/analysis").json()
    latest = client.get("/api/v1/portfolio/analysis").json()
    _save({"AAPL": 11, "XOM": 20})
    changed = client.post("/api/v1/portfolio/analysis").json()

    assert again["cached"] is True and again["id"] == first["id"]
    assert latest["id"] == first["id"]
    assert changed["cached"] is False
    assert len(market) == 2


def test_the_second_portfolio_is_reviewed_with_its_cash(
    market: list[PortfolioContext],
) -> None:
    _save({"AAPL": 10})
    body = {"holdings": [{"symbol": "XOM", "shares": 20}, {"symbol": "SPAXX", "shares": 2000}]}
    client.put("/api/v1/portfolio/holdings", params={"portfolio": 2}, json=body)

    second = client.post("/api/v1/portfolio/analysis", json={"portfolio": 2}).json()
    first = client.get("/api/v1/portfolio/analysis")
    latest = client.get("/api/v1/portfolio/analysis", params={"portfolio": 2}).json()

    context = market[0]
    assert {h.symbol: (round(h.weight or 0.0, 6), h.cash) for h in context.holdings} == {
        "XOM": (0.5, False),
        "SPAXX": (0.5, True),
    }
    assert context.sectors == pytest.approx({"Energy": 0.5, "Cash": 0.5})
    assert context.notice is not None and "Counted as cash: SPAXX" in context.notice
    assert first.status_code == 404
    assert latest["id"] == second["id"]


def test_both_portfolios_are_reviewed_together_with_their_accounts(
    market: list[PortfolioContext],
) -> None:
    brokerage = {
        "name": "Brokerage",
        "holdings": [{"symbol": "AAPL", "shares": 10}, {"symbol": "MSFT", "shares": 5}],
    }
    roth: dict[str, Any] = {
        "name": "Roth IRA",
        "holdings": [
            {"symbol": "AAPL", "shares": 5},
            {"symbol": "XOM", "shares": 20},
            {"symbol": "SPAXX", "shares": 1000},
        ],
    }
    client.put("/api/v1/portfolio/holdings", params={"portfolio": 1}, json=brokerage)
    client.put("/api/v1/portfolio/holdings", params={"portfolio": 2}, json=roth)

    both = {"portfolios": [1, 2]}
    body = client.post("/api/v1/portfolio/analysis", json=both).json()
    again = client.post("/api/v1/portfolio/analysis", json=both).json()
    latest = client.get("/api/v1/portfolio/analysis", params=both).json()
    first_alone = client.get("/api/v1/portfolio/analysis", params={"portfolio": 1})

    context = market[0]
    # $4,000 in each: AAPL $2,000 + MSFT $2,000, and AAPL $1,000 + XOM $2,000 + $1,000 cash.
    assert context.total_value == pytest.approx(8000.0)
    assert [(a.account, round(a.value), a.holdings) for a in context.accounts] == [
        ("Brokerage", 4000, 2),
        ("Roth IRA", 4000, 3),
    ]
    apple = next(h for h in context.holdings if h.symbol == "AAPL")
    assert apple.shares == 15 and apple.weight == pytest.approx(3000 / 8000)
    assert [(a.account, a.shares) for a in apple.accounts] == [("Brokerage", 10), ("Roth IRA", 5)]
    assert any("accounts combined" in note for note in body["plan"]["notes"])
    assert again["cached"] is True and latest["id"] == body["id"]
    assert first_alone.status_code == 404, "the combined review is kept apart from portfolio 1's"

    roth["holdings"][1]["shares"] = 25
    client.put("/api/v1/portfolio/holdings", params={"portfolio": 2}, json=roth)
    changed = client.post("/api/v1/portfolio/analysis", json=both).json()
    assert changed["cached"] is False, "a change to either account is a new review"


def test_the_combined_prompt_names_each_account(market: list[PortfolioContext]) -> None:
    _save({"AAPL": 10})
    client.put(
        "/api/v1/portfolio/holdings",
        params={"portfolio": 2},
        json={"name": "Roth IRA", "holdings": [{"symbol": "XOM", "shares": 20}]},
    )

    exported = client.post("/api/v1/portfolio/analysis/prompt", json={"portfolios": [1, 2]}).json()

    assert '"account":"Roth IRA"' in exported["prompt"]
    assert "Roth IRA" in exported["prompt"] and "several of their accounts" in exported["prompt"]
    assert {h["symbol"] for h in exported["context"]["holdings"]} == {"AAPL", "XOM"}


def test_a_custom_history_window_trims_the_returns(market: list[PortfolioContext]) -> None:
    _save({"AAPL": 10, "XOM": 20})

    body = client.post("/api/v1/portfolio/analysis", json={"history_months": 12}).json()
    again = client.post("/api/v1/portfolio/analysis", json={"history_months": 13}).json()

    context = market[0]
    assert (context.period, context.history_months) == ("1y", 12)
    assert body["history_months"] == 12 and body["period"] == "1y"
    assert 245 <= context.portfolio.observations <= 262
    assert again["cached"] is False, "a different window is a different review"
    assert market[1].period == "2y"


@pytest.mark.parametrize("months", [6, 121])
def test_a_custom_window_must_be_one_to_ten_years(
    market: list[PortfolioContext], months: int
) -> None:
    _save({"AAPL": 10})

    response = client.post("/api/v1/portfolio/analysis", json={"history_months": months})

    assert response.status_code == 422


def test_review_needs_saved_holdings(market: list[PortfolioContext]) -> None:
    response = client.post("/api/v1/portfolio/analysis")

    assert response.status_code == 422
    assert "Save your holdings" in response.json()["detail"]
    assert client.get("/api/v1/portfolio/analysis").status_code == 404


@pytest.mark.usefixtures("real_auth")
def test_reviews_count_against_the_ai_limits(market: list[PortfolioContext], user: User) -> None:
    headers = _signed_in(user)
    _save({"AAPL": 10, "XOM": 20}, headers)
    client.put("/api/v1/me/limits", headers=headers, json={"ai_requests_per_hour": 1})

    client.post("/api/v1/portfolio/analysis", headers=headers, json={"period": "1y"})
    over = client.post("/api/v1/portfolio/analysis", headers=headers, json={"period": "2y"})

    async def usage() -> int:
        async with get_sessionmaker()() as session:
            return (await ai_usage(session, user.id)).last_hour

    assert over.status_code == 429
    assert asyncio.run(usage()) == 1


def test_review_streams_context_fragments_and_result(
    market: list[PortfolioContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stream(context: PortfolioContext, *, client: Any) -> AsyncIterator[object]:
        yield AnalysisDelta(channel="thinking", text="Weighing sectors.")
        yield Written(output=REVIEW, model="claude-opus-5-5")

    monkeypatch.setattr(portfolio, "stream_portfolio_review", stream)
    _save({"AAPL": 10, "XOM": 20})

    events = _sse_events(client.post("/api/v1/portfolio/analysis/stream").text)

    assert [name for name, _ in events] == ["context", "thinking", "result"]
    assert events[2][1]["report"]["headline"] == REVIEW.headline  # type: ignore[index]


def test_review_refusals_are_422(
    market: list[PortfolioContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(context: PortfolioContext, *, client: Any) -> tuple[PortfolioReview, str]:
        raise AIRefusalError("declined")

    monkeypatch.setattr(portfolio, "write_portfolio_review", refuse)
    _save({"AAPL": 10, "XOM": 20})

    assert client.post("/api/v1/portfolio/analysis").status_code == 422


# Plans say exactly what the orders do; cash is never a ticker; every holding is reviewed.


def test_a_kept_holding_gets_no_order_whatever_its_weight() -> None:
    holdings = {"IJR": (20.0, 100.0), "AAPL": (10.0, 200.0)}  # 2,000 and 2,000
    targets = {
        "IJR": Target(0.47, "market", None, "Leave IJR untouched.", keep=True),
        "AAPL": Target(0.5, "market", None, "Hold."),
    }

    plan = plan_trades(holdings, targets, {})

    assert [t.symbol for t in plan.trades] == []


def _review_with(*positions: TargetPosition) -> PortfolioReview:
    return REVIEW.model_copy(update={"target_allocation": list(positions)})


def test_kept_holdings_and_cash_are_settled_before_the_orders(
    market: list[PortfolioContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    review = _review_with(
        # 2,000 of 7,000 is 28.6%; a rounded 30% must not become a buy.
        TargetPosition(
            symbol="AAPL", target_weight=0.3, order_type="market", rationale="Hold.", keep=True
        ),
        TargetPosition(symbol="MSFT", target_weight=0.2, order_type="market", rationale="Trim."),
        TargetPosition(symbol="XOM", target_weight=0.2857, order_type="market", rationale="Hold."),
        TargetPosition(
            symbol="SPAXX", target_weight=0.2143, order_type="market", rationale="More cash."
        ),
    )

    async def write(context: PortfolioContext, *, client: Any) -> tuple[PortfolioReview, str]:
        market.append(context)
        return review, "claude-opus-5-5"

    monkeypatch.setattr(portfolio, "write_portfolio_review", write)
    _save({"AAPL": 10, "MSFT": 5, "XOM": 20, "SPAXX": 1000})

    body = client.post("/api/v1/portfolio/analysis").json()

    targets = {t["symbol"]: t for t in body["report"]["target_allocation"]}
    assert targets["AAPL"]["target_weight"] == pytest.approx(2000 / 7000)
    assert targets["SPAXX"]["cash"] is True
    traded = {t["symbol"] for t in body["plan"]["trades"]}
    assert "AAPL" not in traded and "SPAXX" not in traded
    assert ("MSFT", "sell") in {(t["symbol"], t["action"]) for t in body["plan"]["trades"]}
    assert body["plan"]["cash_symbol"] == "SPAXX"
    # MSFT's sale stays in SPAXX alongside the 1,000 already there.
    assert body["plan"]["cash_after"] > 1000


def test_cash_is_named_by_its_fund_or_as_cash_never_as_the_ticker_cash(
    market: list[PortfolioContext],
) -> None:
    _save({"AAPL": 10, "XOM": 20, "SPAXX": 1000})
    client.post("/api/v1/portfolio/analysis")
    with_fund = market[0]
    legacy = _review_with(
        TargetPosition(symbol="AAPL", target_weight=0.5, order_type="market", rationale="."),
        TargetPosition(symbol="CASH", target_weight=0.5, order_type="market", rationale="Cash."),
    )
    flagged = _review_with(
        TargetPosition(symbol="AAPL", target_weight=0.5, order_type="market", rationale="."),
        TargetPosition(
            symbol="Cash", target_weight=0.5, order_type="market", rationale=".", cash=True
        ),
    )

    settled = portfolio.settle_review(with_fund, legacy).target_allocation
    assert [(t.symbol, t.cash) for t in settled] == [("AAPL", False), ("SPAXX", True)]
    without_fund = with_fund.model_copy(
        update={"holdings": [h for h in with_fund.holdings if not h.cash]}
    )
    settled = portfolio.settle_review(without_fund, flagged).target_allocation
    assert [(t.symbol, t.cash) for t in settled] == [("AAPL", False), ("Cash", True)]


def test_a_holding_with_little_history_is_still_reviewed(
    market: list[PortfolioContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PRICES, "NEW", 50.0)
    monkeypatch.setitem(SECTORS, "NEW", "Technology")

    async def closes(
        symbols: list[str], period: str, interval: str, tolerate_failures: bool = False
    ) -> ClosePanel:
        returns = _returns().assign(NEW=np.random.default_rng(1).normal(0, 0.02, 300))
        prices = 100 * (1 + returns[symbols]).cumprod()
        prices.loc[prices.index[:-60], "NEW"] = np.nan
        return ClosePanel(closes=prices, timezones={s: "America/New_York" for s in symbols})

    monkeypatch.setattr(portfolio, "fetch_close_panel", closes)
    _save({"AAPL": 10, "XOM": 20, "NEW": 40})

    client.post("/api/v1/portfolio/analysis")

    context = market[0]
    new = next(h for h in context.holdings if h.symbol == "NEW")
    assert new.weight == pytest.approx(2000 / 6000) and new.volatility is None
    assert new.data_note is not None and "Too little price history" in new.data_note
    assert context.portfolio.covered_weight == pytest.approx(4000 / 6000)
    assert context.left_out == ["NEW"]
    assert context.notice is not None and "still reviewed" in context.notice


def test_the_portfolios_chosen_are_reviewed_together(market: list[PortfolioContext]) -> None:
    """A review of several covers exactly the portfolios chosen, from two to five."""
    for number, holding in ((1, "AAPL"), (3, "MSFT"), (5, "XOM")):
        client.put(
            "/api/v1/portfolio/holdings",
            params={"portfolio": number},
            json={"holdings": [{"symbol": holding, "shares": 10}]},
        )

    response = client.post("/api/v1/portfolio/analysis", json={"portfolios": [5, 1]})
    alone = client.post("/api/v1/portfolio/analysis", json={"portfolios": [3]})
    twice = client.post("/api/v1/portfolio/analysis", json={"portfolios": [3, 3]})

    assert response.status_code == 200, response.text
    assert [a.account for a in market[0].accounts] == ["Portfolio 1", "Portfolio 5"]
    assert {h.symbol for h in market[0].holdings} == {"AAPL", "XOM"}
    assert market[0].group_mode == "combined"
    assert response.json()["portfolios"] == [1, 5]
    assert alone.status_code == twice.status_code == 422


SEPARATE = REVIEW.model_copy(
    update={
        "target_allocation": [],
        "account_plans": [
            AccountPlan(
                account="Brokerage",
                headline="Trim Apple.",
                plan_summary="Sell some Apple; keep Microsoft.",
                new_cash=900.0,
                target_allocation=[
                    TargetPosition(
                        symbol="AAPL", target_weight=0.4, order_type="market", rationale="Trim."
                    ),
                    TargetPosition(
                        symbol="MSFT",
                        keep=True,
                        target_weight=0.5,
                        order_type="market",
                        rationale="Keep.",
                    ),
                    TargetPosition(
                        symbol="VXUS", target_weight=0.1, order_type="market", rationale="Add."
                    ),
                ],
            ),
            AccountPlan(
                account="Roth IRA",
                headline="Hold the growth here.",
                plan_summary="Put the new money into Apple.",
                new_cash=900.0,
                target_allocation=[
                    TargetPosition(
                        symbol="XOM", target_weight=0.5, order_type="market", rationale="Hold."
                    ),
                    TargetPosition(
                        symbol="AAPL", target_weight=0.5, order_type="market", rationale="Grow."
                    ),
                ],
            ),
            AccountPlan(
                account="Not an account",
                headline="x",
                plan_summary="x",
                new_cash=5.0,
                target_allocation=[],
            ),
        ],
    }
)


def test_separate_accounts_each_get_their_own_plan_and_orders(
    market: list[PortfolioContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    client.put(
        "/api/v1/portfolio/holdings",
        params={"portfolio": 1},
        json={
            "name": "Brokerage",
            "holdings": [{"symbol": "AAPL", "shares": 10}, {"symbol": "MSFT", "shares": 5}],
        },
    )
    client.put(
        "/api/v1/portfolio/holdings",
        params={"portfolio": 2},
        json={"name": "Roth IRA", "holdings": [{"symbol": "XOM", "shares": 20}]},
    )
    saved = client.put(
        "/api/v1/portfolio/account",
        params={"portfolio": 2},
        json={"account_type": "roth_ira", "contribution_room": 100},
    )

    async def write(context: PortfolioContext, *, client: Any) -> tuple[PortfolioReview, str]:
        market.append(context)
        return SEPARATE, "claude-opus-5-5"

    monkeypatch.setattr(portfolio, "write_portfolio_review", write)
    request = {
        "portfolios": [1, 2],
        "group_mode": "separate",
        "profile": {"cash_to_invest": 1000, "risk_tolerance": "moderate"},
        "accounts": [
            {"portfolio": 1, "cash_available": 250},
            {"portfolio": 2, "risk_tolerance": "aggressive", "horizon_years": 30},
        ],
    }
    body = client.post("/api/v1/portfolio/analysis", json=request).json()
    first = client.get("/api/v1/portfolio/analysis", params={"portfolio": 1}).json()
    combined = client.get(
        "/api/v1/portfolio/analysis", params={"portfolios": [1, 2], "mode": "combined"}
    )

    assert saved.json()["account_type"] == "roth_ira" and saved.json()["name"] == "Roth IRA"
    context = market[0]
    assert context.group_mode == "separate"
    brokerage, roth = context.accounts
    assert brokerage.cash_available == 250 and brokerage.risk_tolerance is None
    assert roth.account_type == "roth_ira" and roth.contribution_room == 100
    assert roth.risk_tolerance == "aggressive" and roth.horizon_years == 30
    assert roth.tax_treatment is not None and "tax-free" in roth.tax_treatment
    assert context.contribution_limits is not None, "a Roth IRA is capped"
    plans = body["report"]["account_plans"]
    assert [p["account"] for p in plans] == ["Brokerage", "Roth IRA"], "the unknown one is dropped"
    assert plans[1]["new_cash"] == 100, "held to the Roth IRA's room"
    assert plans[0]["new_cash"] == 900
    assert body["plan"] is None and body["report"]["target_allocation"] == []
    orders = {o["account"]: o["plan"] for o in body["account_orders"]}
    # The brokerage has $4,000 of stock, $250 of cash, and $900 of new cash.
    assert orders["Brokerage"]["total_value"] == pytest.approx(5150)
    assert {t["symbol"] for t in orders["Brokerage"]["trades"]} == {"AAPL", "VXUS"}
    assert any("Place these orders in Brokerage" in n for n in orders["Brokerage"]["notes"])
    # The Roth IRA: $2,000 of XOM and $100 of new cash, half of it to go into Apple.
    apple = next(t for t in orders["Roth IRA"]["trades"] if t["symbol"] == "AAPL")
    assert apple["action"] == "buy" and apple["price"] == 200.0
    assert first["id"] == body["id"], "a separate review is each member's latest"
    assert combined.status_code == 404


def test_account_settings_are_saved_and_listed(market: list[PortfolioContext]) -> None:
    _save({"AAPL": 10})
    client.put("/api/v1/portfolio/account", params={"portfolio": 1}, json={"account_type": "hsa"})
    renamed = client.put(
        "/api/v1/portfolio/holdings",
        params={"portfolio": 1},
        json={"name": "Health", "holdings": [{"symbol": "AAPL", "shares": 10}]},
    )
    listed = client.get("/api/v1/portfolio/portfolios").json()["portfolios"]
    bad = client.put(
        "/api/v1/portfolio/account", params={"portfolio": 1}, json={"account_type": "piggy"}
    )

    assert renamed.status_code == 200
    assert (listed[0]["name"], listed[0]["account_type"]) == ("Health", "hsa"), "renaming keeps it"
    assert listed[1]["account_type"] is None
    assert bad.status_code == 422

    client.post("/api/v1/portfolio/analysis", json={})
    one = market[0].accounts
    assert len(one) == 1 and one[0].account_type_name == "Health savings account (HSA)"


def test_the_contribution_limits_say_when_they_may_be_outdated() -> None:
    from datetime import date

    from app.data.contribution_limits import contribution_limits

    now = contribution_limits(date(2026, 11, 19))
    later = contribution_limits(date(2029, 3, 1))

    assert now.current.year == 2026 and now.next is not None and now.next.year == 2027
    ira = now.current.limits[0]
    assert (ira.limit, ira.catch_up_50) == (7_500, 1_100)
    assert not now.outdated
    assert later.outdated and later.current.year == 2027 and later.next is None
    assert "likely higher" in later.notes[0]
    response = client.get("/api/v1/portfolio/contribution-limits")
    assert response.status_code == 200 and response.json()["current"]["limits"]


def test_a_review_that_searches_the_web_is_written_from_its_findings(
    market: list[PortfolioContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ai import web
    from app.models.web import WebSearchQuery
    from tests.test_web_research import RESEARCH

    tasks: list[str] = []

    async def found(
        task: str, *, client: Any, searches: int | None = None
    ) -> AsyncIterator[object]:
        tasks.append(task)
        yield WebSearchQuery(query="apple news")
        yield RESEARCH

    async def stream(context: PortfolioContext, *, client: Any) -> AsyncIterator[object]:
        market.append(context)
        yield Written(output=REVIEW, model="claude-opus-5-5")

    monkeypatch.setattr(web, "stream_web_research", found)
    monkeypatch.setattr(portfolio, "stream_portfolio_review", stream)
    _save({"AAPL": 10, "XOM": 20})

    plain = client.post("/api/v1/portfolio/analysis", json={}).json()
    searched = client.post("/api/v1/portfolio/analysis", json={"web_search": True}).json()
    events = _sse_events(
        client.post(
            "/api/v1/portfolio/analysis/stream", json={"web_search": True, "refresh": True}
        ).text
    )

    assert plain["context"]["web_research"] is None
    assert searched["cached"] is False, "a review with the web is not the one without it"
    assert searched["context"]["web_research"]["findings"][0]["sources"][0]["url"] == (
        "https://www.reuters.com/a"
    )
    assert market[1].web_research == RESEARCH
    assert "AAPL" in tasks[0] and "XOM" in tasks[0]
    # The search reads pages anyone can write, so it is not told how much of each is held.
    assert "%" not in tasks[0] and "$" not in tasks[0]
    assert [name for name, _ in events] == ["context", "search", "result"]
    assert market[2].web_research == RESEARCH


def test_selling_one_share_fewer_counts_as_a_top_up() -> None:
    """A $1,000 share rounds XOM's buy down, leaving $500 over; keeping one more AAPL share
    (selling 4, not 5) brings the plan closer to its targets than holding that cash."""
    targets = {"AAPL": Target(0.5, "market", None, ""), "XOM": Target(0.5, "market", None, "")}

    plan = plan_trades({"AAPL": (10.0, 300.0)}, targets, {"XOM": 1_000.0})

    trades = {t.symbol: (t.action, t.shares) for t in plan.trades}
    assert trades == {"AAPL": ("sell", 4), "XOM": ("buy", 1)}
    assert plan.cash_after == pytest.approx(200.0)
    assert any("sells 1 fewer share of AAPL" in note for note in plan.notes)


def test_reviews_are_saved_listed_reopened_and_deleted(market: list[PortfolioContext]) -> None:
    """Every review is kept, with what it was tailored to, and can be opened again."""
    _save({"AAPL": 10, "XOM": 20})
    first = client.post(
        "/api/v1/portfolio/analysis",
        json={"profile": {"risk_tolerance": "conservative", "notes": "keep AAPL"}},
    ).json()
    second = client.post(
        "/api/v1/portfolio/analysis", json={"profile": {"horizon_years": 5}}
    ).json()

    listed = client.get("/api/v1/portfolio/analyses").json()["items"]
    assert [item["id"] for item in listed] == [second["id"], first["id"]]
    assert listed[1]["risk_tolerance"] == "conservative" and listed[1]["notes"] == "keep AAPL"
    assert listed[0]["horizon_years"] == 5 and listed[0]["portfolios"] == [1]
    assert listed[0]["model"]

    opened = client.get(f"/api/v1/portfolio/analyses/{first['id']}").json()
    assert opened["context"]["profile"]["notes"] == "keep AAPL"

    assert client.delete(f"/api/v1/portfolio/analyses/{first['id']}").status_code == 204
    assert client.get(f"/api/v1/portfolio/analyses/{first['id']}").status_code == 404
    assert len(client.get("/api/v1/portfolio/analyses").json()["items"]) == 1


def test_a_review_is_given_tau_tails_and_a_simulation(market: list[PortfolioContext]) -> None:
    _save({"AAPL": 10, "MSFT": 5, "XOM": 20})

    assert client.post("/api/v1/portfolio/analysis", json={"period": "1y"}).status_code == 200

    context = market[-1]
    dependence = context.dependence
    assert dependence is not None
    assert set(dependence.symbols) == {"AAPL", "MSFT", "XOM"}
    assert len(dependence.kendall_tau) == 3 and dependence.kendall_tau[0][0] == 1.0
    # AAPL and MSFT share a market factor, so they lead the pairs that fall together.
    tau = {frozenset(p.symbols): p.kendall_tau for p in dependence.strongest_tails}
    assert tau[frozenset({"AAPL", "MSFT"})] > tau[frozenset({"AAPL", "XOM"})]
    simulation = context.simulation
    assert simulation is not None and simulation.source == "run"
    assert simulation.horizon_days == 252
    assert set(simulation.value_at_risk) == {"95", "99"}
    assert simulation.fan_chart[0]["p50"] == pytest.approx(1.0)
    assert len(simulation.fan_chart) <= portfolio.REVIEW_FAN_POINTS + 2
    assert sum(simulation.weights.values()) == pytest.approx(1.0, abs=1e-3)


def test_a_review_reuses_a_stored_simulation_of_the_same_holdings(
    market: list[PortfolioContext],
) -> None:
    _save({"AAPL": 10, "MSFT": 5, "XOM": 20})
    third = 1 / 3
    stored = client.post(
        "/api/v1/portfolio/simulate",
        json={
            "holdings": [
                {"symbol": "AAPL", "weight": third},
                {"symbol": "MSFT", "weight": third},
                {"symbol": "XOM", "weight": 1 - 2 * third},
            ],
            "horizon": 63,
            "paths": 500,
        },
    )
    assert stored.status_code == 200

    client.post("/api/v1/portfolio/analysis", json={"period": "1y"})

    simulation = market[-1].simulation
    assert simulation is not None
    assert (simulation.source, simulation.horizon_days, simulation.paths) == ("stored", 63, 500)
    assert simulation.saved_at is not None


def test_a_stored_simulation_of_other_weights_is_not_reused() -> None:
    from app.models.portfolio import Holding
    from app.models.simulation import SimulationResponse

    def stored(weights: dict[str, float]) -> SimulationResponse:
        fake: Any = SimulationResponse.model_construct
        result: SimulationResponse = fake(
            holdings=[Holding(symbol=s, weight=w) for s, w in weights.items()]
        )
        return result

    today = {"AAPL": 0.5, "XOM": 0.5}
    assert portfolio.matching_simulation([stored({"AAPL": 0.7, "XOM": 0.3})], today) is None
    assert portfolio.matching_simulation([stored({"AAPL": 0.5})], today) is None
    near = stored({"AAPL": 0.51, "XOM": 0.49})
    assert portfolio.matching_simulation([near], today) is near


def test_a_large_portfolio_keeps_enough_paths_on_a_shorter_horizon() -> None:
    horizon, paths = portfolio.review_horizon_days(None, 3)
    assert (horizon, paths) == (252, 10_000)
    horizon, paths = portfolio.review_horizon_days(10, 200)
    assert horizon < 252 * 5
    assert paths >= portfolio.FEWEST_REVIEW_PATHS
    from app.models.simulation import MAX_DRAWS

    assert horizon * paths * 200 <= MAX_DRAWS


def test_a_plan_never_spends_more_cash_than_it_has() -> None:
    """Sales rounded to the nearest unit can raise less than the buys were sized on; the
    buys are trimmed so the cash left is never below zero, whole shares or fractions."""
    import random

    rng = random.Random(1)
    for _ in range(500):
        symbols = [f"S{i}" for i in range(rng.randint(2, 6))]
        holdings = {
            symbol: (
                round(rng.uniform(0, 50), rng.choice([0, 2, 4])),
                round(rng.uniform(5, 900), 2),
            )
            for symbol in symbols[:-1]
        }
        weights = [rng.random() for _ in symbols]
        targets = {
            symbol: Target(weight / sum(weights), "market", None, "")
            for symbol, weight in zip(symbols, weights)
        }
        plan = plan_trades(
            holdings,
            targets,
            {symbols[-1]: round(rng.uniform(5, 900), 2)},
            cash=round(rng.uniform(0, 500), 2),
            fractional=rng.random() < 0.7,
            tidy=rng.random() < 0.5,
        )
        assert plan.cash_after >= -1e-6
        assert all((trade.shares or 0) > 0 for trade in plan.trades)
