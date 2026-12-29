"""Tests for one stock's screening metrics."""

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from app.stats.screening import (
    fundamental_metrics,
    liquidity,
    market_cap_ranks,
    month_figures,
    price_metrics,
    screen_metrics,
    user_screen_metrics,
)
from app.models.screener import ProviderScreenMetrics
from tests.financials import sample_financials

TODAY = date(2026, 10, 1)


def _prices(closes: list[float] | np.ndarray, volume: float = 1_000.0) -> pd.DataFrame:
    """Daily closes and a constant volume on business days ending before ``TODAY``."""
    index = pd.bdate_range(end="2026-09-30", periods=len(closes))
    return pd.DataFrame({"Close": closes, "Volume": volume}, index=index)


def test_liquidity_averages_the_last_three_months() -> None:
    """Dollar volume averages close times volume over the last 63 days only."""
    closes = [1.0] * 100 + [10.0] * 63

    trading = liquidity(_prices(closes, volume=1_000.0))

    assert trading is not None
    assert (trading.price, trading.avg_dollar_volume) == (10.0, 10_000.0)


def test_momentum_returns_skip_the_latest_month() -> None:
    """12-1 momentum runs from 252 to 21 trading days back; shorter returns end today."""
    closes = pd.Series(np.arange(1.0, 301.0))

    metrics = price_metrics(closes)

    assert metrics["return_1m"] == pytest.approx(300 / 279 - 1)
    assert metrics["return_3m"] == pytest.approx(300 / 237 - 1)
    assert metrics["return_6m"] == pytest.approx(300 / 174 - 1)
    assert metrics["momentum_12_1"] == pytest.approx(279 / 48 - 1)
    assert metrics["max_drawdown"] == 0.0


def test_short_histories_have_no_long_returns() -> None:
    """A recent listing has no 6-month or 12-1 momentum."""
    metrics = price_metrics(pd.Series(np.linspace(10.0, 12.0, 60)))

    assert metrics["return_1m"] is not None
    assert (metrics["return_6m"], metrics["momentum_12_1"]) == (None, None)


def test_volatility_and_drawdown_cover_the_last_year() -> None:
    """A fall before the last year does not count; one within it does."""
    closes = pd.Series([100.0] * 10 + [50.0] + [100.0] * 260 + [80.0, 100.0])

    metrics = price_metrics(closes)

    assert metrics["max_drawdown"] == pytest.approx(-0.2)
    assert metrics["volatility"] is not None and metrics["volatility"] > 0


