"""Tests for sizing a list planned for each account within each account's own money: no
account is planned for more than it holds, the limits on a stock, a volatile stock, and a
sector still hold, no taxed sale is made that Claude did not choose, and what a notice or a
trim says is PyQxel's doing, not Claude's."""

import random
from datetime import date
from typing import Any

import pytest

from app.api.v1.endpoints.picks import settle_report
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
    PicksUniverse,
)
from app.stats import picks_limits
from app.stats.picks_limits import _Bounds, _bounds, _limited_splits
from tests.test_picks_limits import _candidate, _pick, _report

TOTAL = 10_000.0


def _split(symbol: str, *places: tuple[int, float], **extra: object) -> Pick:
    return _pick(symbol, sum(w for _, w in places)).model_copy(
        update={
            "allocations": [PickAllocation(portfolio=n, weight=w) for n, w in places],
            **extra,
        }
    )


def _context(
    roth: dict[str, float],
    weekly: dict[str, float],
    volatility: dict[str, float],
    shares: tuple[float, float] = (0.4, 0.6),
    weekly_taxed: bool = False,
    sectors: dict[str, str] | None = None,
    risk: str = "aggressive",
) -> PicksContext:
    """A recurring rebuild of $10,000 in a Roth IRA (1) and a second account (2), each
    holding the given shares of all the money, the rest of its value in cash."""

    def account(number: int, name: str, held: dict[str, float], taxed: bool) -> PicksAccount:
        value = shares[number - 1] * TOTAL
        return PicksAccount(
            portfolio=number,
            name=name,
            sales_taxed=taxed,
            value=value,
            cash=value - sum(held.values()) * TOTAL,
            holdings=[
                PicksAccountHolding(symbol=s, shares=w * TOTAL / 50, value=w * TOTAL)
                for s, w in held.items()
            ],
        )

    accounts = [
        account(1, "Roth IRA", roth, False),
        account(2, "Weekly Readjusted", weekly, weekly_taxed),
    ]
    symbols = list(dict.fromkeys([*roth, *weekly]))
    return PicksContext(
        profile=PicksProfile(
            horizon=Horizon(weeks=1),
            risk_tolerance=risk,  # type: ignore[arg-type]
            recurring=True,
            sell_at_end=False,
        ),
        horizon="1 week",
        horizon_weeks=1,
        today=date(2026, 12, 28),
        universe=PicksUniverse(securities=9, own=True, has_etfs=True),
        candidates=[_candidate(s, v, (sectors or {}).get(s)) for s, v in volatility.items()],
        holdings=[
            PicksHolding(
                symbol=s,
                shares=(roth.get(s, 0) + weekly.get(s, 0)) * TOTAL / 50,
                accounts=["x"],
                weight=roth.get(s, 0) + weekly.get(s, 0),
                value=(roth.get(s, 0) + weekly.get(s, 0)) * TOTAL,
                price=50,
                sales_taxed=weekly_taxed and s in weekly,
            )
            for s in symbols
        ],
        rebuild=True,
        cash=sum(a.cash or 0 for a in accounts),
        portfolio_value=TOTAL,
        per_account=True,
        accounts=accounts,
    )


def _placed(report: PicksReport, portfolio: int) -> dict[str, float]:
    return {
        pick.symbol: a.weight
        for pick in report.picks
        for a in pick.allocations
        if a.portfolio == portfolio
    }


ROTH = ("R1", "R2", "R3", "R4")
WEEKLY = ("W1", "W2", "W3", "W4", "W5", "W6")


def _two_accounts() -> tuple[list[Pick], dict[str, float]]:
    """Ten equal picks, four in the Roth and six in the other account, the Roth's the
    calmer, so sizing by risk across the accounts would move money into the Roth."""
    picks = [_split(s, (1, 0.1)) for s in ROTH] + [_split(s, (2, 0.1)) for s in WEEKLY]
    volatility = dict.fromkeys(ROTH, 0.2) | dict.fromkeys(WEEKLY, 0.3)
    return picks, volatility | {"R1": 0.25, "W1": 0.25}


