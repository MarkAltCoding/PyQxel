"""How much a list of picks may swing, and where the market stands, from daily closes.

A plan's volatility comes from a year of its positions' daily returns, their covariance
shrunk toward a common variance (Ledoit and Wolf 2004), which keeps a dozen positions'
estimate steady on a year of data; its beta is measured against SPY's returns over the
same days. Both are shown beside a target by risk tolerance, as advice only: nothing is
scaled automatically. The market's regime (SPY against its 200-day average, its
volatility over a month and a year, and the holdings' drawdown from their peak) is given
to Claude as facts. No network: the endpoint passes the closes in.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date

import numpy as np
import pandas as pd

from app.models.picks import MarketRegime, PlanRisk, RiskContribution

TRADING_DAYS: int = 252
"""Trading days in a year, which annualizes daily volatility."""

MIN_DAYS: int = 60
"""The fewest days of returns all positions share for a plan's estimate: about three
months, below which the covariance says too little."""

MONTH_DAYS: int = 21
"""Trading days in a month, for the market's recent volatility."""

AVERAGE_DAYS: int = 200
"""Days in the long moving average the market is measured against."""

RISK_TARGETS: dict[str, float] = {"conservative": 0.12, "moderate": 0.16}
"""The annual volatility a plan aims to stay under, by risk tolerance: about two thirds
and five sixths of the S&P 500's long-run 18% or so. Aggressive and no tolerance set have
none, and show the estimate alone."""

TOP_CONTRIBUTORS: int = 5
"""How many of the positions that add the most to the plan's swings are named."""


def ledoit_wolf(returns: np.ndarray) -> np.ndarray:
    """The covariance of ``returns`` (one row a day, one column a position) shrunk toward
    a scaled identity by the weight Ledoit and Wolf (2004) show is best for the data:
    little with many days and few positions, more as positions approach days."""
    days, assets = returns.shape
    centered = returns - returns.mean(axis=0)
    sample: np.ndarray = centered.T @ centered / days
    mean_variance = float(np.trace(sample)) / assets
    target = mean_variance * np.eye(assets)
    distance = float(np.sum((sample - target) ** 2)) / assets
    if distance <= 0:
        return sample
    # Each day's outer product's distance from the sample, summed, without forming them.
    norms = np.sum(centered**2, axis=1)
    spread = (float(np.sum(norms**2)) - days * float(np.sum(sample**2))) / days**2 / assets
    shrinkage = min(max(spread, 0.0), distance) / distance
    shrunk: np.ndarray = shrinkage * target + (1.0 - shrinkage) * sample
    return shrunk


def plan_risk(
    weights: Mapping[str, float],
    closes: pd.DataFrame,
    market: str,
    risk_tolerance: str | None,
    cash_like: Sequence[str] = (),
) -> PlanRisk | None:
    """The plan's estimated annual volatility and beta against ``market`` from ``closes``
    (a column per symbol), with its target and the positions that add the most to its
    swings. Positions in ``cash_like`` (money-market funds) count as cash; a position
    without closes is left out and named. ``None`` without ``MIN_DAYS`` of shared returns,
    or with nothing priced."""
    held = {s: w for s, w in weights.items() if w > 0 and s not in cash_like}
    priced = [s for s in held if s in closes.columns and closes[s].notna().sum() > MIN_DAYS]
    left_out = sorted(set(held) - set(priced))
    if not priced or market not in closes.columns:
        return None
    columns = list(dict.fromkeys([*priced, market]))
    returns = closes[columns].pct_change(fill_method=None).dropna().tail(TRADING_DAYS)
    if len(returns) < MIN_DAYS:
        return None
    w = np.array([held[s] for s in priced])
    covariance = ledoit_wolf(returns[priced].to_numpy()) * TRADING_DAYS
    variance = float(w @ covariance @ w)
    volatility = math.sqrt(max(variance, 0.0))
    daily = returns[priced].to_numpy() @ w
    index = returns[market].to_numpy()
    index_variance = float(np.var(index, ddof=1))
    beta = (
        float(np.cov(daily, index, ddof=1)[0, 1]) / index_variance if index_variance > 0 else None
    )
    shares = w * (covariance @ w) / variance if variance > 0 else np.zeros(len(priced))
    ranked = sorted(zip(priced, shares, strict=True), key=lambda pair: -pair[1])
    return PlanRisk(
        volatility=round(volatility, 4),
        beta=None if beta is None else round(beta, 2),
        target=RISK_TARGETS.get(risk_tolerance or ""),
        contributors=[
            RiskContribution(symbol=symbol, share=round(float(share), 3))
            for symbol, share in ranked[:TOP_CONTRIBUTORS]
            if share > 0
        ],
        left_out=left_out,
        days=len(returns),
        as_of=_day(returns.index[-1]),
    )


def _day(moment: date | str) -> date:
    """The calendar day of an index label."""
    day: date = pd.Timestamp(moment).date()
    return day


def market_regime(market: pd.Series, holdings: pd.Series | None = None) -> MarketRegime | None:
    """Where the market stands, from its daily ``market`` closes: its distance from its
    200-day average and its annual volatility over the last month and year; and with
    ``holdings`` (the holdings' daily value), their drawdown from the past year's peak.
    ``None`` with fewer than 200 closes."""
    closes = market.dropna()
    if len(closes) < AVERAGE_DAYS:
        return None
    returns = closes.pct_change().dropna()
    average = float(closes.tail(AVERAGE_DAYS).mean())
    year = returns.tail(TRADING_DAYS)
    month = returns.tail(MONTH_DAYS)
    drawdown = None
    if holdings is not None:
        value = holdings.dropna().tail(TRADING_DAYS + 1)
        if len(value) > MONTH_DAYS and float(value.max()) > 0:
            drawdown = round(float(value.iloc[-1] / value.max() - 1.0), 4)
    return MarketRegime(
        index_vs_average=round(float(closes.iloc[-1]) / average - 1.0, 4),
        index_volatility_1m=round(float(month.std(ddof=1)) * math.sqrt(TRADING_DAYS), 4),
        index_volatility_1y=round(float(year.std(ddof=1)) * math.sqrt(TRADING_DAYS), 4),
        portfolio_drawdown=drawdown,
        as_of=_day(closes.index[-1]),
    )
