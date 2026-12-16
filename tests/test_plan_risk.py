"""Tests for a plan's estimated swings and the market's regime: the Ledoit-Wolf covariance,
a plan of two uncorrelated assets of known volatility, its beta, target, and largest
contributors, the market's distance from its average, and the holdings' drawdown."""

import asyncio
import math

import numpy as np
import pandas as pd
import pytest

from app.api.v1.endpoints import picks as picks_route
from app.data.fetcher import DataFetchError
from app.data.panel import ClosePanel
from app.models.picks import PicksHolding
from app.stats.plan_risk import ledoit_wolf, market_regime, plan_risk

DAYS = 252
DAILY_A = 0.20 / math.sqrt(DAYS)
DAILY_B = 0.40 / math.sqrt(DAYS)


def _pattern(period: int) -> np.ndarray:
    """``DAYS`` returns of +1 and -1 in runs of ``period`` / 2: two different periods give
    sequences of mean zero, variance one, and no correlation."""
    return np.array([1.0 if (day % period) < period // 2 else -1.0 for day in range(DAYS)])


def _closes(returns: dict[str, np.ndarray]) -> pd.DataFrame:
    """Closes that start at 100 and move by ``returns``, one row a business day."""
    days = pd.bdate_range(end="2026-12-15", periods=DAYS + 1)
    return pd.DataFrame(
        {s: 100 * np.cumprod(np.concatenate([[1.0], 1 + r])) for s, r in returns.items()},
        index=days,
    )


def test_ledoit_wolf_shrinks_little_with_many_days_and_more_with_few() -> None:
    """With a year of days and two positions the shrunk covariance is nearly the sample's;
    with nearly as many positions as days it moves well toward the average variance."""
    many = np.column_stack([DAILY_A * _pattern(2), DAILY_B * _pattern(4)])
    shrunk = ledoit_wolf(many)
    assert shrunk[0, 0] == pytest.approx(DAILY_A**2, rel=0.02)
    assert shrunk[1, 1] == pytest.approx(DAILY_B**2, rel=0.02)
    assert shrunk[0, 1] == pytest.approx(0.0, abs=1e-12)

    rng = np.random.default_rng(7)
    few = rng.normal(0, 0.01, size=(30, 25))
    sample = np.cov(few, rowvar=False, ddof=0)
    off = ~np.eye(25, dtype=bool)
    assert np.abs(ledoit_wolf(few)[off]).mean() < 0.8 * np.abs(sample[off]).mean()


def test_two_uncorrelated_assets_of_known_volatility() -> None:
    """Half in an asset of 20% volatility and half in one of 40%, uncorrelated, swing
    sqrt(0.25 * 0.04 + 0.25 * 0.16), about 22.4%; the 40% one adds four fifths of it."""
    a, b = DAILY_A * _pattern(2), DAILY_B * _pattern(4)
    closes = _closes({"A": a, "B": b, "SPY": DAILY_A * _pattern(2)})

    risk = plan_risk({"A": 0.5, "B": 0.5}, closes, "SPY", "moderate")

    assert risk is not None
    assert risk.volatility == pytest.approx(math.sqrt(0.05), rel=0.01)
    assert risk.beta == pytest.approx(0.5, abs=0.01), "half in an asset that moves with SPY"
    assert risk.target == 0.16 and risk.days == DAYS
    assert [c.symbol for c in risk.contributors] == ["B", "A"]
    assert [c.share for c in risk.contributors] == pytest.approx([0.8, 0.2], abs=0.01)


def test_cash_lowers_the_estimate_and_unpriced_picks_are_named() -> None:
    """A money-market fund counts as steady cash; a pick with no closes is left out and
    named; aggressive has no target."""
    closes = _closes({"A": DAILY_A * _pattern(2), "SPY": DAILY_A * _pattern(2)})

    risk = plan_risk({"A": 0.5, "SPAXX": 0.3, "NEW": 0.2}, closes, "SPY", "aggressive", ["SPAXX"])

    assert risk is not None
    assert risk.volatility == pytest.approx(0.10, rel=0.01)
    assert risk.left_out == ["NEW"] and risk.target is None
    assert plan_risk({"NEW": 1.0}, closes, "SPY", None) is None


def test_the_regime_measures_the_market_and_the_holdings_drawdown() -> None:
    """A market 10% above its 200-day average, calm over the year but swinging this month,
    and holdings 10% below their peak."""
    calm = np.full(DAYS - 21, 0.0005)
    swings = 0.02 * _pattern(2)[:21]
    market = pd.Series(100 * np.cumprod(1 + np.concatenate([calm, swings])))
    market.iloc[-1] = market.tail(200).mean() * 1.10
    holdings = pd.Series([100.0] * 100 + [110.0] * 50 + [99.0] * 100)

    regime = market_regime(market, holdings)

    assert regime is not None
    assert regime.index_vs_average == pytest.approx(0.10, abs=0.001)
    assert regime.index_volatility_1m > regime.index_volatility_1y > 0
    assert regime.portfolio_drawdown == pytest.approx(-0.10)
    assert market_regime(market).portfolio_drawdown is None  # type: ignore[union-attr]
    assert market_regime(market.tail(150)) is None, "too few closes for the average"


def test_the_regime_values_the_holdings_at_todays_shares_with_cash_steady(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The endpoint values the holdings shown at their shares, a money-market fund and the
    cash as steady, and leaves out the regime when SPY cannot be priced."""
    days = pd.bdate_range(end="2026-12-15", periods=250)
    stock = [100.0] * 200 + [50.0] * 50
    asked: list[list[str]] = []

    async def closes(symbols: list[str], *_: object, **__: object) -> ClosePanel:
        asked.append(symbols)
        frame = pd.DataFrame({"SPY": np.linspace(400, 500, 250), "A": stock}, index=days)
        return ClosePanel(closes=frame[[s for s in symbols if s in frame]], timezones={})

    monkeypatch.setattr(picks_route, "fetch_close_panel", closes)
    held = [
        PicksHolding(symbol="A", shares=10, accounts=[]),
        PicksHolding(symbol="SPAXX", shares=500, accounts=[], value=500.0, money_market=True),
    ]

    regime = asyncio.run(picks_route._regime(held, 500.0))

    assert asked == [["SPY", "A"]], "a money-market fund is not priced"
    # From 1,000 + 1,000 steady to 500 + 1,000: a quarter below the peak.
    assert regime is not None and regime.portfolio_drawdown == pytest.approx(-0.25)

    async def failing(*_: object, **__: object) -> ClosePanel:
        raise DataFetchError("no key")

    monkeypatch.setattr(picks_route, "fetch_close_panel", failing)
    assert asyncio.run(picks_route._regime(held, None)) is None
