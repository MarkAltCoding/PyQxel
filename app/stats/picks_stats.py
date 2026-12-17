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
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy import stats as scipy_stats

from app.models.picks import (
    FactorAlpha,
    MeanInterval,
    RecordAiCost,
    RiskStats,
    SharpeEvidence,
    WinShare,
)
from app.models.factors import FactorModel
from app.stats.factors import MIN_OBSERVATIONS, fit_factor_returns
from app.stats.volatility import InsufficientDataError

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


CONFIDENCE_Z: float = 1.96
"""The normal distribution's two-sided 95% point, for the intervals."""

ONE_SIDED_Z: float = 1.645
"""Its one-sided 95% point, for how long a record must be to tell a lead from luck."""

NEWEY_WEST_LAGS: int = 5
"""Lags in the Newey-West standard error of daily returns: a week of trading days."""

TRADING_DAYS_PER_WEEK: int = 5


def mean_interval(values: Sequence[float]) -> MeanInterval | None:
    """The average of ``values`` with its 95% interval from Student's t, and its t-statistic;
    ``None`` with fewer than two."""
    found = [float(v) for v in values if v is not None and math.isfinite(v)]
    count = len(found)
    if count < 2:
        return None
    mean = float(np.mean(found))
    error = float(np.std(found, ddof=1)) / math.sqrt(count)
    if error <= FLAT:
        return MeanInterval(mean=mean, low=mean, high=mean, t_stat=None, count=count)
    width = float(scipy_stats.t.ppf(0.975, count - 1)) * error
    return MeanInterval(
        mean=mean, low=mean - width, high=mean + width, t_stat=mean / error, count=count
    )


def newey_west_interval(
    daily: pd.Series, lags: int = NEWEY_WEST_LAGS, scale: float = TRADING_DAYS_PER_YEAR
) -> MeanInterval | None:
    """The average of ``daily`` returns times ``scale`` (yearly by default), with its 95%
    interval from a Newey-West standard error (Bartlett weights over ``lags`` days), which
    allows for returns that run together from day to day; ``None`` before
    :data:`MIN_RATIO_DAYS` days."""
    values = daily.replace([np.inf, -np.inf], np.nan).dropna().to_numpy(dtype=float)
    count = len(values)
    if count < MIN_RATIO_DAYS:
        return None
    mean = float(values.mean())
    centered = values - mean
    variance = float(centered @ centered) / count
    for lag in range(1, min(lags, count - 1) + 1):
        weight = 1.0 - lag / (lags + 1)
        variance += 2.0 * weight * float(centered[lag:] @ centered[:-lag]) / count
    error = math.sqrt(max(variance, 0.0) / count)
    if error <= FLAT:
        return MeanInterval(
            mean=mean * scale, low=mean * scale, high=mean * scale, t_stat=None, count=count
        )
    width = CONFIDENCE_Z * error
    return MeanInterval(
        mean=mean * scale,
        low=(mean - width) * scale,
        high=(mean + width) * scale,
        t_stat=mean / error,
        count=count,
    )


def _sharpe_per_day(returns: pd.Series, cash: pd.Series) -> float | None:
    excess = returns - cash
    spread = float(returns.std(ddof=1))
    return float(excess.mean()) / spread if spread > FLAT else None