def _factors(dates: pd.DatetimeIndex, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    table = pd.DataFrame(
        rng.normal(0, 0.01, (len(dates), 4)), index=dates, columns=["Mkt-RF", "SMB", "HML", "Mom"]
    )
    table["RF"] = 0.0
    return table


def test_screen_metrics_combine_prices_fundamentals_and_betas() -> None:
    """A stock built to have a market beta of 1.5 gets it back, beside its valuation."""
    dates = pd.bdate_range(end="2026-09-30", periods=300)
    factors = _factors(dates)
    returns = 1.5 * factors["Mkt-RF"] + np.random.default_rng(1).normal(0, 0.002, len(dates))
    closes = 100.0 * (1.0 + returns).cumprod()
    prices = pd.DataFrame({"Close": closes, "Volume": 1e6}, index=dates)

    metrics = screen_metrics(prices, 1_000.0, sample_financials(), factors, TODAY)

    assert metrics is not None
    assert metrics.beta_market == pytest.approx(1.5, abs=0.05)
    assert metrics.factor_r_squared is not None and metrics.factor_r_squared > 0.9
    assert metrics.pe_ratio == 10.0
    assert metrics.revenue_growth == 0.1


def test_betas_are_null_without_factor_data() -> None:
    """Without factors the other metrics are still computed."""
    metrics = screen_metrics(_prices(np.linspace(10, 20, 300)), 1e9, None, None, TODAY)

    assert metrics is not None
    assert metrics.beta_market is None and metrics.pe_ratio is None
    assert metrics.return_1m is not None


def test_stale_financials_give_no_ratios() -> None:
    """A company years behind on filing is not valued on old figures."""
    stale = sample_financials(latest_period_end=TODAY - timedelta(days=800))

    metrics = fundamental_metrics(stale, 10.0, 1_000.0, TODAY)

    assert all(value is None for value in metrics.values())


def test_market_cap_ranks_put_the_largest_first() -> None:
    assert market_cap_ranks({"S": 1.0, "L": 100.0, "M": 10.0}) == {"L": 1, "M": 2, "S": 3}


def test_a_companys_share_classes_share_its_market_cap_rank() -> None:
    """GOOGL and GOOG are one company: both take its rank, and the next company is next."""
    caps = {"GOOGL": 2.0e12, "GOOG": 1.9e12, "AMZN": 1.8e12, "BIG": 3.0e12, "ETF": 0.0}
    companies = {"GOOGL": 7, "GOOG": 7, "AMZN": 8, "BIG": 9, "ETF": None}

    assert market_cap_ranks(caps, companies) == {
        "BIG": 1,
        "GOOGL": 2,
        "GOOG": 2,
        "AMZN": 3,
        "ETF": 4,
    }


def test_foreign_statements_are_valued_in_dollars() -> None:
    """Statements in another currency are converted at its rate; without one, only the
    multiples comparing them with market cap are left out."""
    financials = sample_financials(
        accounting_standard="IFRS", currency="DKK", latest_period_end=TODAY - timedelta(days=60)
    )

    converted = fundamental_metrics(financials, 10.0, 1_000.0, TODAY, {"DKK": 0.5})
    unconverted = fundamental_metrics(financials, 10.0, 1_000.0, TODAY, {})

    # 1,000 / (100 DKK x 0.5).
    assert converted["pe_ratio"] == 20.0
    assert unconverted["pe_ratio"] is None and unconverted["price_to_sales"] is None
    assert converted["net_margin"] == unconverted["net_margin"] == 0.25
    assert unconverted["revenue_growth"] == 0.1


def test_nearness_to_the_years_high_the_weeks_return_and_the_largest_daily_gain() -> None:
    """B9's figures, from the same closes: the latest over the highest of 252 sessions
    (an older high does not count), five sessions' return, and the month's best day."""
    closes = pd.Series([200.0] * 10 + [100.0] * 260 + [110.0] * 4 + [120.0] * 5)

    metrics = price_metrics(closes)

    assert metrics["high_52w_ratio"] == pytest.approx(1.0), "the year's high is today's"
    assert metrics["return_1w"] == pytest.approx(120 / 110 - 1)
    assert metrics["max_daily_return_1m"] == pytest.approx(0.1), "100 to 110"
    falling = price_metrics(pd.Series([100.0] * 250 + [80.0] * 10))
    assert falling["high_52w_ratio"] == pytest.approx(0.8)
    assert price_metrics(pd.Series(np.linspace(10.0, 12.0, 60)))["high_52w_ratio"] is None


def test_without_a_history_the_providers_figures_stand_in_for_b9s() -> None:
    """Finnhub's 5-day return and 52-week high, from the same answer, fill what a price
    history would; the month's best day stays empty."""
    from app.models.screener import ProviderScreenMetrics
    from app.stats.screening import user_screen_metrics

    provider = ProviderScreenMetrics(
        market_cap=1e10,
        price=90.0,
        average_volume=1e6,
        return_1w=0.02,
        week_52_high=100.0,
        drawdown_52w=-0.3,
    )
    metrics = user_screen_metrics(provider, None, None, None, None, TODAY)

    assert metrics is not None
    assert metrics.return_1w == pytest.approx(0.02)
    assert metrics.high_52w_ratio == pytest.approx(0.9)
    assert metrics.max_drawdown == pytest.approx(-0.3), "the 52-week high to a later low"
    assert metrics.max_daily_return_1m is None and metrics.return_1m is None


def test_the_months_figures_stop_at_the_screeners_date() -> None:
    """A price history fetched later than the screener's other figures gives the month up
    to the screener's own date, and one that stopped well before it gives none."""
    days = pd.bdate_range(end="2026-12-24", periods=60)
    closes = pd.Series(np.linspace(100.0, 159.0, 60), index=days)

    whole = month_figures(closes, None)
    assert whole["return_1m"] == pytest.approx(159 / 138 - 1)
    assert whole["max_daily_return_1m"] == pytest.approx(1 / 138)
    earlier = month_figures(closes, days[-3].date())
    assert earlier["return_1m"] == pytest.approx(157 / 136 - 1)
    assert month_figures(closes, days[-1].date() + timedelta(days=6)) == {}
    assert month_figures(closes.tail(10), None) == {}, "too few closes for a month"
    assert month_figures(closes.tail(0), days[-1].date()) == {}


def test_without_a_history_the_three_month_return_is_the_providers() -> None:
    provider = ProviderScreenMetrics(
        market_cap=1e9, price=20.0, average_volume=1e6, return_3m=0.07, return_6m=0.1
    )
    metrics = user_screen_metrics(provider, None, None, None, None, TODAY)
    assert metrics is not None
    assert (metrics.return_1m, metrics.return_3m, metrics.return_6m) == (None, 0.07, 0.1)