def test_sizing_by_risk_never_plans_more_for_an_account_than_it_holds() -> None:
    picks, volatility = _two_accounts()
    settled = settle_report(_report(picks), _context({}, {}, volatility))

    roth, weekly = _placed(settled, 1), _placed(settled, 2)
    assert sum(roth.values()) == pytest.approx(0.4), "every dollar of the Roth is used"
    assert sum(weekly.values()) == pytest.approx(0.6), "and none idles in the other"
    assert roth["R2"] / roth["R1"] == pytest.approx(0.25 / 0.2), "sized by risk within it"
    assert weekly["W1"] / weekly["W2"] == pytest.approx(0.3 / 0.25)
    assert settled.account_notice is None, "Claude's plan fit, so nothing is said of it"
    assert sum(p.weight for p in settled.picks) == pytest.approx(1)
    assert all(p.claude_weight == pytest.approx(0.1) for p in settled.picks)


def test_a_stock_in_both_accounts_keeps_to_its_cap_across_them() -> None:
    picks = [
        _split("BOTH", (1, 0.1), (2, 0.1)),
        *(_split(s, (1, 0.1)) for s in ROTH[:3]),
        *(_split(s, (2, 0.1)) for s in WEEKLY[:5]),
    ]
    volatility = dict.fromkeys([*ROTH, *WEEKLY], 0.3) | {"BOTH": 0.5}
    context = _context({"BOTH": 0.1}, {"BOTH": 0.1}, volatility)
    settled = settle_report(_report(picks), context)

    both = settled.picks[0]
    assert both.weight <= 0.06 / 0.5 + 1e-9, "its risk budget over its volatility"
    assert both.weight == pytest.approx(sum(a.weight for a in both.allocations))
    assert sum(_placed(settled, 1).values()) == pytest.approx(0.4)
    assert sum(_placed(settled, 2).values()) == pytest.approx(0.6)
    # It is trimmed in each account down to its share there, for PyQxel's reason.
    assert {(s.portfolio, s.symbol, s.action) for s in settled.sells} == {
        (1, "BOTH", "trim"),
        (2, "BOTH", "trim"),
    }
    assert all("PyQxel" in s.reason and "risk" in s.reason for s in settled.sells)


def test_a_sectors_cap_holds_across_the_accounts() -> None:
    picks, volatility = _two_accounts()
    tech = dict.fromkeys(["R1", "R2", "W1", "W2"], "Tech")
    settled = settle_report(
        _report(picks), _context({}, {}, volatility, sectors=tech, risk="moderate")
    )
    weights = {p.symbol: p.weight for p in settled.picks}
    assert sum(weights[s] for s in tech) == pytest.approx(0.35), "Claude gave them 40%"
    assert all(w <= 0.04 / volatility[s] + 1e-9 and w <= 0.15 for s, w in weights.items())
    for number, share in ((1, 0.4), (2, 0.6)):
        assert sum(_placed(settled, number).values()) <= share + 1e-9


def test_money_the_limits_leave_in_an_account_is_said_and_not_blamed_on_claude() -> None:
    # The Roth holds one stock alone, which the limits cap at 15% of all the money.
    picks = [_split("R1", (1, 0.4)), *(_split(s, (2, 0.1)) for s in WEEKLY)]
    volatility = dict.fromkeys(["R1", *WEEKLY], 0.2)
    settled = settle_report(_report(picks), _context({}, {}, volatility, risk="moderate"))

    assert settled.picks[0].weight == pytest.approx(0.15)
    assert sum(_placed(settled, 2).values()) == pytest.approx(0.6)
    notice = settled.account_notice or ""
    assert "PyQxel" in notice and "Claude" not in notice
    assert "$2,500" in notice and "Roth IRA" in notice


def test_a_taxed_holding_claude_kept_is_not_sold_by_sizing_within_its_account() -> None:
    picks = [
        _split("KEPT", (2, 0.2)),
        *(_split(s, (1, 0.1)) for s in ROTH),
        *(_split(s, (2, 0.1)) for s in WEEKLY[:4]),
    ]
    volatility = dict.fromkeys([*ROTH, *WEEKLY], 0.2) | {"KEPT": 0.6}
    context = _context({}, {"KEPT": 0.2}, volatility, weekly_taxed=True)
    settled = settle_report(_report(picks), context)

    assert settled.picks[0].weight == pytest.approx(0.2), "never below what is held"
    assert settled.sells == []
    assert sum(_placed(settled, 2).values()) == pytest.approx(0.6)


