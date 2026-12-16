"""Tests for portfolios that keep in step with a list of Claude's Picks that rebuilt them:
what each account holds as the list's orders fill, its exits sell, and its Claude checks
advise, and the routes and jobs that write it. Prices and Claude are faked."""

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import follow as follow_route
from app.api.v1.endpoints import picks as picks_route
from app.core.clock import market_today
from app.core.credentials import ProviderKeys
from app.db.holdings import get_holdings
from app.db.session import get_sessionmaker
from app.db.users import User
from app.main import app
from app.models.portfolio import HoldingShares
from app.models.portfolio_analysis import PortfolioContext

from app.models.checks import CheckAdvice, CheckBuy, PicksCheck
from app.models.picks import PickAllocation, PickOrder, PicksContext, PicksResponse, PickSell
from app.stats.follow import final_on, followable, followed_holdings
from app.stats.picks_performance import track
from tests.test_check_state import BARS as PICK_BARS
from tests.test_picks_performance import CLOSES as PICK_CLOSES
from tests.test_picks import PICKS, screener  # noqa: F401
from tests.test_picks_accounts import _two_portfolios
from tests.test_picks_performance import _picks
from tests.test_portfolio_review import market  # noqa: F401

client = TestClient(app)

MADE = datetime(2026, 11, 17, 15, tzinfo=timezone.utc)
"""10 a.m. Eastern on the 17th: the orders fill in that session."""

TODAY = date(2026, 11, 19)

CLOSES = PICK_CLOSES.assign(OLD=[100.0, 100.0, 100.0, 100.0])
"""The picks' closes, and OLD's, the holding the rebuild sells."""

BARS = PICK_BARS | {
    "OLD": pd.DataFrame(
        {"Open": CLOSES["OLD"], "High": CLOSES["OLD"], "Low": CLOSES["OLD"]}
    ).assign(Close=CLOSES["OLD"])
}


def _sell(symbol: str, portfolio: int | None = None) -> PickSell:
    return PickSell(
        symbol=symbol,
        name=symbol,
        action="sell",
        target_weight=0.0,
        reason="Not in the plan.",
        order_type="market",
        time_in_force="day",
        portfolio=portfolio,
    )


def _holding(symbol: str, shares: float, price: float, **fields: Any) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "shares": shares,
        "accounts": [f"Portfolio 1: {shares}"],
        "value": shares * price,
        "price": price,
    } | fields


def _rebuild(**context: Any) -> PicksResponse:
    """The fixture list as a rebuild of portfolio 1 worth $10,000: 20 BIG at $100, 10 OLD
    at $100 to sell, and $1,000 in a money-market fund."""
    picks = _picks(MADE)
    values = {
        "rebuild": True,
        "portfolio_value": 10_000.0,
        "cash": 1_000.0,
        "portfolios": [1],
        "holdings": [
            _holding("BIG", 20, 100.0),
            _holding("OLD", 10, 100.0),
            _holding("SPAXX", 1_000, 1.0, money_market=True),
        ],
    } | context
    return picks.model_copy(
        update={
            "context": picks.context.model_validate(picks.context.model_dump() | values),
            "report": picks.report.model_copy(update={"sells": [_sell("OLD")]}),
        }
    )


def _shares(found: dict[int, Any], portfolio: int = 1) -> dict[str, float]:
    return {h.symbol: h.shares for h in found[portfolio]}


def test_only_a_rebuild_of_known_portfolios_is_followed() -> None:
    assert followable(_rebuild())
    assert not followable(_picks(MADE)), "not a rebuild"
    assert not followable(_rebuild(portfolios=[])), "a list from before portfolios were kept"
    assert not followable(_rebuild(portfolios=[1, 2])), "two accounts, one combined plan"


