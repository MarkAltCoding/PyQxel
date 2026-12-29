"""Tests for the limits on a recurring list's weights: the cap on one stock, on a volatile
stock, and on a sector's stocks together; taxed holdings; too few picks; clean weights;
and each account's share."""

from datetime import date
from typing import Any

import pytest

from app.models.picks import (
    Horizon,
    Pick,
    PickAllocation,
    PickCandidate,
    PicksContext,
    PicksHolding,
    PicksProfile,
    PicksReport,
    PicksUniverse,
)
from app.stats.picks_limits import (
    CLEAN_STEP,
    LIMITS,
    UNKNOWN_VOLATILITY,
    clean_within,
    limited_report,
    limited_weights,
    sized_report,
    sizes_by_risk,
    stock_caps,
)


def _pick(symbol: str, weight: float, kind: str = "stock", **extra: Any) -> Pick:
    return Pick(
        symbol=symbol,
        name=f"{symbol} Inc.",
        kind=kind,  # type: ignore[arg-type]
        conviction="medium",
        weight=weight,
        thesis="Leads its lens.",
        risk="It could fall.",
        entry="Buy at market.",
        exit="At the end of the period.",
        **extra,
    )


def _candidate(
    symbol: str, volatility: float | None = 0.2, sector: str | None = None, etf: bool = False
) -> PickCandidate:
    return PickCandidate(
        symbol=symbol,
        name=symbol,
        asset_type="etf" if etf else "stock",
        price=50.0,
        avg_dollar_volume=1e8,
        volatility=volatility,
        sector=None if etf else (sector or f"Sector {symbol}"),
        lenses=[],
    )


def _context(
    candidates: list[PickCandidate],
    risk: str | None = "moderate",
    recurring: bool = True,
    holdings: list[PicksHolding] | None = None,
    clean: bool = False,
    untaxed_account: bool = False,
) -> PicksContext:
    return PicksContext(
        profile=PicksProfile(
            horizon=Horizon(weeks=1),
            risk_tolerance=risk,  # type: ignore[arg-type]
            recurring=recurring,
            sell_at_end=not recurring,
            weights="clean" if clean else "ideal",
        ),
        horizon="1 week",
        horizon_weeks=1,
        today=date(2026, 12, 13),
        universe=PicksUniverse(securities=len(candidates), own=True, has_etfs=True),
        candidates=candidates,
        holdings=holdings or [],
        rebuild=holdings is not None,
        untaxed_account=untaxed_account,
    )


def _report(picks: list[Pick]) -> PicksReport:
    return PicksReport(
        headline="h",
        market_view="m",
        approach="a",
        passed_over=[],
        considerations=[],
        data_limitations=[],
        picks=picks,
    )


def _limited(picks: list[Pick], context: PicksContext) -> PicksReport:
    return limited_report(_report(picks), context, context.profile.weights == "clean")


def _weights(report: PicksReport) -> dict[str, float]:
    return {pick.symbol: pick.weight for pick in report.picks}


def test_the_limits_rise_with_the_risk_tolerance() -> None:
    order = [LIMITS["conservative"], LIMITS["moderate"], LIMITS[None], LIMITS["aggressive"]]
    assert [limit.name_cap for limit in order] == [0.10, 0.15, 0.15, 0.20]
    assert [limit.risk_cap for limit in order] == [0.025, 0.04, 0.05, 0.06]
    assert [limit.sector_cap for limit in order] == [0.30, 0.35, 0.40, 0.45]


def test_weights_within_every_limit_are_unchanged() -> None:
    symbols = [f"S{i}" for i in range(8)]
    candidates = [_candidate(s, sector=f"Sector {i // 2}") for i, s in enumerate(symbols)]

    report = _limited([_pick(s, 0.125) for s in symbols], _context(candidates))

    assert all(w == pytest.approx(0.125) for w in _weights(report).values())
    assert report.limits_notice is None
    assert all(pick.claude_weight is None for pick in report.picks), "Claude's own"


def test_a_stock_over_its_cap_is_cut_and_the_rest_spread_pro_rata() -> None:
    others = [f"S{i}" for i in range(7)]
    candidates = [_candidate("BIG", volatility=0.25), *(_candidate(s) for s in others)]

    report = _limited([_pick("BIG", 0.30), *(_pick(s, 0.10) for s in others)], _context(candidates))

    weights = _weights(report)
    assert weights["BIG"] == pytest.approx(0.15)
    assert all(weights[s] == pytest.approx(0.85 / 7) for s in others), "pro rata"
    assert sum(weights.values()) == pytest.approx(1)
    # Kept beside the final weight, so the card can say the plan changed.
    assert [pick.claude_weight for pick in report.picks][:2] == [0.30, 0.10]
    assert report.limits_notice == (
        "PyQxel cut BIG from 30% to 15% to keep the list within the limits for a moderate "
        "profile, and spread the rest over the other picks."
    )