def sharpe_evidence(
    returns: pd.Series, cash: pd.Series | None, benchmark: pd.Series
) -> SharpeEvidence | None:
    """Whether the Sharpe ratio of daily ``returns`` beats ``benchmark``'s over the same
    days by more than luck: its standard error allowing for skew and fat tails (Mertens'
    form of Lo 2002), the probabilistic Sharpe ratio, and the minimum track record length
    at 95% (Bailey and López de Prado 2012). ``None`` before :data:`MIN_RATIO_DAYS` days
    or without spread."""
    joined = pd.DataFrame({"r": returns, "b": benchmark}).replace([np.inf, -np.inf], np.nan)
    joined = joined.dropna()
    days = len(joined)
    if days < MIN_RATIO_DAYS:
        return None
    rate = (
        cash.reindex(joined.index).fillna(0.0)
        if cash is not None
        else pd.Series(0.0, index=joined.index)
    )
    own = _sharpe_per_day(joined["r"], rate)
    theirs = _sharpe_per_day(joined["b"], rate)
    if own is None or theirs is None:
        return None
    values = joined["r"].to_numpy(dtype=float)
    skew = float(scipy_stats.skew(values, bias=False))
    kurtosis = float(scipy_stats.kurtosis(values, fisher=False, bias=False))
    spread = 1.0 - skew * own + (kurtosis - 1.0) / 4.0 * own**2
    if not spread > 0:
        return None
    error = math.sqrt(spread / (days - 1))
    probabilistic = float(scipy_stats.norm.cdf((own - theirs) / error))
    needed = weeks = None
    if own > theirs:
        needed = math.ceil(1 + spread * (ONE_SIDED_Z / (own - theirs)) ** 2)
        weeks = max(0, math.ceil((needed - days) / TRADING_DAYS_PER_WEEK))
    scale = math.sqrt(TRADING_DAYS_PER_YEAR)
    return SharpeEvidence(
        sharpe=own * scale,
        benchmark_sharpe=theirs * scale,
        standard_error=error * scale,
        probabilistic=probabilistic,
        trading_days=days,
        days_needed=needed,
        weeks_more=weeks,
    )


def wilson(successes: int, trials: int, z: float = CONFIDENCE_Z) -> WinShare | None:
    """The share ``successes`` of ``trials`` with its Wilson score interval; ``None``
    without trials."""
    if trials <= 0:
        return None
    share = successes / trials
    middle = (share + z**2 / (2 * trials)) / (1 + z**2 / trials)
    half = (z / (1 + z**2 / trials)) * math.sqrt(
        share * (1 - share) / trials + z**2 / (4 * trials**2)
    )
    return WinShare(share=share, low=max(0.0, middle - half), high=min(1.0, middle + half))


HALF_SPREADS: tuple[tuple[float, float], ...] = (
    (1e9, 0.0002),
    (1e8, 0.0005),
    (2e7, 0.0010),
    (5e6, 0.0020),
    (0.0, 0.0040),
)
"""Rough half bid-ask spreads by average dollars traded a day, the most traded first: a
buy or a sale pays about this share of the money over the midpoint."""

BIG_FUND_HALF_SPREAD: float = 0.0001
"""A fund trading $1 billion or more a day, such as SPY, quoted a cent apart."""

UNKNOWN_HALF_SPREAD: float = 0.0020
"""For a security whose trading is unknown: on the cautious side of the middle."""


def half_spread(avg_dollar_volume: float | None, fund: bool = False) -> float:
    """The estimated half-spread of a security trading ``avg_dollar_volume`` a day."""
    if avg_dollar_volume is None or not avg_dollar_volume > 0:
        return UNKNOWN_HALF_SPREAD
    if fund and avg_dollar_volume >= HALF_SPREADS[0][0]:
        return BIG_FUND_HALF_SPREAD
    for least, spread in HALF_SPREADS:
        if avg_dollar_volume >= least:
            return spread
    return HALF_SPREADS[-1][1]


def luck_verdict(evidence: SharpeEvidence | None, benchmark: str, lists: int) -> str:
    """In a sentence, whether the record's lead over ``benchmark`` can yet be told from
    luck, from its Sharpe ratio's evidence."""
    if evidence is None:
        return (
            f"The record needs about {MIN_RATIO_DAYS} trading days before its risk-adjusted "
            f"return can be weighed against {benchmark}'s."
        )
    if evidence.weeks_more is None:
        return (
            f"Its Sharpe ratio is not ahead of {benchmark}'s so far, over {lists} "
            f"{'list' if lists == 1 else 'lists'}."
        )
    if evidence.weeks_more == 0:
        return (
            f"Its lead over {benchmark} in Sharpe ratio is already long enough to tell from "
            "luck at 95% confidence."
        )
    return (
        f"At this pace, the record needs about {evidence.weeks_more:,} more "
        f"{'week' if evidence.weeks_more == 1 else 'weeks'} before its lead over "
        f"{benchmark} could be told apart from luck."
    )


