"""Risk and skill measures of Claude's Picks: for one list, and for a record of several.

Every measure is taken from daily returns, the same ones the performance chart draws, so
they apply to every stored list, however old, with nothing stored when it was made. The
ratios need :data:`MIN_RATIO_DAYS` trading days, about a month, since a ratio taken from a
week of returns is noise; a weekly list therefore gets its drawdown and hit rate alone,
and its ratios come from a record of several weekly lists.

A record runs the chosen lists side by side, each with an equal share on the days it is
held: lists one after another (weekly picks) chain into one record, and lists that overlap
(a yearly list beside weekly ones) are blended on the days they share. Days no chosen list
is held are left out, as money waiting between lists is not the picks' doing.

Returns beyond cash are measured against 4-week Treasury bills, from the Treasury with no
key; without them, cash counts as earning nothing.
"""

import math

import numpy as np
import pandas as pd

from app.models.picks import RiskStats

TRADING_DAYS_PER_YEAR: int = 252
"""Trading days in a year, for annualizing daily figures."""

MIN_RATIO_DAYS: int = 20
"""Fewest daily returns the ratios (Sharpe, Sortino, beta, alpha, and the information
ratio) and the volatility are taken from: about a month of trading days."""

FLAT: float = 1e-12
"""A spread of returns this small counts as none, so no ratio is divided by it."""


def daily_returns(gains: pd.Series) -> pd.Series:
    """Each day's return from ``gains``, the gain since the start on each trading day, as
    the performance series holds it; the start day itself, the base, has none."""
    values = 1.0 + gains.dropna().astype(float)
    return values.pct_change().dropna()


def max_drawdown(returns: pd.Series) -> float | None:
    """The largest fall from a high of the value ``returns`` compound to, as a negative
    decimal (0 when it never fell); ``None`` without returns."""
    if returns.empty:
        return None
    equity = np.concatenate(([1.0], np.cumprod(1.0 + returns.to_numpy(dtype=float))))
    peaks = np.maximum.accumulate(equity)
    return float(np.min(equity / peaks - 1.0))


def risk_stats(
    returns: pd.Series,
    cash: pd.Series | None = None,
    benchmark: pd.Series | None = None,
) -> RiskStats:
    """The measures of ``returns`` (daily, as decimals, indexed by day): its drawdown
    always, and with :data:`MIN_RATIO_DAYS` or more, its yearly volatility, Sharpe and
    Sortino ratios over ``cash`` (each day's bill return; none counts as zero), and,
    against ``benchmark``'s returns on the same days, beta, yearly alpha, and the
    information ratio."""
    returns = returns.replace([np.inf, -np.inf], np.nan).dropna()
    days = len(returns)
    drawdown = max_drawdown(returns)
    if days < MIN_RATIO_DAYS:
        return RiskStats(trading_days=days, max_drawdown=drawdown)
    scale = math.sqrt(TRADING_DAYS_PER_YEAR)
    rate = (
        cash.reindex(returns.index).fillna(0.0)
        if cash is not None
        else pd.Series(0.0, index=returns.index)
    )
    excess = returns - rate
    spread = float(returns.std(ddof=1))
    sharpe = float(excess.mean() / spread * scale) if spread > FLAT else None
    downside = float(np.sqrt(np.mean(np.minimum(excess.to_numpy(dtype=float), 0.0) ** 2)))
    sortino = float(excess.mean() / downside * scale) if downside > FLAT else None
    beta = alpha = information = None
    if benchmark is not None:
        joined = pd.DataFrame({"r": returns, "b": benchmark, "c": rate}).dropna()
        if len(joined) >= MIN_RATIO_DAYS:
            variance = float(joined["b"].var(ddof=1))
            if variance > FLAT:
                beta = float(joined["r"].cov(joined["b"]) / variance)
                alpha = float(
                    ((joined["r"] - joined["c"]).mean() - beta * (joined["b"] - joined["c"]).mean())
                    * TRADING_DAYS_PER_YEAR
                )
            active = joined["r"] - joined["b"]
            tracking = float(active.std(ddof=1))
            if tracking > FLAT:
                information = float(active.mean() / tracking * scale)
    return RiskStats(
        trading_days=days,
        max_drawdown=drawdown,
        volatility=spread * scale,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        beta=beta,
        alpha=alpha,
        information_ratio=information,
    )


def blended_returns(curves: list[pd.Series]) -> pd.Series:
    """The daily returns of running ``curves`` (each list's daily returns) side by side,
    each an equal share on the days it is held: one after another they chain, and where
    they overlap they are averaged. Days none is held are left out."""
    kept = [curve.dropna() for curve in curves if not curve.dropna().empty]
    if not kept:
        return pd.Series(dtype=float)
    return pd.concat(kept, axis=1).mean(axis=1, skipna=True).sort_index()