def test_a_followed_portfolio_holds_the_filled_picks_and_drops_what_was_sold() -> None:
    picks = _rebuild()
    fills = {p.symbol: p.start_price for p in track(picks, CLOSES, "SPY", TODAY, BARS).picks}

    found = followed_holdings(picks, CLOSES, BARS, TODAY, [])

    assert found is not None
    shares = _shares(found)
    assert fills["BIG"] is not None and fills["CHEAP"] is not None
    assert shares["BIG"] == pytest.approx(5_000 / fills["BIG"], rel=1e-4)
    assert shares["CHEAP"] == pytest.approx(2_500 / fills["CHEAP"], rel=1e-4)
    assert "OLD" not in shares, "its market sell filled at the first session"
    assert "VTI" not in shares, "never priced, so never bought"
    # VTI's $1,000 was never spent, so the money-market fund stays whole.
    assert shares["SPAXX"] == pytest.approx(1_000)


def test_nothing_is_written_before_the_first_session_closes() -> None:
    assert followed_holdings(_rebuild(), CLOSES, BARS, date(2026, 11, 16), []) is None


def test_a_holding_kept_without_a_buy_keeps_its_exact_shares() -> None:
    picks = _rebuild()
    kept = [
        p.model_copy(update={"weight": 0.2, "no_order": True}) if p.symbol == "BIG" else p
        for p in picks.report.picks
    ]
    picks = picks.model_copy(update={"report": picks.report.model_copy(update={"picks": kept})})

    found = followed_holdings(picks, CLOSES, BARS, TODAY, [])

    assert found is not None and _shares(found)["BIG"] == 20


def test_spent_cash_cuts_the_money_market_fund() -> None:
    # VTI priced too: all the money goes into the picks, none left for the fund.
    closes = CLOSES.assign(VTI=[200.0, 200.0, 200.0, 200.0])
    bars = BARS | {
        "VTI": pd.DataFrame(
            {"Open": closes["VTI"], "High": closes["VTI"], "Low": closes["VTI"]}
        ).assign(Close=closes["VTI"])
    }

    found = followed_holdings(_rebuild(), closes, bars, TODAY, [])

    assert found is not None
    assert "SPAXX" not in _shares(found)
    assert _shares(found)["VTI"] == pytest.approx(1_000 / 200)


def test_at_the_end_what_the_plan_sells_leaves_and_what_it_keeps_stays() -> None:
    picks = _rebuild()
    kept = [
        p.model_copy(update={"sell_at_end": False}) if p.symbol == "BIG" else p
        for p in picks.report.picks
    ]
    picks = picks.model_copy(update={"report": picks.report.model_copy(update={"picks": kept})})
    picks = picks.model_copy(
        update={
            "context": picks.context.model_copy(
                update={"holding_until": datetime(2026, 11, 18, 21, tzinfo=timezone.utc)}
            )
        }
    )
    assert final_on(picks) == date(2026, 11, 19)

    during = followed_holdings(picks, CLOSES, BARS, date(2026, 11, 18), [])
    after = followed_holdings(picks, CLOSES, BARS, TODAY, [])

    assert during is not None and after is not None
    assert {"BIG", "CHEAP", "STEADY"} <= set(_shares(during))
    assert set(_shares(after)) & {"BIG", "CHEAP", "STEADY"} == {"BIG"}
    assert _shares(after)["BIG"] == pytest.approx(_shares(during)["BIG"])


def _accounts(picks: PicksResponse) -> PicksResponse:
    """The fixture list rebuilt across portfolios 1 and 2, $5,000 each; BIG split 3 to 2,
    the rest in portfolio 2."""
    placed = {"BIG": [(1, 0.3), (2, 0.2)], "CHEAP": [(2, 0.25)], "STEADY": [(1, 0.15)]}
    report = picks.report.model_copy(
        update={
            "picks": [
                p.model_copy(
                    update={
                        "allocations": [
                            PickAllocation(portfolio=n, weight=w)
                            for n, w in placed.get(p.symbol, [(1, p.weight)])
                        ]
                    }
                )
                for p in picks.report.picks
            ],
            "sells": [_sell("OLD", 2)],
        }
    )
    accounts = [
        {"portfolio": 1, "name": "Taxable", "value": 5_000.0, "holdings": []},
        {
            "portfolio": 2,
            "name": "IRA",
            "value": 5_000.0,
            "holdings": [{"symbol": "OLD", "shares": 10, "value": 1_000.0}],
        },
    ]
    context = picks.context.model_validate(
        picks.context.model_dump()
        | {"portfolios": [1, 2], "per_account": True, "accounts": accounts}
    )
    return picks.model_copy(update={"report": report, "context": context})