def test_a_volatile_stock_is_held_to_its_risk_budget() -> None:
    others = [f"S{i}" for i in range(8)]
    candidates = [_candidate("WILD", volatility=0.6), *(_candidate(s) for s in others)]

    report = _limited(
        [_pick("WILD", 0.12), *(_pick(s, 0.11) for s in others)], _context(candidates)
    )

    assert _weights(report)["WILD"] == pytest.approx(0.04 / 0.6)
    assert "WILD from 12% to 6.7%" in (report.limits_notice or "")


def test_a_calm_stock_is_capped_as_if_its_volatility_were_15_percent() -> None:
    caps = stock_caps(
        [_pick("CALM", 0.1), _pick("FUND", 0.1, kind="etf"), _pick("UNKNOWN", 0.1)],
        _context([_candidate("CALM", volatility=0.05), _candidate("FUND", etf=True)], None),
    )

    assert caps == [pytest.approx(0.15), None, None], "a fund and a pick without figures"


def test_a_sector_over_its_cap_is_scaled_down_and_the_others_rise() -> None:
    tech = [f"T{i}" for i in range(4)]
    rest = [f"R{i}" for i in range(8)]
    candidates = [
        *(_candidate(s, sector="Technology") for s in tech),
        *(_candidate(s, sector=f"Sector {i % 4}") for i, s in enumerate(rest)),
    ]

    report = _limited(
        [*(_pick(s, 0.15) for s in tech), *(_pick(s, 0.05) for s in rest)], _context(candidates)
    )

    weights = _weights(report)
    assert sum(weights[s] for s in tech) == pytest.approx(0.35)
    assert all(weights[s] == pytest.approx(0.35 / 4) for s in tech)
    assert all(weights[s] == pytest.approx(0.65 / 8) for s in rest)
    assert "The stocks of Technology may hold at most 35% together." in (report.limits_notice or "")


def test_funds_have_no_cap_and_take_what_the_stocks_cannot_hold() -> None:
    candidates = [_candidate("FUND", etf=True), *(_candidate(f"S{i}") for i in range(3))]

    report = _limited(
        [_pick("FUND", 0.4, kind="etf"), *(_pick(f"S{i}", 0.2) for i in range(3))],
        _context(candidates),
    )

    weights = _weights(report)
    assert all(weights[f"S{i}"] == pytest.approx(0.15) for i in range(3))
    assert weights["FUND"] == pytest.approx(0.55)


def _held(symbol: str, weight: float, taxed: bool | None) -> PicksHolding:
    return PicksHolding(
        symbol=symbol,
        shares=10,
        accounts=["Main"],
        value=weight * 100_000,
        weight=weight,
        price=weight * 10_000,
        sales_taxed=taxed,
    )


@pytest.mark.parametrize(("taxed", "kept"), [(True, 0.22), (None, 0.22), (False, 0.15)])
def test_a_holding_whose_sale_is_taxed_is_never_cut_by_the_limits(
    taxed: bool | None, kept: float
) -> None:
    others = [f"S{i}" for i in range(8)]
    candidates = [_candidate("HELD"), *(_candidate(s) for s in others)]
    context = _context(candidates, holdings=[_held("HELD", 0.22, taxed)])

    report = _limited([_pick("HELD", 0.22), *(_pick(s, 0.78 / 8) for s in others)], context)

    assert _weights(report)["HELD"] == pytest.approx(kept)
    assert sum(_weights(report).values()) == pytest.approx(1)


def test_in_an_untaxed_account_a_holding_is_cut_like_any_other() -> None:
    others = [f"S{i}" for i in range(8)]
    candidates = [_candidate("HELD"), *(_candidate(s) for s in others)]
    context = _context(candidates, holdings=[_held("HELD", 0.22, None)], untaxed_account=True)

    report = _limited([_pick("HELD", 0.22), *(_pick(s, 0.78 / 8) for s in others)], context)

    assert _weights(report)["HELD"] == pytest.approx(0.15)


def test_a_taxed_holding_keeps_its_place_when_its_sector_is_cut() -> None:
    weights, relaxed = limited_weights(
        [0.30, 0.20, 0.25, 0.25],
        [0.40, 0.40, 0.40, 0.40],
        ["Tech", "Tech", None, None],
        0.35,
        floors=[0.30, 0.0, 0.0, 0.0],
    )

    assert weights[0] == pytest.approx(0.30), "held at its current weight"
    assert weights[1] == pytest.approx(0.05) and not relaxed


