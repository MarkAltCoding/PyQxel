"""Tests for the record statistics that separate skill from luck: intervals, the
Newey-West error, the Sharpe ratio's evidence, the Wilson interval, the factor-adjusted
alpha, and the estimated spread cost, against values worked out by hand or by another
library.
"""

import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest
import statsmodels.api as sm
from scipy import stats as scipy_stats

from app.db.users import User
from app.models.picks import PickCandidate, PicksHolding
from app.stats.picks_performance import record, spread_cost
from app.stats.picks_stats import (
    FACTOR_DAYS,
    factor_alpha,
    half_spread,
    luck_verdict,
    mean_interval,
    newey_west_interval,
    sharpe_evidence,
    wilson,
)
from tests.test_picks import _pick
from tests.test_picks_performance import _picks

DAYS = pd.bdate_range("2026-01-02", periods=300)


def test_a_mean_has_a_t_interval_and_a_constant_one_none() -> None:
    found = mean_interval([0.01, 0.03])

    assert found is not None
    # Standard error 0.01; t with one degree of freedom at 97.5% is 12.706.
    assert found.mean == pytest.approx(0.02)
    assert found.high - found.mean == pytest.approx(0.12706, abs=1e-4)
    assert found.t_stat == pytest.approx(2.0)
    same = mean_interval([0.01, 0.01, 0.01])
    assert same is not None and same.low == same.high == pytest.approx(0.01)
    assert same.t_stat is None
    assert mean_interval([0.01]) is None


def test_the_newey_west_error_matches_statsmodels() -> None:
    rng = np.random.default_rng(7)
    noise = rng.normal(0.0005, 0.01, 250)
    # Returns that run together from day to day.
    daily = pd.Series(np.convolve(noise, [1.0, 0.5], mode="same"), index=DAYS[:250])

    found = newey_west_interval(daily, lags=5, scale=1.0)
    fitted = sm.OLS(daily.to_numpy(), np.ones(250)).fit(
        cov_type="HAC", cov_kwds={"maxlags": 5, "use_correction": False}
    )

    assert found is not None
    assert found.mean == pytest.approx(float(fitted.params[0]))
    assert (found.high - found.mean) / 1.96 == pytest.approx(float(fitted.bse[0]), rel=1e-9)
    assert newey_west_interval(daily.iloc[:10]) is None, "under a month of days"


def test_the_sharpe_ratios_evidence_allows_for_skew_and_fat_tails() -> None:
    rng = np.random.default_rng(11)
    own = pd.Series(rng.normal(0.001, 0.01, 250), index=DAYS[:250])
    bench = pd.Series(rng.normal(0.0003, 0.01, 250), index=DAYS[:250])

    found = sharpe_evidence(own, None, bench)

    assert found is not None
    sr, sr_star = own.mean() / own.std(ddof=1), bench.mean() / bench.std(ddof=1)
    g3 = scipy_stats.skew(own, bias=False)
    g4 = scipy_stats.kurtosis(own, fisher=False, bias=False)
    spread = 1 - g3 * sr + (g4 - 1) / 4 * sr**2
    error = math.sqrt(spread / 249)
    assert found.sharpe == pytest.approx(sr * math.sqrt(252))
    assert found.standard_error == pytest.approx(error * math.sqrt(252))
    assert found.probabilistic == pytest.approx(scipy_stats.norm.cdf((sr - sr_star) / error))
    assert found.days_needed == math.ceil(1 + spread * (1.645 / (sr - sr_star)) ** 2)
    assert found.weeks_more == max(0, math.ceil((found.days_needed - 250) / 5))
    # Behind the benchmark: no length would tell a lead from luck.
    behind = sharpe_evidence(bench, None, own)
    assert behind is not None and behind.days_needed is None and behind.weeks_more is None
    assert "not ahead" in luck_verdict(behind, "SPY", 12)
    assert luck_verdict(found, "SPY", 50).startswith(
        "At this pace" if found.weeks_more else "Its lead"
    )


def test_the_share_that_beat_has_a_wilson_interval() -> None:
    found = wilson(5, 10)

    assert found is not None
    assert (found.share, found.low, found.high) == pytest.approx((0.5, 0.2366, 0.7634), abs=1e-4)
    every = wilson(3, 3)
    assert every is not None and every.high == 1.0 and every.low < 1.0
    assert wilson(0, 0) is None