def test_each_account_gets_its_part_of_each_pick() -> None:
    picks = _accounts(_rebuild())
    assert followable(picks)

    found = followed_holdings(picks, CLOSES, BARS, TODAY, [])

    assert found is not None
    one, two = _shares(found, 1), _shares(found, 2)
    whole = _shares(followed_holdings(_rebuild(), CLOSES, BARS, TODAY, []) or {}, 1)
    assert one["BIG"] == pytest.approx(whole["BIG"] * 0.6, rel=1e-4)
    assert two["BIG"] == pytest.approx(whole["BIG"] * 0.4, rel=1e-4)
    assert "CHEAP" in two and "CHEAP" not in one
    assert "STEADY" in one and "OLD" not in two


def _check(advice: list[CheckAdvice], buys: list[CheckBuy]) -> PicksCheck:
    return PicksCheck(
        id=uuid4(),
        picks_id=uuid4(),
        created_at=datetime(2026, 11, 17, 22, tzinfo=timezone.utc),
        market_day=date(2026, 11, 17),
        kind="claude",
        advice=advice,
        buys=buys,
    )


def test_a_checks_buy_goes_to_the_accounts_whose_sale_paid_for_it() -> None:
    picks = _accounts(_rebuild())
    at_market = PickOrder(order_type="market", time_in_force="day", if_unfilled="skip")
    check = _check(
        [CheckAdvice(symbol="CHEAP", action="sell", reason="Its thesis broke.")],
        [CheckBuy(symbol="SPY", kind="candidate", weight=0.1, reason="Cheap.", order=at_market)],
    )

    found = followed_holdings(picks, CLOSES, BARS, TODAY, [check])

    assert found is not None
    assert "CHEAP" not in _shares(found, 2), "sold at the 18th's open"
    assert "SPY" in _shares(found, 2) and "SPY" not in _shares(found, 1)


def test_a_check_sale_of_a_split_pick_frees_both_accounts() -> None:
    picks = _accounts(_rebuild())
    check = _check([CheckAdvice(symbol="BIG", action="sell", reason="Too dear.")], [])

    found = followed_holdings(picks, CLOSES, BARS, TODAY, [check])

    assert found is not None
    assert "BIG" not in _shares(found, 1) and "BIG" not in _shares(found, 2)


# The routes, the shared save path, and the evening job.


def _prices(monkeypatch: pytest.MonkeyPatch) -> date:
    """Every symbol at $10 on each session from a week ago; return the latest, which the
    sync reads as the latest close ready."""
    days = pd.bdate_range(market_today() - timedelta(days=7), periods=20)

    async def closes(lists: Any, benchmark: str, extra: Any = ()) -> tuple[pd.DataFrame, Any]:
        symbols = {benchmark, *extra}
        for picks in lists:
            symbols |= {p.symbol for p in picks.report.picks}
            symbols |= {s.symbol for s in picks.report.sells}
        frame = pd.DataFrame({s: 10.0 for s in symbols}, index=days)
        bars = {
            s: pd.DataFrame(
                {"Open": frame[s], "High": frame[s], "Low": frame[s], "Close": frame[s]}
            )
            for s in symbols
        }
        return frame, bars

    last = days[-1].date()
    monkeypatch.setattr(picks_route, "_closes", closes)
    monkeypatch.setattr(follow_route, "check_day", lambda now: last)
    return last


REBUILD = {"holdings_portfolios": [1], "rebuild": True, "cash_available": 100}
"""A rebuild of portfolio 1 (10 BIG at $50) with $100 of cash: $600 in all."""


def _follows() -> dict[int, str]:
    status = client.get(f"{PICKS}/follow")
    assert status.status_code == 200, status.text
    return {item["portfolio"]: item["picks_id"] for item in status.json()["portfolios"]}