def test_an_account_claude_planned_too_much_for_is_still_said_to_be_claudes_doing() -> None:
    picks = [
        *(_split(s, (1, 0.15)) for s in ROTH),
        *(_split(s, (2, 0.4 / 6)) for s in WEEKLY),
    ]
    volatility = dict.fromkeys([*ROTH, *WEEKLY], 0.2)
    settled = settle_report(_report(picks), _context({}, {}, volatility))

    assert sum(_placed(settled, 1).values()) == pytest.approx(0.4)
    notice = settled.account_notice or ""
    assert notice.startswith("Claude planned more for Roth IRA than it holds")
    assert "$2,000" in notice and "Weekly Readjusted" in notice


def test_one_accounts_plan_is_sized_as_before() -> None:
    """A plan for one account alone names no account, so it is sized as it always was."""
    context = _context({}, {}, dict.fromkeys(ROTH, 0.2) | {"R1": 0.4}).model_copy(
        update={"per_account": False, "accounts": []}
    )
    settled = settle_report(_report([_pick(s, 0.25) for s in ROTH]), context)
    assert sum(p.weight for p in settled.picks) == pytest.approx(1)
    assert settled.account_notice is None


def test_a_trim_made_by_sizing_says_so_and_claudes_own_keeps_its_reason() -> None:
    """THC on December 28: Claude kept it, sizing trimmed it, and the order gave no reason."""
    context = _context({}, {}, dict.fromkeys(["THC", *ROTH], 0.2) | {"THC": 0.5}).model_copy(
        update={
            "per_account": False,
            "accounts": [],
            "holdings": [
                PicksHolding(
                    symbol=s, shares=40, accounts=["x"], value=2_000, weight=0.2, price=50
                ).model_copy(update={"sales_taxed": False})
                for s in ("THC", "R1")
            ],
        }
    )
    picks = [_pick("THC", 0.2), _pick("R1", 0.1), *(_pick(s, 0.7 / 3) for s in ROTH[1:])]
    trim = PickSell(
        symbol="R1",
        name="R1",
        action="trim",
        target_weight=0.1,
        reason="It has run ahead of its value.",
        order_type="market",
        time_in_force="day",
    )
    settled = settle_report(_report(picks).model_copy(update={"sells": [trim]}), context)
    reasons = {s.symbol: s.reason for s in settled.sells}
    assert reasons["THC"].startswith("Claude kept this holding whole. PyQxel trims it")
    assert "R1" not in reasons or reasons["R1"].startswith("It has run ahead of its value.")


def test_a_pick_the_limits_leave_no_money_for_keeps_the_plan_for_each_account() -> None:
    """Taxed holdings Claude kept fill the Energy limit, so its other picks there get none:
    that once dropped every pick's account, saying Claude had named none."""
    picks = [
        _split("HELD", (2, 0.4)),
        _split("NEW", (1, 0.1)),
        _split("KEPT", (1, 0.1)),
        *(_split(s, (1, 0.05)) for s in ROTH),
        *(_split(s, (2, 0.05)) for s in WEEKLY[:4]),
    ]
    volatility = dict.fromkeys(["HELD", "NEW", "KEPT", *ROTH, *WEEKLY], 0.2)
    energy = dict.fromkeys(["HELD", "NEW", "KEPT"], "Energy")
    context = _context(
        {"KEPT": 0.1}, {"HELD": 0.4}, volatility, weekly_taxed=True, sectors=energy, risk="moderate"
    )
    settled = settle_report(_report(picks), context)

    assert settled.account_notice is None or "did not say" not in settled.account_notice
    assert _placed(settled, 2)["HELD"] == pytest.approx(0.4), "the taxed holding stays"
    assert _placed(settled, 1)["NEW"] == 0 and _placed(settled, 1)["KEPT"] == 0
    assert _placed(settled, 1)["R1"] > 0, "every other pick keeps its account"
    [sold] = [s for s in settled.sells if s.symbol == "KEPT"]
    assert (sold.action, sold.portfolio) == ("sell", 1)
    assert "PyQxel's limits" in sold.reason and "Not among the picks" not in sold.reason