def test_too_few_picks_raise_every_cap_by_one_factor_with_a_notice() -> None:
    symbols = [f"S{i}" for i in range(5)]
    candidates = [_candidate(s) for s in symbols]

    report = _limited(
        [_pick("S0", 0.4), *(_pick(s, 0.15) for s in symbols[1:])], _context(candidates)
    )

    weights = _weights(report)
    assert all(w == pytest.approx(0.2) for w in weights.values()), "5 × 15% < 100%"
    assert sum(weights.values()) == pytest.approx(1)
    assert "raised by the same share" in (report.limits_notice or "")


def test_clean_weights_are_whole_steps_summing_to_one_within_the_caps() -> None:
    others = [f"S{i}" for i in range(8)]
    candidates = [
        _candidate("WILD", volatility=0.6),
        _candidate("BIG", volatility=0.2),
        *(_candidate(s) for s in others),
    ]
    context = _context(candidates, clean=True)

    report = _limited(
        [_pick("WILD", 0.12), _pick("BIG", 0.24), *(_pick(s, 0.08) for s in others)], context
    )

    weights = _weights(report)
    assert all(round(w * CLEAN_STEP) == pytest.approx(w * CLEAN_STEP) for w in weights.values())
    assert round(sum(round(w * CLEAN_STEP) for w in weights.values())) == CLEAN_STEP
    assert sum(weights.values()) == pytest.approx(1)
    assert weights["WILD"] == 0.05, "6.7% rounds down to its step"
    assert weights["BIG"] == 0.15


def test_rounding_never_takes_a_sector_over_its_cap() -> None:
    weights = clean_within(
        [0.115, 0.115, 0.115, 0.655],
        [0.15, 0.15, 0.15, None],
        ["Tech", "Tech", "Tech", None],
        0.35,
    )

    assert sum(weights[:3]) <= 0.35 + 1e-9
    assert sum(weights) == pytest.approx(1)


def test_each_accounts_share_still_sums_to_its_picks_weight() -> None:
    others = [f"S{i}" for i in range(7)]
    candidates = [_candidate("BIG"), *(_candidate(s) for s in others)]
    picks = [
        _pick(
            "BIG",
            0.30,
            allocations=[
                PickAllocation(portfolio=1, weight=0.20),
                PickAllocation(portfolio=2, weight=0.10),
            ],
        ),
        *(_pick(s, 0.10, allocations=[PickAllocation(portfolio=1, weight=0.10)]) for s in others),
    ]

    report = _limited(picks, _context(candidates))

    for pick in report.picks:
        assert sum(a.weight for a in pick.allocations) == pytest.approx(pick.weight)
    big = report.picks[0]
    assert [a.weight for a in big.allocations] == [pytest.approx(0.10), pytest.approx(0.05)]


def test_a_list_that_is_not_recurring_is_left_as_claude_weighted_it() -> None:
    candidates = [_candidate("BIG", volatility=0.6), _candidate("S1"), _candidate("S2")]

    report = _limited(
        [_pick("BIG", 0.6), _pick("S1", 0.2), _pick("S2", 0.2)],
        _context(candidates, recurring=False),
    )

    assert _weights(report) == {"BIG": 0.6, "S1": 0.2, "S2": 0.2}
    assert report.limits_notice is None


def _sized(picks: list[Pick], context: PicksContext) -> dict[str, float]:
    return _weights(sized_report(_report(picks), context))


def test_stocks_are_sized_by_one_over_their_volatility_at_equal_conviction() -> None:
    context = _context([_candidate("CALM", 0.2), _candidate("WILD", 0.4)])
    weights = _sized([_pick("CALM", 0.5), _pick("WILD", 0.5)], context)
    assert weights["CALM"] == pytest.approx(2 * weights["WILD"]), "2:1"
    assert sum(weights.values()) == pytest.approx(1)


def test_conviction_tilts_a_stocks_size_within_bounds() -> None:
    context = _context([_candidate("HIGH"), _candidate("LOW")])
    picks = [
        _pick("HIGH", 0.5).model_copy(update={"conviction": "high"}),
        _pick("LOW", 0.5).model_copy(update={"conviction": "low"}),
    ]
    weights = _sized(picks, context)
    assert weights["HIGH"] / weights["LOW"] == pytest.approx(1.5 / 0.6)