def test_a_list_made_in_the_app_or_outside_it_starts_following_alike(
    screener: list[PicksContext],  # noqa: F811
    market: list[PortfolioContext],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _two_portfolios(monkeypatch)
    asked = REBUILD | {"follow_portfolio": True}

    made = client.post(PICKS, json=asked).json()
    assert screener[-1].portfolios == [1]
    assert _follows() == {1: made["id"]}

    exported = client.post(f"{PICKS}/prompt", json=asked).json()
    assert exported["context"]["portfolios"] == [1]
    imported = client.post(
        f"{PICKS}/import",
        json={
            "request": asked,
            "context": exported["context"],
            "response": json.dumps(made["report"]),
        },
    )
    assert imported.status_code == 200, imported.text
    assert _follows() == {1: imported.json()["id"]}, "the newer list takes it over"

    # A new list for the portfolio without the box stops it, made in the app or outside it.
    client.post(PICKS, json=REBUILD | {"refresh": True})
    assert _follows() == {}


async def _saved(user_id: str) -> list[HoldingShares]:
    async with get_sessionmaker()() as session:
        return await get_holdings(session, user_id, 1)


def test_sync_writes_the_lists_state_and_a_hand_save_stops_it(
    screener: list[PicksContext],  # noqa: F811
    market: list[PortfolioContext],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    user: User,
) -> None:
    _two_portfolios(monkeypatch)
    made = client.post(PICKS, json=REBUILD | {"follow_portfolio": True}).json()
    last = _prices(monkeypatch)

    synced = client.post(f"{PICKS}/follow/sync")

    assert synced.status_code == 200, synced.text
    body = synced.json()
    assert body["updated"] == [1]
    assert body["portfolios"][0]["followed_on"] == last.isoformat()
    held = {h.symbol: h.shares for h in asyncio.run(_saved(user.id))}
    weights = {p["symbol"]: p["weight"] for p in made["report"]["picks"]}
    # BIG was held at $500, more than its planned share, so it keeps whole shares, cut.
    assert held["BIG"] == pytest.approx(10 * min(1.0, weights["BIG"] * 600 / 500))
    assert held["CHEAP"] == pytest.approx(weights["CHEAP"] * 600 / 10, rel=1e-3)
    # Once a day: the same close writes nothing again.
    assert client.post(f"{PICKS}/follow/sync").json()["updated"] == []

    client.put("/api/v1/portfolio/holdings", json={"holdings": [{"symbol": "BIG", "shares": 3}]})
    assert _follows() == {}


def test_only_a_rebuild_can_follow_and_deleting_the_list_stops_it(
    screener: list[PicksContext],  # noqa: F811
    market: list[PortfolioContext],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _two_portfolios(monkeypatch)
    plain = client.post(PICKS, json={"holdings_portfolios": [1]}).json()
    assert client.put(f"{PICKS}/{plain['id']}/follow", json={"on": True}).status_code == 409
    assert client.put(f"{PICKS}/{uuid4()}/follow", json={"on": True}).status_code == 404

    rebuilt = client.post(PICKS, json=REBUILD).json()
    assert _follows() == {}
    on = client.put(f"{PICKS}/{rebuilt['id']}/follow", json={"on": True})
    assert on.status_code == 200 and _follows() == {1: rebuilt["id"]}
    assert client.put(f"{PICKS}/{rebuilt['id']}/follow", json={"on": False}).status_code == 200
    assert _follows() == {}

    client.put(f"{PICKS}/{rebuilt['id']}/follow", json={"on": True})
    client.delete(f"{PICKS}/{rebuilt['id']}")
    assert _follows() == {}


def test_the_evening_job_follows_only_on_stored_keys(
    screener: list[PicksContext],  # noqa: F811
    market: list[PortfolioContext],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db.checks import StoredKeys
    from app.jobs import follow as job

    _two_portfolios(monkeypatch)
    client.post(PICKS, json=REBUILD | {"follow_portfolio": True})
    last = _prices(monkeypatch)
    monkeypatch.setattr(job, "check_day", lambda now: last)

    assert asyncio.run(job.run_due_follows()) == 0, "no keys stored: the app does it"

    async def stored(session: Any, user_id: str, decrypt: bool = True) -> StoredKeys:
        return StoredKeys("checks", ["tiingo"], ProviderKeys(user_id=user_id))

    monkeypatch.setattr(job, "stored_keys", stored)
    assert asyncio.run(job.run_due_follows()) == 1
    assert asyncio.run(job.run_due_follows()) == 0, "already set from that close"
