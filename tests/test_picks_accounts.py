"""Tests for Claude's Picks planned for each account apart: the request's cash and new
money for each portfolio, the accounts Claude is shown, how its split is checked and
settled, the sells placed in each account, and that older requests are answered as
before."""

from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints.picks import SPLIT_UNUSABLE, _request_key, settle_report
from app.main import app
from app.models.picks import (
    Horizon,
    Pick,
    PickAllocation,
    PicksAccount,
    PicksAccountHolding,
    PicksContext,
    PickSell,
    PicksHolding,
    PicksProfile,
    PicksReport,
    PicksRequest,
    PicksUniverse,
)
from app.models.portfolio_analysis import PortfolioContext
from tests.test_picks import PICKS, screener  # noqa: F401
from tests.test_portfolio_review import market  # noqa: F401

client = TestClient(app)


def _pick(symbol: str, weight: float, *split: tuple[int, float]) -> Pick:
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
        allocations=[PickAllocation(portfolio=n, weight=w) for n, w in split],
    )


def _report(picks: list[Pick], sells: list[PickSell] | None = None) -> PicksReport:
    return PicksReport(
        headline="h",
        market_view="m",
        approach="a",
        passed_over=[],
        considerations=[],
        data_limitations=[],
        picks=picks,
        sells=sells or [],
    )


def _sell(symbol: str, portfolio: int | None) -> PickSell:
    return PickSell(
        symbol=symbol,
        name=f"{symbol} Inc.",
        action="sell",
        target_weight=0,
        reason="Claude's reason.",
        order_type="limit",
        limit_price=49.0,
        time_in_force="day",
        portfolio=portfolio,
    )


def _held(symbol: str, value: float) -> PicksAccountHolding:
    return PicksAccountHolding(symbol=symbol, shares=value / 50, value=value)


def _rebuild_context() -> PicksContext:
    """A $10,000 household: a taxable account worth $6,000 (OLD, $1,000 cash) and an IRA
    worth $4,000 (OLD and KEEP)."""
    accounts = [
        PicksAccount(
            portfolio=1,
            name="Taxable",
            account_type="taxable",
            sales_taxed=True,
            cash=1_000,
            value=6_000,
            holdings=[_held("OLD", 5_000)],
        ),
        PicksAccount(
            portfolio=2,
            name="IRA",
            account_type="traditional_ira",
            sales_taxed=False,
            cash=0,
            value=4_000,
            holdings=[_held("OLD", 1_000), _held("KEEP", 3_000)],
        ),
    ]
    return PicksContext(
        profile=PicksProfile(horizon=Horizon(years=1)),
        horizon="1 year",
        horizon_weeks=52.18,
        today=date(2026, 12, 6),
        universe=PicksUniverse(securities=1, own=True, has_etfs=False),
        candidates=[],
        holdings=[
            PicksHolding(
                symbol="OLD", shares=120, accounts=["x"], value=6_000, weight=0.6, price=50
            ),
            PicksHolding(
                symbol="KEEP", shares=60, accounts=["x"], value=3_000, weight=0.3, price=50
            ),
        ],
        rebuild=True,
        cash=1_000,
        portfolio_value=10_000,
        per_account=True,
        accounts=accounts,
    )


# The accounts Claude is shown.


def _two_portfolios(monkeypatch: pytest.MonkeyPatch) -> None:
    """BIG in portfolio 1, a taxable account; CHEAP and $500 of SPAXX in portfolio 2."""
    from tests import test_portfolio_review as review_tests

    for symbol, price in (("BIG", 50.0), ("CHEAP", 50.0), ("SPAXX", 1.0)):
        monkeypatch.setitem(review_tests.PRICES, symbol, price)
        monkeypatch.setitem(review_tests.SECTORS, symbol, "Technology")
    client.put("/api/v1/portfolio/holdings", json={"holdings": [{"symbol": "BIG", "shares": 10}]})
    client.put(
        "/api/v1/portfolio/holdings",
        params={"portfolio": 2},
        json={
            "holdings": [{"symbol": "CHEAP", "shares": 20}, {"symbol": "SPAXX", "shares": 500}],
            "name": "Roth",
        },
    )
    client.put(
        "/api/v1/portfolio/account", params={"portfolio": 1}, json={"account_type": "taxable"}
    )
    client.put(
        "/api/v1/portfolio/account",
        params={"portfolio": 2},
        json={"account_type": "roth_ira", "contribution_room": 3_000},
    )