def test_half_spreads_follow_how_much_trades_a_day() -> None:
    assert half_spread(2e9) == 0.0002
    assert half_spread(2e9, fund=True) == 0.0001
    assert half_spread(5e8) == 0.0005
    assert half_spread(5e7) == 0.0010
    assert half_spread(1e7) == 0.0020
    assert half_spread(1e6) == 0.0040
    assert half_spread(None) == 0.0020


def test_a_lists_spread_cost_counts_what_it_trades() -> None:
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc))
    report = picks.report.model_copy(
        update={"picks": [_pick("BIG", 0.6), _pick("SMALL", 0.4)], "sells": []}
    )
    candidates = [
        PickCandidate(symbol="BIG", name="Big", price=10.0, avg_dollar_volume=2e9, lenses=[]),
        PickCandidate(symbol="SMALL", name="Small", price=10.0, avg_dollar_volume=1e7, lenses=[]),
    ]
    new_money = picks.model_copy(
        update={
            "report": report,
            "context": picks.context.model_copy(update={"candidates": candidates}),
        }
    )
    # All of each pick is bought: 0.6 × 0.02% + 0.4 × 0.20%.
    assert spread_cost(new_money) == pytest.approx(0.6 * 0.0002 + 0.4 * 0.002)

    rebuild = new_money.model_copy(
        update={
            "context": new_money.context.model_copy(
                update={
                    "rebuild": True,
                    "portfolio_value": 1000.0,
                    "holdings": [
                        PicksHolding(
                            symbol="BIG", shares=50, value=500.0, weight=0.5, accounts=["Main"]
                        )
                    ],
                }
            )
        }
    )
    # BIG moves from 50% to 60%; SMALL is bought whole.
    assert spread_cost(rebuild) == pytest.approx(0.1 * 0.0002 + 0.4 * 0.002)


def test_the_factor_alpha_finds_a_known_intercept() -> None:
    rng = np.random.default_rng(3)
    days = pd.bdate_range("2025-01-02", periods=FACTOR_DAYS + 30)
    factors = pd.DataFrame(
        {
            "Mkt-RF": rng.normal(0.0004, 0.01, len(days)),
            "SMB": rng.normal(0.0, 0.005, len(days)),
            "HML": rng.normal(0.0, 0.005, len(days)),
            "Mom": rng.normal(0.0, 0.005, len(days)),
            "RF": 0.0001,
        },
        index=days,
    )
    returns = 0.0001 + 0.0002 + 1.2 * factors["Mkt-RF"] + rng.normal(0, 0.0005, len(days))

    found = factor_alpha(returns, factors, notice="Market only.")

    assert found is not None
    assert found.alpha == pytest.approx(0.0002 * 252, abs=0.02)
    assert found.low < found.alpha < found.high
    assert found.loadings["Mkt-RF"] == pytest.approx(1.2, abs=0.02)
    assert found.notice == "Market only."
    assert factor_alpha(returns.iloc[:30], factors) is None, "under six months"


def test_the_record_carries_its_skill_figures() -> None:
    from app.models.picks import PicksPerformance

    def measured(excess: float, start: int) -> tuple[PicksPerformance, pd.DataFrame]:
        days = DAYS[start : start + 6]
        gains = pd.DataFrame(
            {
                "picks": np.linspace(0, 0.01 + excess, 6),
                "benchmark": np.linspace(0, 0.01, 6),
            },
            index=days,
        )
        performance = PicksPerformance.model_validate(
            {
                "id": f"00000000-0000-0000-0000-00000000000{start // 5}",
                "benchmark": "SPY",
                "benchmark_name": "S&P 500 (SPY)",
                "ends_on": days[-1].date().isoformat(),
                "ended": True,
                "total_return": 0.01 + excess,
                "benchmark_return": 0.01,
                "excess_return": excess,
                "spread_cost": 0.001,
            }
        )
        return performance, gains

    result = record([measured(0.01, 0), measured(-0.002, 5), measured(0.004, 10)], "SPY")

    skill = result.skill
    assert skill is not None and skill.excess is not None and skill.beat is not None
    assert skill.excess.mean == pytest.approx(0.004) and skill.excess.count == 3
    assert skill.beat.share == pytest.approx(2 / 3)
    assert skill.spread_cost == pytest.approx(0.001)
    assert skill.excess_after_spreads == pytest.approx(0.003)
    assert skill.verdict is not None