def test_rounding_never_plans_less_than_nothing() -> None:
    """About one random plan in 3,000 cut a weight a hair below 0, which refused the list."""
    weights, kept = [0.05, 0.264], 0.239
    [first], [second], _ = _limited_splits_values([*weights, kept], cap=kept)
    assert first == 0 and second == 0


def _limited_splits_values(weights: list[float], cap: float) -> list[list[float]]:
    """One account's picks in one sector held to ``cap``, the last of them its floor."""
    bounds = _Bounds(
        [1.0] * len(weights), {"Energy": list(range(len(weights)))}, {"Energy": cap}, False
    )
    floors = [{1: 0.0} for _ in weights[:-1]] + [{1: weights[-1]}]
    return [
        list(s.values())
        for s in _limited_splits([{1: w} for w in weights], {1: 1.0}, bounds, floors)
    ]


# Skipping the small trades that sizing alone makes.


def _skipping(context: PicksContext, **profile: object) -> PicksContext:
    return context.model_copy(
        update={
            "profile": context.profile.model_copy(update={"skip_small_trades": True, **profile})
        }
    )


def _kept_list() -> tuple[list[Pick], PicksContext]:
    """Claude keeps KEPT and TRIM as held in the second account, and buys the rest: sizing
    by risk moves KEPT by a little and TRIM by a lot."""
    picks = [
        *(_split(s, (1, 0.1)) for s in ROTH),
        _split("KEPT", (2, 0.115)),
        _split("TRIM", (2, 0.115)),
        *(_split(s, (2, 0.0925)) for s in WEEKLY[:4]),
    ]
    volatility = (
        dict.fromkeys(ROTH, 0.3) | dict.fromkeys(WEEKLY[:4], 0.3) | {"KEPT": 0.255, "TRIM": 0.45}
    )
    context = _context({}, {"KEPT": 0.115, "TRIM": 0.115}, volatility)
    return picks, context


def test_a_small_trade_sizing_alone_makes_is_skipped_only_when_asked() -> None:
    picks, context = _kept_list()

    usual = _placed(settle_report(_report(picks), context), 2)
    assert 0 < abs(usual["KEPT"] - 0.115) < 0.006, "under 1% of the account's 60%"
    assert usual["TRIM"] < 0.115 - 0.006

    settled = settle_report(_report(picks), _skipping(context))
    weekly = _placed(settled, 2)
    assert weekly["KEPT"] == pytest.approx(0.115), "left as it is held"
    assert weekly["TRIM"] < 0.115 - 0.006, "a larger trade still happens"
    assert sum(weekly.values()) == pytest.approx(0.6), "the others share the difference"
    assert weekly["W1"] == pytest.approx(weekly["W2"]) and weekly["W1"] != usual["W1"]
    assert [sell.symbol for sell in settled.sells] == ["TRIM"]
    assert _placed(settled, 1) == pytest.approx(_placed(settle_report(_report(picks), context), 1))


def test_a_small_trade_claude_chose_is_never_skipped() -> None:
    picks, context = _kept_list()
    context = _context({}, {"KEPT": 0.125, "TRIM": 0.115}, {})
    context = context.model_copy(update={"candidates": _kept_list()[1].candidates})
    # Claude trims KEPT from 12.5% to 11.5% itself, which is more than keeping it.
    settled = settle_report(_report(picks), _skipping(context))
    assert _placed(settled, 2) == pytest.approx(_placed(settle_report(_report(picks), context), 2))


def test_small_trades_are_kept_with_claudes_sizes_or_clean_steps() -> None:
    picks, context = _kept_list()
    for profile in ({"sizing": "claude"}, {"weights": "clean"}):
        plain = context.model_copy(update={"profile": context.profile.model_copy(update=profile)})
        assert settle_report(_report(picks), _skipping(plain)) == settle_report(
            _report(picks), plain
        )