def test_a_rebuild_of_two_portfolios_shows_each_account(
    screener: list[PicksContext],  # noqa: F811
    market: list[PortfolioContext],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _two_portfolios(monkeypatch)

    response = client.post(
        PICKS,
        json={
            "holdings_portfolios": [1, 2],
            "rebuild": True,
            "cash_available": 99_999,
            "cash_by_portfolio": {"1": 200, "2": 0},
        },
    )

    assert response.status_code == 200
    context = screener[-1]
    assert context.per_account and context.rebuild
    taxable, roth = context.accounts
    assert (taxable.portfolio, taxable.account_type, taxable.sales_taxed) == (1, "taxable", True)
    assert (taxable.cash, taxable.value) == (200, 700), "BIG's $500 and $200 of cash"
    assert [(h.symbol, h.shares, h.value) for h in taxable.holdings] == [("BIG", 10, 500)]
    assert (roth.name, roth.sales_taxed, roth.contribution_room) == ("Roth", False, 3_000)
    assert (roth.cash, roth.value) == (500, 1_500), "SPAXX counts as cash"
    # The combined view stays, and cash_available is set aside for each account's cash.
    assert context.portfolio_value == 2_200 and context.cash == 700
    assert {h.symbol for h in context.holdings} == {"BIG", "CHEAP", "SPAXX"}
    assert '"per_account":true' in context.model_dump_json()


def test_new_money_split_between_accounts_is_the_amount(
    screener: list[PicksContext],  # noqa: F811
    market: list[PortfolioContext],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _two_portfolios(monkeypatch)

    client.post(
        PICKS,
        json={
            "profile": {"amount": 50},
            "holdings_portfolios": [1, 2],
            "amount_by_portfolio": {"1": 1_000, "2": 6_000},
        },
    )

    context = screener[-1]
    assert context.per_account and not context.rebuild
    assert context.profile.amount == 7_000
    assert [(a.portfolio, a.new_money, a.cash) for a in context.accounts] == [
        (1, 1_000, None),
        (2, 6_000, None),
    ]
    assert context.accounts[1].contribution_room == 3_000

    # Without new money for each account, it is one combined list, as before.
    client.post(PICKS, json={"profile": {"amount": 50}, "holdings_portfolios": [1, 2]})
    assert not screener[-1].per_account and screener[-1].accounts == []
    assert screener[-1].profile.amount == 50

    nothing = client.post(
        PICKS, json={"holdings_portfolios": [1, 2], "amount_by_portfolio": {"1": 0, "2": 0}}
    )
    assert nothing.status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {"holdings_portfolios": [1], "cash_by_portfolio": {"2": 10}},
        {"holdings_portfolios": [1, 2], "cash_by_portfolio": {"1": -1}},
        {"holdings_portfolios": [1, 2], "amount_by_portfolio": {"3": 10}},
        {"holdings_portfolios": [1, 2], "amount_by_portfolio": {"1": "Infinity"}},
    ],
)
def test_cash_and_money_only_for_the_portfolios_shown(body: dict[str, Any]) -> None:
    assert client.post(PICKS, json=body).status_code == 422


# Settling Claude's split.


def test_each_account_is_rebuilt_within_its_own_money() -> None:
    picks = [
        # The IRA (40% of the money) is planned for 50%: scaled back to fit.
        _pick("NEW", 0.5, (1, 0.2), (2, 0.3), (9, 0.4)),
        _pick("KEEP", 0.3, (2, 0.2)),
        _pick("BOND", 0.2, (1, 0.2)),
    ]
    settled = settle_report(_report(picks), _rebuild_context())

    by_symbol = {pick.symbol: pick for pick in settled.picks}
    ira = sum(a.weight for p in settled.picks for a in p.allocations if a.portfolio == 2)
    taxable = sum(a.weight for p in settled.picks for a in p.allocations if a.portfolio == 1)
    assert ira == pytest.approx(0.4) and taxable <= 0.6 + 1e-9
    # Portfolio 9 is unknown, so NEW's shares are 0.5 split 2:3 before the IRA is scaled.
    new = {a.portfolio: a.weight for a in by_symbol["NEW"].allocations}
    assert new[1] == pytest.approx(0.2) and 9 not in new
    assert by_symbol["NEW"].weight == pytest.approx(sum(new.values()))
    assert by_symbol["NEW"].allocations[0].dollars == pytest.approx(2_000)
    assert settled.account_notice is not None and "IRA" in settled.account_notice


def test_sells_are_placed_in_the_account_that_holds_the_shares() -> None:
    # Both accounts spent exactly: the taxable one 60%, the IRA 40%.
    picks = [
        _pick("NEW", 0.4, (1, 0.4)),
        _pick("KEEP", 0.3, (2, 0.3)),
        _pick("BOND", 0.3, (1, 0.2), (2, 0.1)),
    ]
    # OLD is held in both accounts and sold in both; Claude's order is used in the IRA,
    # the account it named. Its sell of KEEP, which is kept, is dropped.
    sells = [_sell("OLD", 2), _sell("KEEP", 1)]
    settled = settle_report(_report(picks, sells), _rebuild_context())

    assert [(s.portfolio, s.symbol, s.action) for s in settled.sells] == [
        (1, "OLD", "sell"),
        (2, "OLD", "sell"),
    ]
    taxable, ira = settled.sells
    assert ira.reason == "Claude's reason."
    # Claude's limit sell pays for the IRA's buys, so it is made a market sell.
    assert ira.order_type == "market" and ira.limit_price is None
    assert taxable.order_type == "market", "no sell was named in that account"
    assert settled.account_notice is None