ALPHA_FACTORS: FactorModel = "carhart4"
"""The factor model a record's alpha is taken over: the market, size, value, and
momentum, as the Stock page's."""

FACTOR_DAYS: int = MIN_OBSERVATIONS
"""Fewest trading days of record a factor-adjusted alpha is taken from: about six months."""


def factor_alpha(
    returns: pd.Series, factors: pd.DataFrame, notice: str | None = None
) -> FactorAlpha | None:
    """The yearly alpha of daily ``returns`` over ``factors`` (as
    :func:`app.data.factors.fetch_factors` gives them), with its 95% interval from
    Newey-West errors and each factor's beta; ``None`` before :data:`FACTOR_DAYS` days
    with factor data. ``notice`` says which factors stood in, when not all four."""
    try:
        fit = fit_factor_returns(returns, factors, ALPHA_FACTORS)
    except InsufficientDataError:
        return None
    alpha = fit.alpha
    return FactorAlpha(
        alpha=alpha.estimate,
        low=alpha.estimate - CONFIDENCE_Z * alpha.std_error,
        high=alpha.estimate + CONFIDENCE_Z * alpha.std_error,
        loadings={exposure.factor: exposure.estimate for exposure in fit.exposures},
        trading_days=fit.observations,
        notice=notice,
    )


WEEKS_PER_YEAR: float = 52.0


@dataclass(frozen=True)
class ListCost:
    """What one list cost in Claude usage, and the money it invested."""

    dollars: float | None
    """Its cost on the Anthropic key; ``None`` when unknown (made before costs were kept,
    as lists made outside the app were until version 0.5.2)."""
    money: float | None
    """The money it invested: a rebuild's portfolio value, else the amount asked."""
    horizon_weeks: float | None
    outside: bool = False
    """Made outside the app, where only the articles read for its prompt were on the key."""
    articles_outside: bool = False
    """Made outside the app with its prompt's articles written up there too: nothing on
    the key."""


def ai_cost(lists: Sequence[ListCost]) -> RecordAiCost | None:
    """What Claude cost for ``lists``: the known costs added up, and over a year at their
    pace (each list's cost times the lists of its period a year holds, averaged) against
    the money they invest on average; ``None`` without lists."""
    if not lists:
        return None
    known = [found for found in lists if found.dollars is not None]
    uncounted = len(lists) - len(known)
    yearly = [
        (found.dollars or 0.0) * WEEKS_PER_YEAR / found.horizon_weeks
        for found in known
        if found.horizon_weeks is not None and found.horizon_weeks > 0
    ]
    yearly_dollars = sum(yearly) / len(yearly) if yearly else None
    money = [found.money for found in known if found.money is not None and found.money > 0]
    average_money = sum(money) / len(money) if money else None
    notes = []
    if uncounted:
        notes.append(
            f"{uncounted} of the {len(lists)} lists "
            f"{'adds' if uncounted == 1 else 'add'} nothing: made before costs were kept "
            "(lists made outside the app kept none before version 0.5.2)."
        )
    if any(found.outside and not found.articles_outside for found in known):
        notes.append(
            "Lists made outside the app count only the news articles read on your key for "
            "their prompts: Claude's own work there is paid for by your Claude plan."
        )
    whole = sum(1 for found in known if found.articles_outside)
    if whole:
        notes.append(
            f"{whole} of the {len(lists)} lists {'counts' if whole == 1 else 'count'} "
            f"nothing: {'its' if whole == 1 else 'their'} news articles were written up "
            "outside the app too, on your Claude plan."
        )
    notice = " ".join(notes) or None
    return RecordAiCost(
        dollars=round(sum(found.dollars or 0.0 for found in known), 4),
        lists=len(known),
        uncounted=uncounted,
        yearly_dollars=None if yearly_dollars is None else round(yearly_dollars, 2),
        yearly_share=(
            round(yearly_dollars / average_money, 6)
            if yearly_dollars is not None and average_money is not None
            else None
        ),
        notice=notice,
    )