def test_small_trades_are_skipped_in_one_accounts_plan_too() -> None:
    picks = [_pick("KEPT", 0.2), _pick("SWING", 0.2), *(_pick(s, 0.15) for s in ROTH)]
    volatility = {"KEPT": 0.235, "SWING": 0.4} | dict.fromkeys(ROTH, 0.28)
    context = _context({}, {"KEPT": 0.2}, volatility).model_copy(
        update={"per_account": False, "accounts": []}
    )
    asked = _skipping(context, recurring=False, sizing="risk")
    usual = settle_report(
        _report(picks),
        asked.model_copy(
            update={"profile": asked.profile.model_copy(update={"skip_small_trades": False})}
        ),
    )
    assert 0.001 < abs(usual.picks[0].weight - 0.2) < 0.01, "a small trade"

    settled = settle_report(_report(picks), asked)
    assert settled.picks[0].weight == pytest.approx(0.2) and not settled.sells
    assert settled.picks[0].claude_weight == pytest.approx(0.2)
    assert sum(p.weight for p in settled.picks) == pytest.approx(1)
    assert all(not p.allocations for p in settled.picks) and settled.account_notice is None


def test_an_account_of_kept_holdings_alone_is_sized_as_before() -> None:
    """Leaving every holding as it is would leave the account's cash idle or plan more than
    it holds, so its small trades stand."""
    held = dict.fromkeys(WEEKLY[:5], 0.12)
    picks = [*(_split(s, (1, 0.1)) for s in ROTH), *(_split(s, (2, 0.12)) for s in held)]
    volatility = dict.fromkeys([*ROTH, *held], 0.3) | {"W1": 0.29, "W2": 0.31}
    context = _context({}, held, volatility)
    settled = settle_report(_report(picks), _skipping(context))
    assert sum(_placed(settled, 2).values()) == pytest.approx(0.6)


def test_random_plans_keep_every_limit_with_small_trades_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whatever the plan, no account goes over its money, no stock or sector over its
    limit, and no more than one small trade's worth is left idle by skipping."""
    found: list[_Bounds] = []

    def kept(*args: Any) -> _Bounds:
        found.append(_bounds(*args))
        return found[-1]

    monkeypatch.setattr(picks_limits, "_bounds", kept)
    rng = random.Random(14)
    skipped = held_to = 0
    for _ in range(400):
        shares = (cut := rng.uniform(0.15, 0.85), 1 - cut)
        names = [f"S{n}" for n in range(rng.randint(6, 16))]
        picks: list[Pick] = []
        held: tuple[dict[str, float], dict[str, float]] = ({}, {})
        weights = {s: (rng.randint(1, 2), rng.uniform(0.3, 1.5)) for s in names}
        weights[names[0]], weights[names[1]] = (1, 1.0), (2, 1.0)
        for symbol, (n, raw) in weights.items():
            whole = sum(w for a, w in weights.values() if a == n)
            weight = raw / whole * shares[n - 1]
            picks.append(_split(symbol, (n, weight), conviction=rng.choice(["high", "low"])))
            if rng.random() < 0.6:
                held[n - 1][symbol] = weight * rng.choice([1, 1, 1, 0.7, 0.999])
        context = _context(
            *held,
            {s: rng.uniform(0.12, 0.6) for s in names},
            shares=shares,
            weekly_taxed=rng.random() < 0.5,
            sectors={s: rng.choice("ABCDE") for s in names},
            risk=rng.choice(["conservative", "moderate", "aggressive"]),
        )
        plain = settle_report(_report(picks), context)
        settled = settle_report(_report(picks), _skipping(context))
        skipped += plain != settled
        for n, money in enumerate(shares, start=1):
            planned = sum(_placed(settled, n).values())
            assert planned <= money + 1e-6
            assert planned >= sum(_placed(plain, n).values()) - 0.0101 * money
        # The caps in force, which too few picks, or a taxed holding, raise.
        bounds = found[-1]
        held_to += not bounds.relaxed
        for pick, cap in zip(settled.picks, bounds.caps, strict=True):
            assert pick.weight <= cap + 1e-6
        for sector, members in bounds.sectors.items():
            together = sum(settled.picks[i].weight for i in members)
            assert together <= bounds.sector_caps[sector] + 1e-6
    assert skipped > 40, "the option made a difference often enough to test it"
    assert held_to > 100, "and the limits held as they are often enough"