def test_the_ai_cost_counts_lists_made_in_the_app_over_a_year() -> None:
    from app.stats.picks_stats import ListCost, ai_cost

    found = ai_cost(
        [
            ListCost(dollars=2.0, money=10_000.0, horizon_weeks=1),
            ListCost(dollars=1.0, money=30_000.0, horizon_weeks=1),
            ListCost(dollars=None, money=20_000.0, horizon_weeks=1),
        ]
    )

    assert found is not None
    assert (found.dollars, found.lists, found.uncounted) == (3.0, 2, 1)
    # $1.50 a week on average, 52 weeks, against $20,000 on average.
    assert found.yearly_dollars == pytest.approx(78.0)
    assert found.yearly_share == pytest.approx(78.0 / 20_000)
    assert found.notice is not None and "outside the app" in found.notice
    assert ai_cost([]) is None


def test_the_record_adds_only_the_cost_of_lists_made_in_the_app(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models.picks import ModelUsage, PicksUsage
    from tests.test_picks import PICKS
    from tests.test_picks_outcome import TWO_DAYS, _market, _save

    made = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=TWO_DAYS)
    in_app = made.model_copy(
        update={
            "context": made.context.model_copy(
                update={"profile": made.context.profile.model_copy(update={"amount": 10_000.0})}
            ),
            "usage": PicksUsage(
                models=[
                    ModelUsage(
                        model="claude-opus-5-5",
                        requests=1,
                        input_tokens=1,
                        output_tokens=1,
                        dollars=2.5,
                    )
                ],
                dollars=2.5,
            ),
        }
    )
    pasted = made.model_copy(update={"model": "Claude Opus 5.5 (outside the app)"})
    first = _save(user.id, in_app)
    second = _save(user.id, pasted)
    _market(monkeypatch)

    body = TestClient(app).post(f"{PICKS}/record", json={"ids": [str(first), str(second)]}).json()

    cost = body["ai_cost"]
    assert (cost["dollars"], cost["lists"], cost["uncounted"]) == (2.5, 1, 1)
    # A two-day list, 182 a year: $455 a year against $10,000.
    assert cost["yearly_dollars"] == pytest.approx(2.5 * 52 / TWO_DAYS, abs=0.01)
    assert cost["yearly_share"] == pytest.approx(2.5 * 52 / TWO_DAYS / 10_000, abs=1e-5)


def test_the_record_adds_the_article_reading_of_lists_made_outside_the_app(
    monkeypatch: pytest.MonkeyPatch, user: User
) -> None:
    """An imported list that kept what its prompt's articles cost on the key counts that
    much, and the notice says it is only the articles; one saved before keeps nothing."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models.picks import ModelUsage, PicksUsage
    from tests.test_picks import PICKS
    from tests.test_picks_outcome import TWO_DAYS, _market, _save

    made = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=TWO_DAYS)
    made = made.model_copy(
        update={
            "context": made.context.model_copy(
                update={"profile": made.context.profile.model_copy(update={"amount": 10_000.0})}
            )
        }
    )
    reading = PicksUsage(
        models=[
            ModelUsage(
                model="claude-sonnet-5-5",
                requests=4,
                input_tokens=100_000,
                output_tokens=10_000,
                dollars=0.45,
            )
        ],
        dollars=0.45,
    )
    outside = "Claude Opus 5.5 (outside the app)"
    first = _save(user.id, made.model_copy(update={"model": outside, "usage": reading}))
    second = _save(user.id, made.model_copy(update={"model": outside}))
    _market(monkeypatch)

    body = TestClient(app).post(f"{PICKS}/record", json={"ids": [str(first), str(second)]}).json()

    cost = body["ai_cost"]
    assert (cost["dollars"], cost["lists"], cost["uncounted"]) == (0.45, 1, 1)
    assert cost["yearly_share"] == pytest.approx(0.45 * 52 / TWO_DAYS / 10_000, abs=1e-6)
    assert "only the news articles" in cost["notice"] and "before version 0.5.2" in cost["notice"]