def test_funds_keep_claudes_weights_and_claudes_own_are_kept_beside() -> None:
    context = _context(
        [_candidate("A", 0.2), _candidate("B", 0.4), _candidate("FUND", 0.1, etf=True)]
    )
    report = sized_report(
        _report([_pick("A", 0.1), _pick("B", 0.5), _pick("FUND", 0.4, kind="etf")]), context
    )
    weights = _weights(report)
    assert weights["FUND"] == pytest.approx(0.4), "the fund sleeve is Claude's call"
    assert weights["A"] == pytest.approx(0.4) and weights["B"] == pytest.approx(0.2)
    assert {p.symbol: p.claude_weight for p in report.picks} == {"A": 0.1, "B": 0.5, "FUND": 0.4}


def test_a_stock_without_a_volatility_is_sized_by_its_sectors_median_or_a_typical_one() -> None:
    from app.models.picks import SectorSnapshot

    context = _context(
        [_candidate("KNOWN", 0.3, sector="Tech"), _candidate("NEW", None, sector="Tech")]
    ).model_copy(
        update={"sectors": [SectorSnapshot(sector="Tech", stocks=9, median_volatility=0.6)]}
    )
    weights = _sized([_pick("KNOWN", 0.5), _pick("NEW", 0.5), _pick("ODD", 0.0)], context)
    assert weights["KNOWN"] == pytest.approx(2 * weights["NEW"]), "the sector's 60%"
    assert weights["KNOWN"] / weights["ODD"] == pytest.approx(UNKNOWN_VOLATILITY / 0.3)


def test_a_calm_stock_is_sized_as_if_its_volatility_were_12_percent() -> None:
    context = _context([_candidate("STILL", 0.05), _candidate("NORMAL", 0.24)])
    weights = _sized([_pick("STILL", 0.5), _pick("NORMAL", 0.5)], context)
    assert weights["STILL"] == pytest.approx(2 * weights["NORMAL"])


def test_who_sizes_follows_the_profile_and_recurring_lists_default_to_risk() -> None:
    assert sizes_by_risk(PicksProfile(recurring=True))
    assert not sizes_by_risk(PicksProfile(recurring=False))
    assert not sizes_by_risk(PicksProfile(recurring=True, sizing="claude"))
    assert sizes_by_risk(PicksProfile(recurring=False, sizing="risk"))
    context = _context([_candidate("A", 0.2), _candidate("B", 0.4)], recurring=False)
    report = sized_report(_report([_pick("A", 0.3), _pick("B", 0.7)]), context)
    assert _weights(report) == {"A": 0.3, "B": 0.7}, "Claude's weights, left as they were"
    assert all(p.claude_weight is None for p in report.picks)


def test_sizing_never_makes_a_taxed_sale_claude_did_not_choose() -> None:
    """A taxed holding Claude kept at its weight is not sized below it; one Claude trimmed
    may go down to Claude's own weight, no further; the other stocks share the rest."""
    held = [
        _held("KEPT", 0.3, True),
        _held("TRIM", 0.3, True),
    ]
    context = _context(
        [_candidate(s, 0.2) for s in ("KEPT", "TRIM", "NEW1", "NEW2")], holdings=held
    )
    picks = [_pick("KEPT", 0.3), _pick("TRIM", 0.1), _pick("NEW1", 0.3), _pick("NEW2", 0.3)]
    weights = _sized(picks, context)
    assert weights["KEPT"] == pytest.approx(0.3), "not cut below its weight"
    assert weights["TRIM"] == pytest.approx(0.7 / 3), "equal shares of what is left"
    assert weights["NEW1"] == pytest.approx(weights["TRIM"])
    assert sum(weights.values()) == pytest.approx(1)


def test_the_limits_notice_counts_a_cut_from_claudes_own_weight() -> None:
    others = [f"S{i}" for i in range(7)]
    candidates = [
        _candidate("BIG", volatility=0.25),
        _candidate("CALM", volatility=0.12),
        *(_candidate(s) for s in others[1:]),
    ]
    # BIG was sized down from Claude's 30% to 20%, then cut to 15%: Claude's weight is
    # named. CALM was sized up from Claude's 10% to 25%, then cut to 15%: still more than
    # Claude chose, so it is no cut from Claude's and is not named.
    picks = [
        _pick("BIG", 0.20, claude_weight=0.30),
        _pick("CALM", 0.25, claude_weight=0.10),
        *(_pick(s, 0.55 / 6, claude_weight=0.10) for s in others[1:]),
    ]
    report = _limited(picks, _context(candidates))
    assert _weights(report)["BIG"] == pytest.approx(0.15)
    assert _weights(report)["CALM"] == pytest.approx(0.15)
    assert report.limits_notice == (
        "PyQxel cut BIG from 30% to 15% to keep the list within the limits for a moderate "
        "profile, and spread the rest over the other picks."
    )