def test_a_sell_named_in_the_wrong_account_moves_to_the_one_that_holds_it() -> None:
    context = _rebuild_context()
    ira = context.accounts[1].model_copy(update={"holdings": [_held("KEEP", 3_000)]})
    taxable = context.accounts[0].model_copy(
        update={"holdings": [_held("OLD", 5_000)], "value": 6_000}
    )
    context = context.model_copy(update={"accounts": [taxable, ira]})
    picks = [_pick("NEW", 0.6, (1, 0.6)), _pick("KEEP", 0.3, (2, 0.3)), _pick("B", 0.1, (2, 0.1))]

    settled = settle_report(_report(picks, [_sell("OLD", 2)]), context)

    assert [(s.portfolio, s.symbol) for s in settled.sells] == [(1, "OLD")]
    assert settled.sells[0].reason == "Claude's reason."


def test_a_split_that_cannot_be_used_falls_back_to_one_combined_plan() -> None:
    picks = [_pick("NEW", 0.5, (1, 0.5)), _pick("KEEP", 0.3), _pick("BOND", 0.2, (7, 0.2))]
    settled = settle_report(_report(picks, [_sell("OLD", 2)]), _rebuild_context())

    assert settled.account_notice == SPLIT_UNUSABLE
    assert all(pick.allocations == [] for pick in settled.picks)
    assert [p.weight for p in settled.picks] == pytest.approx([0.5, 0.3, 0.2])
    # The combined sells, as before: OLD is sold outright across the accounts.
    assert [(s.symbol, s.portfolio) for s in settled.sells] == [("OLD", None)]


def test_a_combined_plan_ignores_any_split_claude_gives() -> None:
    context = _rebuild_context().model_copy(update={"per_account": False, "accounts": []})
    picks = [_pick("NEW", 0.5, (1, 0.5)), _pick("KEEP", 0.3, (2, 0.3)), _pick("B", 0.2, (1, 0.2))]
    settled = settle_report(_report(picks, [_sell("OLD", 2)]), context)

    assert all(pick.allocations == [] for pick in settled.picks)
    assert [(s.symbol, s.portfolio) for s in settled.sells] == [("OLD", None)]
    assert settled.account_notice is None


# Reuse, and older apps.


def test_picks_are_reused_only_for_the_same_cash_and_money_in_each_account() -> None:
    rebuilt = PicksRequest(holdings_portfolios=[1, 2], rebuild=True, cash_by_portfolio={1: 100})
    money = PicksRequest(holdings_portfolios=[1, 2], amount_by_portfolio={1: 100, 2: 50})
    keys = {
        _request_key(rebuilt, None, "a"),
        _request_key(rebuilt.model_copy(update={"cash_by_portfolio": {1: 100, 2: 5}}), None, "a"),
        _request_key(rebuilt.model_copy(update={"cash_by_portfolio": {1: 90, 2: 10}}), None, "a"),
        _request_key(money, None, "a"),
        _request_key(money.model_copy(update={"amount_by_portfolio": {1: 50, 2: 100}}), None, "a"),
    }
    assert len(keys) == 5


def test_an_older_apps_request_is_answered_as_before(
    screener: list[PicksContext],  # noqa: F811
    market: list[PortfolioContext],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A request with cash_available and untaxed_account alone, as released apps send,
    gets one combined plan with none of the new fields filled, and its reuse key is the
    one it always had."""
    _two_portfolios(monkeypatch)
    old = {
        "holdings_portfolios": [1, 2],
        "rebuild": True,
        "cash_available": 300,
        "untaxed_account": True,
    }

    body = client.post(PICKS, json=old).json()

    context = screener[-1]
    assert not context.per_account and context.accounts == []
    assert context.cash == 800 and context.portfolio_value == 2_300
    assert all(h.sales_taxed is False for h in context.holdings)
    assert all(pick["allocations"] == [] for pick in body["report"]["picks"])
    assert all(sell["portfolio"] is None for sell in body["report"]["sells"])
    assert body["report"]["account_notice"] is None
    # The key this request had before plans for each account existed.
    assert _request_key(PicksRequest.model_validate(old), None, "x") == (
        "91edabfbbe6cd38596f83c122d38cbb90503cc7968b188fe9f309329c4547a60"
    )
