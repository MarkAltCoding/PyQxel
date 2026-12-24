"""Multi-asset routes: how a set of assets moves together, simulated portfolio outcomes,
and Claude's review of the saved portfolio."""

import asyncio
import hashlib
import math
import logging
import re
import time
from collections.abc import AsyncIterator, Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.text import listed
from app.core.clock import market_today
from app.ai.cache import request_slot
from app.ai.claude import AIRateLimitError, AnalysisError, Written, anthropic_client
from app.ai.external import (
    PASTED_MODEL,
    ExternalResponseError,
    parse_response,
    outside_effort,
    pasted_model,
    render_prompt,
)
from app.ai.outside_articles import (
    articles_from_jobs,
    new_outcomes,
    outside_articles,
    with_write_ups,
)
from app.ai.portfolio import (
    review_messages,
    review_research_task,
    stream_portfolio_review,
    write_portfolio_review,
)
from app.ai.prompt_budget import Fitted, fit_to_window
from app.ai.prompts import PORTFOLIO_SYSTEM_PROMPT
from app.ai.web import add_web_research, with_web_research
from app.api.auth import CurrentUser
from app.api.limits import MAX_OFFSET, one_import, one_stream
from app.api.v1.endpoints.markets import DEFAULT_REVIEW_HORIZON_DAYS
from app.api.v1.endpoints.picks import (
    UNATTENDED,
    first_pass_earnings,
    COMPETITOR_STOCKS,
    NO_FIRST_PASS,
    FirstPassPlan,
    first_pass_estimate,
    first_pass_prompts,
    fitting_wait,
    holding_facts,
    pasted_first_pass,
    read_first_pass,
    review_first_pass_plan,
    review_picks_request,
    screener_prices_notice,
    screener_candidates,
    REVIEW_PRIORITY_GROUPS,
    wait_plans,
)
from app.stats.evidence import candidate_article_chars
from app.stats.picks import taking_turns
from app.api.v1.endpoints.research import ai_error, anthropic_key, check_ai_limits
from app.core.config import get_settings
from app.core.credentials import current_provider_keys
from app.api.v1.endpoints.backtest import attribute, equity_points, load_benchmark, load_factors
from app.api.v1.endpoints.stocks import (
    COVERAGE_TOLERANCE,
    PERIOD_OFFSETS,
    PERIODS_PER_YEAR,
    upstream_error,
)
from app.data.cash import MONEY_MARKET_PRICE, is_money_market
from app.data.exchange_rates import dollars_per_unit
from app.data.funds import fetch_fund_profile
from app.stats.fund_stats import look_through
from app.data.fetcher import (
    HISTORY_NOTICE,
    DataFetchError,
    fetch_price_history,
    fetch_ticker_info,
)
from app.data.panel import MAX_CONCURRENT_DOWNLOADS, fetch_close_panel
from app.db.picks import latest_picks
from app.db.screener import shared_universe, universe_stocks, user_universe
from app.data.contribution_limits import contribution_limits
from app.data.articles import articles_left_unread
from app.db.publisher_outcomes import record_outcomes
from app.db.follow import stop_following
from app.db.holdings import (
    account_settings,
    get_holdings,
    get_portfolio_name,
    list_portfolios,
    replace_holdings,
    save_account_settings,
)
from app.db.portfolio_analyses import (
    ReviewGroup,
    delete_portfolio_analysis,
    get_portfolio_analysis,
    list_portfolio_analyses,
    find_recent_portfolio_analysis,
    holdings_key,
    latest_portfolio_analysis,
    save_portfolio_analysis,
)
from app.db.session import get_session, get_sessionmaker
from app.db.timings import search_timer, timed_writing, writing_timer
from app.db.simulations import (
    recent_simulations,
    delete_simulation,
    get_simulation,
    list_simulations,
    save_simulation,
)
from app.models.portfolio import (
    CopulaFitResponse,
    CopulaRequest,
    GainWindow,
    GaussianCopula,
    HoldingChange,
    HoldingChangesResponse,
    HoldingRange,
    HoldingRangesResponse,
    HoldingShares,
    HoldingsResponse,
    HoldingsUpdate,
    HoldingValue,
    PortfolioSummary,
    Holding,
    LeftOutHolding,
    MAX_PORTFOLIOS,
    MAX_SYMBOLS,
    Matrix,
    PairDependence,
    PortfolioList,
    PortfolioNumber,
    default_portfolio_name,
    PortfolioPeriod,
    StudentTCopula,
)
from app.models.backtest import (
    AssetBacktest,
    PortfolioBacktestRequest,
    PortfolioBacktestResponse,
)
from app.models.external import (
    PortfolioPromptExport,
    PortfolioReviewImport,
    ReviewArticlesImport,
    ReviewFirstPassImport,
)
from app.models.outside_articles import OutsideArticles
from app.models.first_pass import FirstPassEstimate, FirstPassPromptExport, FirstPassResult
from app.models.factors import RISK_FREE
from app.models.picks import (
    MAX_CANDIDATE_EVENTS,
    WHOLE_SCREENER_EVENTS,
    PickCandidate,
    PicksForReview,
    PicksResponse,
    ReviewedPick,
    WaitPlans,
)
from app.models.accounts import (
    ACCOUNT_TYPE_NAMES,
    CAPPED_ACCOUNT_TYPES,
    AccountSettings,
    ContributionLimits,
    tax_treatment,
)
from app.models.portfolio_analysis import (
    ReviewCandidates,
    ReviewDependence,
    ReviewSimulation,
    TailPair,
    AccountOrders,
    PortfolioReviewList,
    AccountPlan,
    AccountShares,
    AccountValue,
    AssetRisk,
    GroupMode,
    InvestorProfile,
    PairCorrelation,
    PlannedTrade,
    PortfolioAnalysisRequest,
    PortfolioAnalysisResponse,
    PortfolioContext,
    PortfolioReview,
    PortfolioRiskStats,
    RebalancePlan,
    TargetPosition,
)
from app.models.research import AnalysisDelta, AnalysisStreamError
from app.models.web import WebSearchQuery
from app.models.simulation import (
    MAX_DRAWS,
    MAX_HORIZON_DAYS,
    MAX_PATH_DAYS,
    Percentile,
    SimulationList,
    SimulationRequest,
    SimulationResponse,
)
from app.models.stock import SYMBOL_PATTERN, FundProfile, TickerInfo
from app.stats.backtest import cash_returns, run_portfolio_backtest, strategy_for
from app.stats.copulas import (
    CopulaFit,
    PairTau,
    asynchronous_trading_warning,
    fit_copulas,
    pairwise_kendall,
)
from app.stats.evidence import focus_note, news_focus
from app.stats.monte_carlo import SimulationError, simulate_portfolio
from app.stats.performance import change_since, price_range
from app.stats.panel import (
    ReturnPanel,
    first_date,
    latest_start_cut,
    return_panel,
    usable_return_panel,
)
from app.stats.portfolio_risk import portfolio_stats, ranked_pairs
from app.stats.rebalance import CASH, Target, plan_trades
from app.stats.ewma import fit_ewma
from app.stats.volatility import InsufficientDataError

logger = logging.getLogger(__name__)

router = APIRouter()

Session = Annotated[AsyncSession, Depends(get_session)]

PortfolioQuery = Annotated[
    PortfolioNumber,
    Query(description=f"Which of your saved portfolios, from 1 to {MAX_PORTFOLIOS}."),
]

MAX_CONCURRENT_SIMULATIONS: int = 2
"""Simulations computed at once; each occupies a CPU core for up to a few seconds."""

SIMULATION_QUEUE_SECONDS: float = 30.0
"""How long a simulation waits for a free slot before the request is turned away."""

_simulation_slots = asyncio.Semaphore(MAX_CONCURRENT_SIMULATIONS)

STRONG_AIC_DIFFERENCE: float = 10.0
"""AIC gap below which neither copula is clearly better."""


def _matrix(values: np.ndarray) -> Matrix:
    """Convert a numpy matrix to rows of floats."""
    return [[float(value) for value in row] for row in values]


def _window_start(period: PortfolioPeriod, months: int | None = None) -> pd.Timestamp:
    """Where the requested window starts: ``months`` back when given, else ``period``."""
    offset = PERIOD_OFFSETS[period] if months is None else pd.DateOffset(months=months)
    return pd.Timestamp.now().normalize() - offset


def _window_notice(
    panel: ReturnPanel, closes: pd.DataFrame, period: PortfolioPeriod, months: int | None = None
) -> str | None:
    """Say when the fit starts well after the requested window, and which asset is why."""
    first = pd.Timestamp(panel.returns.index[0])
    requested = _window_start(period, months)
    if first - requested <= COVERAGE_TOLERANCE:
        return None
    latest = max(closes.columns, key=lambda symbol: first_date(closes[str(symbol)]))
    return (
        f"The fit starts {first.date()}, not {requested.date()}, because {latest} has no "
        "earlier data; every asset must have a return on each day."
    )


def _warnings(fit: CopulaFit, timezones: dict[str, str | None]) -> list[str]:
    """Collect caveats about the comparison and the data."""
    warnings: list[str] = []
    difference = abs(fit.gaussian_aic - fit.t_aic)
    if difference < STRONG_AIC_DIFFERENCE:
        warnings.append(
            f"The two copulas' AICs differ by only {difference:.1f}, so the data do not "
            "clearly favor either."
        )
    if fit.degrees_of_freedom_at_bound:
        warnings.append(
            "The t copula's degrees of freedom reached the upper bound: the returns show no "
            "more joint extremes than a Gaussian copula implies."
        )
    if asynchronous := asynchronous_trading_warning(timezones):
        warnings.append(asynchronous)
    return warnings


def _pair(fit: CopulaFit, tail: np.ndarray, i: int, j: int, own: PairTau | None) -> PairDependence:
    """The ``i``-th and ``j``-th assets' dependence, with ``tail`` the t copula's tail
    dependence matrix, and their tau over all the history the two share when it could
    be measured."""
    return PairDependence(
        symbols=(fit.symbols[i], fit.symbols[j]),
        kendall_tau=float(fit.kendall_tau[i, j]),
        tail_dependence=float(tail[i, j]),
        empirical_lower_tail=float(fit.empirical_lower_tail[i, j]),
        empirical_upper_tail=float(fit.empirical_upper_tail[i, j]),
        own_kendall_tau=None if own is None else own.tau,
        own_observations=None if own is None else own.observations,
    )


def _response(
    fit: CopulaFit,
    panel: ReturnPanel,
    period: PortfolioPeriod,
    warnings: list[str],
    notice: str | None,
    left_out: list[LeftOutHolding],
    own_taus: dict[tuple[str, str], PairTau],
) -> CopulaFitResponse:
    """Build the response from a fit."""
    tail = fit.t_tail_dependence
    t_preferred = fit.t_aic < fit.gaussian_aic
    return CopulaFitResponse(
        symbols=fit.symbols,
        period=period,
        start=panel.returns.index[0].date(),
        end=panel.returns.index[-1].date(),
        observations=fit.observations,
        excluded_dates=panel.excluded_dates,
        kendall_tau=_matrix(fit.kendall_tau),
        gaussian=GaussianCopula(
            correlation=_matrix(fit.gaussian_correlation),
            log_likelihood=fit.gaussian_log_likelihood,
            aic=fit.gaussian_aic,
        ),
        student_t=StudentTCopula(
            correlation=_matrix(fit.t_correlation),
            degrees_of_freedom=fit.degrees_of_freedom,
            degrees_of_freedom_at_bound=fit.degrees_of_freedom_at_bound,
            log_likelihood=fit.t_log_likelihood,
            aic=fit.t_aic,
        ),
        preferred="student_t" if t_preferred else "gaussian",
        aic_difference=abs(fit.gaussian_aic - fit.t_aic),
        pairs=[
            _pair(fit, tail, i, j, own_taus.get((fit.symbols[i], fit.symbols[j])))
            for i in range(fit.dimension)
            for j in range(i + 1, fit.dimension)
        ],
        left_out=left_out,
        warnings=warnings,
        notice=notice,
    )


@router.post(
    "/copula",
    response_model=CopulaFitResponse,
    summary="Fit Gaussian and Student t copulas to several assets",
)
async def create_copula_fit(request: Annotated[CopulaRequest, Body()]) -> CopulaFitResponse:
    """Model how ``symbols`` move together, separately from how each moves alone.

    Daily returns over ``period`` are aligned on the days every asset traded and turned
    into ranks. A Gaussian copula and a Student t copula are fitted to them and compared
    by AIC. The t copula's degrees of freedom measure how much more often the assets
    have extreme days together than a Gaussian copula allows; ``pairs`` gives each pair's
    implied tail dependence alongside how often it was observed.

    Assets the fit cannot use are left out and listed in ``left_out``: money-market
    funds, whose price holds at $1; those with too little history or whose history
    starts too late, or later than ``max_history_cut`` allows; and those whose prices
    cannot be fetched. Matrices are rows in the order of the response's ``symbols``, the
    assets kept. Each pair also has ``own_kendall_tau``, over all the history the two
    share. Returns 422 when fewer than two assets can be kept, and 502 when the price
    provider fails for every one.
    """
    usable = await _load_usable_returns(request.symbols, request.period, request.max_history_cut)
    left_out = [
        *(LeftOutHolding(symbol=s, reason="cash", detail=d) for s, d in usable.cash.items()),
        *usable.left_out,
    ]
    if usable.panel.returns.shape[1] < 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="At least two holdings need enough price history to compare; "
            f"{_left_out_text(left_out)}.",
        )
    fit, own_taus = await asyncio.gather(
        asyncio.to_thread(fit_copulas, usable.panel.returns),
        asyncio.to_thread(pairwise_kendall, usable.closes),
    )
    order = {symbol: i for i, symbol in enumerate(request.symbols)}
    return _response(
        fit,
        usable.panel,
        request.period,
        _warnings(fit, usable.timezones),
        _window_notice(usable.panel, usable.closes, request.period),
        sorted(left_out, key=lambda holding: order[holding.symbol]),
        own_taus,
    ).model_copy(update={"history_cut": usable.history_cut})


def _database_error(exc: SQLAlchemyError) -> HTTPException:
    """Log a database failure and translate it into a 503."""
    logger.error("Simulation database request failed: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="The simulation database is unavailable.",
    )


async def _load_returns(
    symbols: list[str], period: PortfolioPeriod
) -> tuple[ReturnPanel, pd.DataFrame, dict[str, str | None]]:
    """Download closes and align them into returns, translating failures to HTTP errors."""
    try:
        prices = await fetch_close_panel(symbols, period=period, interval="1d")
    except DataFetchError as exc:
        raise upstream_error(exc) from exc
    try:
        panel = return_panel(prices.closes)
    except InsufficientDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return panel, prices.closes, prices.timezones


CASH_DETAIL: str = "a money-market fund, whose price holds at $1"


def _left_out_text(left_out: list[LeftOutHolding]) -> str:
    """Name each holding left out and why, as one clause."""
    return "; ".join(f"{holding.symbol}: {holding.detail}" for holding in left_out)


@dataclass(frozen=True)
class UsableReturns:
    """The returns of the holdings a model can use, and what became of the rest."""

    panel: ReturnPanel
    closes: pd.DataFrame
    """Every close of the holdings kept, before they were aligned."""
    timezones: dict[str, str | None]
    cash: dict[str, str]
    """Holdings that act as cash, in the order given, with why."""
    left_out: list[LeftOutHolding]
    """Holdings that can be used neither as an asset nor as cash, in the order given."""
    history_cut: float = 0.0
    """How much of the others' history the latest-starting holding would cut, whether or
    not it was kept."""


async def _quote_types(symbols: list[str]) -> dict[str, str | None]:
    """Each symbol's quote type, as its provider classes it; ``None`` when unknown."""
    found = await asyncio.gather(*(fetch_ticker_info(s) for s in symbols), return_exceptions=True)
    return {
        symbol: None if isinstance(info, BaseException) else info.quote_type
        for symbol, info in zip(symbols, found, strict=True)
    }


async def _load_usable_returns(
    symbols: list[str],
    period: PortfolioPeriod,
    max_history_cut: float | None = None,
    months: int | None = None,
) -> UsableReturns:
    """Download closes and align the returns of the holdings that have enough of them.

    Money-market funds are recognized by ticker or quote type and returned as cash, as
    are holdings whose price never changes. Holdings with too little history, whose
    data starts later than ``max_history_cut`` allows, or whose prices cannot be
    fetched, are left out. With ``months``, the closes are trimmed to that many months back
    from today, inside ``period``.

    Raises:
        HTTPException: 422 when no holding but cash can be used, and the statuses of
            :func:`upstream_error` when every download fails.
    """
    order = {symbol: i for i, symbol in enumerate(symbols)}
    cash = {symbol: CASH_DETAIL for symbol in symbols if is_money_market(symbol)}
    risky = [symbol for symbol in symbols if symbol not in cash]
    if not risky:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Every holding is a money-market fund, held as cash; there is nothing "
            "whose price moves to model.",
        )
    try:
        prices = await fetch_close_panel(
            risky, period=period, interval="1d", tolerate_failures=True
        )
    except DataFetchError as exc:
        raise upstream_error(exc) from exc
    closes = prices.closes
    if months is not None:
        closes = closes[pd.DatetimeIndex(closes.index) >= _window_start(period, months)]
    try:
        panel, dropped = usable_return_panel(closes, max_history_cut=max_history_cut)
    except InsufficientDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    left_out = [
        LeftOutHolding(
            symbol=symbol, reason="no_data", detail=f"its prices could not be fetched ({why})"
        )
        for symbol, why in prices.failed.items()
    ]
    left_out += [
        LeftOutHolding(symbol=d.symbol, reason=d.reason, detail=d.detail)
        for d in dropped
        if d.reason != "cash"
    ]
    cash |= {d.symbol: d.detail for d in dropped if d.reason == "cash"}
    # A fund the ticker does not mark as money market may still be one; ask the provider.
    quote_types = await _quote_types([holding.symbol for holding in left_out])
    for holding in list(left_out):
        if is_money_market(holding.symbol, quote_types.get(holding.symbol)):
            left_out.remove(holding)
            cash[holding.symbol] = CASH_DETAIL
    kept = [str(symbol) for symbol in panel.returns.columns]
    return UsableReturns(
        panel=panel,
        closes=closes[kept],
        timezones={symbol: prices.timezones.get(symbol) for symbol in kept},
        cash=dict(sorted(cash.items(), key=lambda item: order[item[0]])),
        left_out=sorted(left_out, key=lambda holding: order[holding.symbol]),
        history_cut=latest_start_cut(closes),
    )


@router.post(
    "/simulate",
    response_model=SimulationResponse,
    summary="Monte Carlo simulation of a portfolio's value",
)
async def create_simulation(
    request: Annotated[SimulationRequest, Body()], session: Session, user: CurrentUser
) -> SimulationResponse:
    """Simulate a portfolio ``horizon`` trading days ahead.

    Daily returns over ``period`` are aligned on the days every holding traded. Each
    simulated day draws how the holdings move together from a ``student_t`` or
    ``gaussian`` copula fitted to them, or from resampled historical days
    (``empirical``), and each holding's own return from its history or a fitted Student
    t. With ``rebalancing`` ``daily`` the weights are reset every day; with ``none`` the
    portfolio is bought once and held, so weights drift. Returns the distribution of
    final value, expected return, probability of loss, VaR and CVaR at 95% and 99%,
    maximum drawdowns, daily percentiles for a fan chart, and ``tail_checks`` comparing
    how often holdings crash together in the simulation with history. Pass ``seed`` from
    a previous result to reproduce it.

    Money-market funds are simulated as cash, keeping their value, and listed in
    ``cash``. Holdings with too little history, or whose data starts later than
    ``max_history_cut`` allows, are left out and listed in ``left_out``;
    the rest are scaled up to make the whole portfolio, as ``simulated`` shows.

    The result is stored and its ``id`` returned for ``GET /portfolio/simulations/{id}``;
    if the database is unavailable it is still returned, with a null ``id``.

    Returns 422 for invalid or oversized settings or when no holding but cash has enough
    history, 502 when the price provider fails for every holding, and 503 when the
    server is busy with other simulations.
    """
    usable = await _load_usable_returns(request.symbols, request.period, request.max_history_cut)
    panel = usable.panel
    kept = [str(symbol) for symbol in panel.returns.columns]
    included = sum(request.weights[symbol] for symbol in [*kept, *usable.cash])
    scaled = {
        symbol: weight / included
        for symbol, weight in request.weights.items()
        if symbol in kept or symbol in usable.cash
    }
    try:
        await asyncio.wait_for(_simulation_slots.acquire(), SIMULATION_QUEUE_SECONDS)
    except TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The server is busy with other simulations; try again shortly.",
            headers={"Retry-After": "10"},
        ) from exc
    try:
        summary = await asyncio.to_thread(
            simulate_portfolio,
            panel.returns,
            {symbol: scaled[symbol] for symbol in kept},
            horizon=request.horizon,
            paths=request.paths,
            dependence=request.dependence,
            marginals=request.marginals,
            initial_value=request.initial_value,
            seed=request.seed,
            rebalancing=request.rebalancing,
            cash={symbol: scaled[symbol] for symbol in usable.cash},
        )
    except SimulationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    finally:
        _simulation_slots.release()

    if asynchronous := asynchronous_trading_warning(usable.timezones):
        summary.warnings.append(asynchronous)
    response = SimulationResponse(
        holdings=request.holdings,
        period=request.period,
        start=panel.returns.index[0].date(),
        end=panel.returns.index[-1].date(),
        observations=panel.observations,
        excluded_dates=panel.excluded_dates,
        simulation=summary,
        simulated=[Holding(symbol=symbol, weight=weight) for symbol, weight in scaled.items()],
        cash=list(usable.cash),
        left_out=usable.left_out,
        notice=_window_notice(panel, usable.closes, request.period),
    )
    try:
        return await save_simulation(session, user.id, response)
    except SQLAlchemyError as exc:
        await session.rollback()
        logger.error("Could not store the simulation: %s", exc)
        return response


@router.post(
    "/backtest",
    response_model=PortfolioBacktestResponse,
    summary="Backtest a strategy on every holding of a portfolio",
)
async def create_portfolio_backtest(
    request: Annotated[PortfolioBacktestRequest, Body()],
) -> PortfolioBacktestResponse:
    """Run ``strategy`` on each holding and combine the holdings at their weights.

    Daily closes are aligned on the days every holding traded, as for ``/simulate``. Each
    holding's position is set by the strategy on its own prices and scaled by its weight,
    and weights are reset every day. Trades pay ``cost_bps`` per unit of turnover;
    capital not invested earns nothing, or the risk-free rate with ``cash_interest``.
    The benchmark holds the same weights, rebalanced daily, without costs.

    ``assets`` gives each holding's contribution, and ``attribution`` regresses the
    portfolio's daily returns on a factor model to separate alpha from factor exposure.
    Results are not stored.

    Returns 404 naming unknown symbols, 422 for too little shared history for the
    strategy or an unknown dual momentum benchmark, and 502 when the price provider
    fails, or the risk-free rate or dual momentum's benchmark cannot be fetched.
    """
    (panel, closes, timezones), (factors, factor_notice), benchmark = await asyncio.gather(
        _load_returns(request.symbols, request.period),
        load_factors(request.attribution, request.cash_interest, request.period),
        load_benchmark(request.strategy, request.period, "1d"),
    )
    cash = (
        cash_returns(factors[RISK_FREE], panel.closes.index)
        if request.cash_interest and factors is not None
        else None
    )
    try:
        result = await asyncio.to_thread(
            run_portfolio_backtest,
            panel.closes,
            request.weights,
            strategy_for(request.strategy, 252, benchmark),
            252,
            cost_bps=request.cost_bps,
            risk_free_rate=request.risk_free_rate,
            cash=cash,
        )
    except InsufficientDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    attribution, attribution_notice = attribute(result.returns, factors, request.attribution)
    notices = [
        _window_notice(panel, closes, request.period),
        asynchronous_trading_warning(timezones),
        factor_notice,
        attribution_notice,
    ]
    return PortfolioBacktestResponse(
        holdings=request.holdings,
        period=request.period,
        strategy=request.strategy,
        cost_bps=request.cost_bps,
        risk_free_rate=request.risk_free_rate,
        cash_interest=request.cash_interest,
        observations=panel.observations,
        excluded_dates=panel.excluded_dates,
        metrics=result.metrics,
        benchmark=result.benchmark,
        trades=result.trades,
        exposure=result.exposure,
        assets=[
            AssetBacktest(
                symbol=symbol,
                weight=part.weight,
                contribution=part.contribution,
                exposure=part.exposure,
                trades=part.trades,
            )
            for symbol, part in result.assets.items()
        ],
        attribution=attribution,
        equity_curve=equity_points(result),
        notice=" ".join(notice for notice in notices if notice) or None,
    )


@router.get("/simulations", response_model=SimulationList, summary="List stored simulations")
async def read_simulations(
    session: Session,
    user: CurrentUser,
    symbol: Annotated[
        str | None,
        Query(pattern=SYMBOL_PATTERN, description="Only simulations holding this symbol."),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> SimulationList:
    """Return stored simulations' headline figures, newest first.

    Returns 503 when the database is unavailable.
    """
    try:
        return await list_simulations(session, user.id, symbol, limit, offset)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.get(
    "/simulations/{simulation_id}",
    response_model=SimulationResponse,
    summary="A stored simulation in full",
)
async def read_simulation(
    simulation_id: UUID, session: Session, user: CurrentUser
) -> SimulationResponse:
    """Return a stored simulation with its distributions and fan chart.

    Returns 404 for unknown IDs and other users' simulations, and 503 when the database
    is unavailable.
    """
    try:
        result = await get_simulation(session, user.id, simulation_id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No simulation with ID {simulation_id}.",
        )
    return result


@router.delete(
    "/simulations/{simulation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete a stored simulation",
)
async def remove_simulation(simulation_id: UUID, session: Session, user: CurrentUser) -> Response:
    """Delete a stored simulation.

    Returns 404 for unknown IDs and other users' simulations, and 503 when the database
    is unavailable.
    """
    try:
        deleted = await delete_simulation(session, user.id, simulation_id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No simulation with ID {simulation_id}.",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _value_holdings(
    holdings: list[HoldingShares], portfolio: int = 1, name: str | None = None
) -> HoldingsResponse:
    """Price ``holdings`` concurrently and weight them by value.

    A money-market fund without a price is valued at the $1 a share it holds.
    """

    async def priced_info(symbol: str) -> tuple[TickerInfo, float | None]:
        # The info and the dollars a unit of its price's currency is worth.
        info = await fetch_ticker_info(symbol)
        return info, await dollars_per_unit(info.currency)

    results = await asyncio.gather(
        *(priced_info(holding.symbol) for holding in holdings), return_exceptions=True
    )
    valued: list[HoldingValue] = []
    # The holdings without a price, by why, so one reason is given once.
    failures: dict[str, list[str]] = {}
    for holding, result in zip(holdings, results, strict=True):
        if isinstance(result, DataFetchError):
            if is_money_market(holding.symbol):
                valued.append(
                    HoldingValue(
                        symbol=holding.symbol,
                        shares=holding.shares,
                        price=MONEY_MARKET_PRICE,
                        value=holding.shares * MONEY_MARKET_PRICE,
                        cash=True,
                    )
                )
                continue
            failures.setdefault(str(result), []).append(holding.symbol)
            valued.append(HoldingValue(symbol=holding.symbol, shares=holding.shares))
            continue
        if isinstance(result, BaseException):
            raise result
        info, rate = result
        cash = is_money_market(holding.symbol, info.quote_type)
        local = MONEY_MARKET_PRICE if cash and not info.price else info.price
        price = None if local is None or rate is None else local * rate
        value = None if price is None else holding.shares * price
        if value is None:
            reason = (
                "No price came back: a key's limit may be used up for now."
                if local is None
                else f"No exchange rate was found for {info.currency}."
            )
            failures.setdefault(reason, []).append(holding.symbol)
        valued.append(
            HoldingValue(
                symbol=holding.symbol,
                shares=holding.shares,
                name=info.name,
                sector=info.sector,
                industry=info.industry,
                price=price,
                value=value,
                cash=cash,
                currency=info.currency,
                local_price=local if info.currency not in (None, "USD") else None,
                kind=info.quote_type,
            )
        )
    total = sum(position.value for position in valued if position.value is not None)
    for position in valued:
        if position.value is not None and total > 0:
            position.weight = position.value / total
    return HoldingsResponse(
        portfolio=portfolio,
        name=name or default_portfolio_name(portfolio),
        holdings=valued,
        total_value=total,
        priced_at=datetime.now(timezone.utc),
        notice=" ".join(
            f"Could not price {listed(symbols)}. {reason}" for reason, symbols in failures.items()
        )
        or None,
    )


@router.get("/portfolios", response_model=PortfolioList, summary="Your saved portfolios")
async def read_portfolios(session: Session, user: CurrentUser) -> PortfolioList:
    """List the portfolios you can save, five of them, with their names and how many holdings
    each has; one never saved has none. Returns 503 when the database is unavailable."""
    try:
        return PortfolioList(portfolios=await list_portfolios(session, user.id))
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.put(
    "/account", response_model=PortfolioSummary, summary="Say what kind of account a portfolio is"
)
async def write_account_settings(
    session: Session,
    user: CurrentUser,
    settings: Annotated[AccountSettings, Body()],
    portfolio: PortfolioQuery = 1,
) -> PortfolioSummary:
    """Save what kind of account ``portfolio`` is, such as a Roth IRA, and how much more
    may be put into it this tax year. Every review of it is told both. Returns 503 when
    the database is unavailable."""
    try:
        await save_account_settings(session, user.id, portfolio, settings)
        found = await list_portfolios(session, user.id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    return next(summary for summary in found if summary.portfolio == portfolio)


@router.get(
    "/contribution-limits",
    response_model=ContributionLimits,
    summary="The IRS's yearly contribution limits",
)
async def read_contribution_limits(user: CurrentUser) -> ContributionLimits:
    """Return this tax year's contribution limits for IRAs, employer plans, and HSAs, and
    next year's once the IRS has published them, from the IRS's notices. No provider
    publishes them as data, so ``outdated`` says when they are older than this year."""
    return contribution_limits(market_today())


@router.get("/holdings", response_model=HoldingsResponse, summary="One of your saved portfolios")
async def read_holdings(
    session: Session,
    user: CurrentUser,
    portfolio: PortfolioQuery = 1,
    priced: Annotated[
        bool,
        Query(
            description="Value the holdings at the latest prices, which asks your keys' "
            "providers; false for the saved symbols and shares alone, with no request."
        ),
    ] = True,
) -> HoldingsResponse:
    """Return a saved portfolio's holdings valued at the latest prices, with their weights.

    Holdings that cannot be priced are listed without a value or weight and named in
    ``notice``. With ``priced`` false, only the saved symbols and shares are returned, so a
    page can say what pricing them would cost first. Returns 503 when the database is
    unavailable.
    """
    try:
        holdings = await get_holdings(session, user.id, portfolio)
        name = await get_portfolio_name(session, user.id, portfolio)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if not priced:
        return HoldingsResponse(
            portfolio=portfolio,
            name=name or default_portfolio_name(portfolio),
            holdings=[HoldingValue(symbol=h.symbol, shares=h.shares) for h in holdings],
            total_value=0.0,
            priced_at=datetime.now(timezone.utc),
        )
    return await _value_holdings(holdings, portfolio, name)


@router.put("/holdings", response_model=HoldingsResponse, summary="Save one of your portfolios")
async def store_holdings(
    session: Session,
    user: CurrentUser,
    update: Annotated[HoldingsUpdate, Body()],
    portfolio: PortfolioQuery = 1,
) -> HoldingsResponse:
    """Replace a saved portfolio's holdings (up to 40 symbols), and its name when
    ``name`` is given, and return them valued. A portfolio that kept in step with a list
    of Claude's Picks stops, since its holdings are now the person's own.

    Simulate or fit a copula to them by sending their ``weight`` values to
    ``/portfolio/simulate`` or their symbols to ``/portfolio/copula``.
    """
    try:
        await stop_following(session, user.id, portfolios=[portfolio])
        await replace_holdings(session, user.id, update.holdings, portfolio, update.name)
        name = await get_portfolio_name(session, user.id, portfolio)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    return await _value_holdings(update.holdings, portfolio, name)


# Each holding's gain or loss over a window and its 52-week range, for the holdings table.

US_EASTERN = ZoneInfo("America/New_York")
"""The time zone of the US market day, which decides what "today" is."""

GAIN_WINDOW_OFFSETS: dict[GainWindow, pd.DateOffset] = {
    "1d": pd.DateOffset(days=1),
    "1w": pd.DateOffset(weeks=1),
    "1mo": pd.DateOffset(months=1),
    "3mo": pd.DateOffset(months=3),
    "6mo": pd.DateOffset(months=6),
    "1y": pd.DateOffset(years=1),
    "2y": pd.DateOffset(years=2),
    "3y": pd.DateOffset(years=3),
    "5y": pd.DateOffset(years=5),
    "10y": pd.DateOffset(years=10),
}
"""How far back each preset window reaches from a holding's latest close; ``ytd`` starts
at the last close of the year before."""

HISTORY_SPANS: tuple[tuple[str, int], ...] = (
    ("1mo", 28),
    ("3mo", 88),
    ("6mo", 180),
    ("2y", 725),
    ("5y", 1820),
    ("10y", 3645),
)
"""History periods to fetch, shortest first, with the calendar days each surely covers.
One year is skipped, so a one-year window and the 52-week range share the 2-year download."""

HISTORY_MARGIN_DAYS: int = 10
"""Days fetched before a window's start, so the close it starts from is in the history."""

RANGE_PERIOD: str = "2y"
"""History fetched for 52-week ranges: the same download a one-year window uses."""

SINCE_FLOOR: date = date(1970, 1, 1)
"""Earliest custom start accepted; daily prices before it are rare."""

CASH_NO_CHANGE: str = (
    "A money-market fund holds its price at $1 a share and pays its return as interest, "
    "so its price shows no gain or loss."
)

SymbolsQuery = Annotated[
    str,
    Query(
        min_length=1,
        description=f"Up to {MAX_SYMBOLS} ticker symbols, separated by commas.",
        examples=["AAPL,MSFT,SPAXX"],
    ),
]


def _symbol_list(symbols: str) -> list[str]:
    """The distinct symbols in a comma-separated list, upper-cased; 422 when any is not a
    ticker symbol or there are more than :data:`MAX_SYMBOLS`."""
    names = list(dict.fromkeys(s.strip().upper() for s in symbols.split(",") if s.strip()))
    invalid = [name for name in names if not re.fullmatch(SYMBOL_PATTERN, name)]
    if not names or invalid or len(names) > MAX_SYMBOLS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Not ticker symbols: {', '.join(invalid)}."
                if invalid
                else f"Give between 1 and {MAX_SYMBOLS} symbols, separated by commas."
            ),
        )
    return names


def _market_today() -> date:
    """Today's date in New York."""
    return datetime.now(US_EASTERN).date()


def _gain_window_start(latest: date, window: GainWindow) -> date:
    """The first day of ``window`` ending on ``latest``."""
    if window == "ytd":
        return date(latest.year - 1, 12, 31)
    return (pd.Timestamp(latest) - GAIN_WINDOW_OFFSETS[window]).date()


def _history_period(start: date, today: date) -> str:
    """The shortest history period that reaches back past ``start``."""
    days = (today - start).days + HISTORY_MARGIN_DAYS
    return next((period for period, span in HISTORY_SPANS if span >= days), "max")


def _long_date(day: date) -> str:
    """A date as people write it: Mar 4, 2025."""
    return f"{day.strftime('%b')} {day.day}, {day.year}"


async def _histories(symbols: list[str], period: str) -> dict[str, pd.DataFrame | DataFetchError]:
    """Each symbol's daily bars over ``period``, or why they could not be fetched.

    Raises:
        HTTPException: As :func:`upstream_error` says, when every symbol fails, which
            usually means no usable key rather than a problem with any one holding.
    """
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)

    async def fetch(symbol: str) -> pd.DataFrame:
        async with semaphore:
            return await fetch_price_history(symbol, period=period, interval="1d")

    results = await asyncio.gather(*(fetch(s) for s in symbols), return_exceptions=True)
    histories: dict[str, pd.DataFrame | DataFetchError] = {}
    for symbol, result in zip(symbols, results, strict=True):
        if isinstance(result, BaseException) and not isinstance(result, DataFetchError):
            raise result
        histories[symbol] = result
    failures = [result for result in histories.values() if isinstance(result, DataFetchError)]
    if failures and len(failures) == len(histories):
        raise upstream_error(failures[0])
    return histories


@router.get(
    "/changes",
    response_model=HoldingChangesResponse,
    summary="Each holding's gain or loss over a window",
)
async def read_changes(
    symbols: SymbolsQuery,
    window: Annotated[
        GainWindow, Query(description="How far back to measure, from each latest close.")
    ] = "1y",
    since: Annotated[
        date | None,
        Query(description="A custom first day, used instead of ``window``."),
    ] = None,
) -> HoldingChangesResponse:
    """Return each holding's total return over ``window`` (or since ``since``): from the
    last close on or before the window's first day to the latest close, with dividends
    reinvested, as the adjusted daily closes give it.

    A holding has no change, with ``unavailable`` saying why, when it is a money-market
    fund (``cash``), when it was listed after the window began (``too_new``), or when its
    prices could not be fetched (``no_data``). Returns 422 for a list that is not ticker
    symbols or a ``since`` in the future or before 1970, and the statuses of
    :func:`upstream_error` when no holding's prices can be fetched.
    """
    names = _symbol_list(symbols)
    today = _market_today()
    if since is not None and not SINCE_FLOOR <= since < today:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Choose a start between {_long_date(SINCE_FLOOR)} and yesterday.",
        )
    first_day = since or _gain_window_start(today, window)
    priced = [name for name in names if not is_money_market(name)]
    histories = await _histories(priced, _history_period(first_day, today)) if priced else {}
    changes: list[HoldingChange] = []
    latest_days: list[date] = []
    for name in names:
        history = histories.get(name)
        if history is None:
            changes.append(HoldingChange(symbol=name, unavailable="cash", detail=CASH_NO_CHANGE))
            continue
        if isinstance(history, DataFetchError):
            changes.append(HoldingChange(symbol=name, unavailable="no_data", detail=str(history)))
            continue
        closes = history["Close"].dropna()
        if closes.empty:
            changes.append(
                HoldingChange(symbol=name, unavailable="no_data", detail="No recent prices.")
            )
            continue
        latest = closes.index[-1].date()
        latest_days.append(latest)
        start = since or _gain_window_start(latest, window)
        found = change_since(closes, start)
        if found is not None:
            changes.append(HoldingChange(symbol=name, start=found.start, change=found.change))
        elif history.attrs.get(HISTORY_NOTICE):
            # The provider served only part of the window, so the listing may be older.
            changes.append(
                HoldingChange(
                    symbol=name, unavailable="no_data", detail=history.attrs[HISTORY_NOTICE]
                )
            )
        else:
            changes.append(
                HoldingChange(
                    symbol=name,
                    unavailable="too_new",
                    detail=f"Its prices begin {_long_date(closes.index[0].date())}, after "
                    f"the window starts on {_long_date(start)}.",
                )
            )
    if since is None and latest_days:
        first_day = _gain_window_start(max(latest_days), window)
    return HoldingChangesResponse(
        window=None if since is not None else window, start=first_day, changes=changes
    )


@router.get(
    "/ranges",
    response_model=HoldingRangesResponse,
    summary="Each holding's 52-week range",
)
async def read_ranges(symbols: SymbolsQuery) -> HoldingRangesResponse:
    """Return each holding's lowest and highest price over the last 52 weeks, from daily
    lows and highs adjusted for splits and dividends, with its latest close.

    A money-market fund has no range (``unavailable`` is ``cash``), nor does a holding
    whose prices could not be fetched (``no_data``). Returns 422 for a list that is not
    ticker symbols, and the statuses of :func:`upstream_error` when no holding's prices
    can be fetched.
    """
    names = _symbol_list(symbols)
    priced = [name for name in names if not is_money_market(name)]
    histories = await _histories(priced, RANGE_PERIOD) if priced else {}
    ranges: list[HoldingRange] = []
    for name in names:
        history = histories.get(name)
        if history is None:
            ranges.append(HoldingRange(symbol=name, unavailable="cash", detail=CASH_NO_CHANGE))
            continue
        if isinstance(history, DataFetchError):
            ranges.append(HoldingRange(symbol=name, unavailable="no_data", detail=str(history)))
            continue
        found = price_range(history)
        if found is None:
            ranges.append(
                HoldingRange(symbol=name, unavailable="no_data", detail="No recent prices.")
            )
            continue
        ranges.append(
            HoldingRange(symbol=name, low=found.low, high=found.high, latest=found.latest)
        )
    return HoldingRangesResponse(ranges=ranges)


# Claude's review of the saved portfolio.

MAX_PLANNED_POSITIONS: int = 50
"""Most target positions a plan covers."""

CORRELATED_PAIRS: int = 5
"""Most and least correlated pairs listed in a review's data."""


@dataclass(frozen=True)
class ReviewHoldings:
    """What a review covers: one saved portfolio, or several together."""

    holdings: list[HoldingShares]
    """The holdings reviewed; for several accounts, each symbol once with its shares summed."""
    accounts: list[tuple[str, list[HoldingShares]]]
    """Each account's name and holdings when several are reviewed together; else empty."""
    members: list[int]
    """Which saved portfolios are reviewed, in order: one, or each of ``accounts``."""
    names: dict[int, str]
    """Each reviewed portfolio's name."""
    settings: dict[int, AccountSettings]
    """What kind of account each reviewed portfolio is, where the person said."""


GROUP_PORTFOLIO: int = 0
"""The portfolio number a review of several portfolios together is stored under."""


def _stored_portfolio(request: PortfolioAnalysisRequest) -> int:
    """The portfolio number a review is stored and looked up under."""
    return GROUP_PORTFOLIO if request.group else request.portfolio


def _group(request: PortfolioAnalysisRequest) -> ReviewGroup | None:
    """Which portfolios a review of several covers, and how; ``None`` for one portfolio."""
    return ReviewGroup(request.group_mode, request.group) if request.group else None


async def _review_holdings(
    session: AsyncSession, user_id: str, request: PortfolioAnalysisRequest
) -> ReviewHoldings:
    """The saved holdings a review covers: ``request.portfolio``'s, or each of
    ``request.portfolios``' with holdings, a symbol held in several counted once with its
    shares summed."""
    settings = await account_settings(session, user_id)
    if not request.group:
        number = request.portfolio
        return ReviewHoldings(
            await get_holdings(session, user_id, number),
            [],
            [number],
            {number: await get_portfolio_name(session, user_id, number)},
            {number: settings[number]} if number in settings else {},
        )
    accounts: list[tuple[str, list[HoldingShares]]] = []
    members: list[int] = []
    names: dict[int, str] = {}
    for number in request.group:
        held = await get_holdings(session, user_id, number)
        if held:
            name = await get_portfolio_name(session, user_id, number)
            names[number] = name or default_portfolio_name(number)
            accounts.append((names[number], held))
            members.append(number)
    shares: dict[str, float] = {}
    for _, held in accounts:
        for holding in held:
            shares[holding.symbol] = shares.get(holding.symbol, 0.0) + holding.shares
    merged = [HoldingShares(symbol=symbol, shares=count) for symbol, count in shares.items()]
    kept = {number: settings[number] for number in members if number in settings}
    return ReviewHoldings(merged, accounts, members, names, kept)


def with_accounts(
    context: PortfolioContext, covered: ReviewHoldings, request: PortfolioAnalysisRequest
) -> PortfolioContext:
    """``context`` with what kind of account each reviewed portfolio is, how much more may
    go into it, and, in a ``separate`` review, each one's own goals and cash; with the
    IRS's contribution limits when any of them is an account they cap."""
    goals = {account.portfolio: account for account in request.accounts}
    values = {account.account: account for account in context.accounts}
    accounts: list[AccountValue] = []
    for number in covered.members:
        name = covered.names.get(number, default_portfolio_name(number))
        settings = covered.settings.get(number, AccountSettings())
        own = goals.get(number) if request.separate else None
        base = values.get(name)
        accounts.append(
            AccountValue(
                account=name,
                value=base.value if base is not None else context.total_value,
                holdings=base.holdings if base is not None else len(context.holdings),
                portfolio=number,
                account_type=settings.account_type,
                account_type_name=(
                    None
                    if settings.account_type is None
                    else ACCOUNT_TYPE_NAMES[settings.account_type]
                ),
                tax_treatment=tax_treatment(settings.account_type),
                contribution_room=settings.contribution_room,
                cash_available=own.cash_available if own is not None else 0.0,
                risk_tolerance=None if own is None else own.risk_tolerance,
                horizon_years=None if own is None else own.horizon_years,
                notes=None if own is None else own.notes,
            )
        )
    said = any(
        account.account_type is not None or account.contribution_room is not None
        for account in accounts
    )
    if not request.group and not said:
        accounts = []
    capped = any(account.account_type in CAPPED_ACCOUNT_TYPES for account in accounts)
    return context.model_copy(
        update={
            "accounts": accounts,
            "group_mode": request.group_mode if request.group else None,
            "contribution_limits": contribution_limits(market_today()) if capped else None,
        }
    )


FUNDS: frozenset[str] = frozenset({"ETF", "MUTUALFUND"})
"""Kinds of holding whose holdings a review looks through."""

REVIEW_FUNDS: int = 8
"""Most funds whose holdings a review is given, largest first."""

REVIEW_FUND_LOOKUPS: int = 10
"""Most of each fund's companies whose figures a review asks of Finnhub, so a portfolio of
several funds stays within Finnhub's free 60 requests a minute."""


async def _fund_profiles(symbols: list[str]) -> list[FundProfile]:
    """The holdings and costs of up to :data:`REVIEW_FUNDS` of ``symbols``, in order; those
    that cannot be found are left out."""

    async def one(symbol: str) -> FundProfile | None:
        try:
            profile = await fetch_fund_profile(symbol, lookups=REVIEW_FUND_LOOKUPS)
        except DataFetchError as exc:
            logger.info("No holdings for the fund %s: %s", symbol, exc)
            return None
        return profile.model_copy(update={"notes": []})

    found = await asyncio.gather(*(one(symbol) for symbol in symbols[:REVIEW_FUNDS]))
    return [profile for profile in found if profile is not None]


REVIEW_DEPENDENCE_HOLDINGS: int = MAX_SYMBOLS
"""Most holdings, largest first, in a review's Kendall's tau and tail dependence matrices."""

REVIEW_TAIL_PAIRS: int = 10
"""Pairs most likely to crash together that a review names."""

STORED_SIMULATION_DAYS: int = 7
"""How recent a stored simulation must be for a review to use it instead of running one."""

SIMULATION_WEIGHT_TOLERANCE: float = 0.02
"""How far each holding's weight in a stored simulation may be from today's for it to
count as a simulation of this portfolio."""

REVIEW_SIMULATION_PATHS: int = 10_000
"""Paths a review's own simulation runs, fewer for a large portfolio."""

FEWEST_REVIEW_PATHS: int = 1_000
"""Fewest paths worth running; a large portfolio's horizon is shortened to keep them."""

REVIEW_FAN_POINTS: int = 12
"""Days of the fan chart a review is given, evenly spaced."""


def _rounded(values: np.ndarray) -> Matrix:
    """A matrix to two decimals, which is all a review turns on."""
    return [[round(float(value), 2) for value in row] for row in values]


async def review_dependence(
    returns: pd.DataFrame, order: list[str], timezones: dict[str, str | None]
) -> ReviewDependence | None:
    """Kendall's tau and the t copula's tail dependence between the largest
    :data:`REVIEW_DEPENDENCE_HOLDINGS` of ``order`` that have returns, from the returns the
    review's statistics use; ``None`` with fewer than two or when the fit fails."""
    symbols = [symbol for symbol in order if symbol in returns.columns]
    symbols = symbols[:REVIEW_DEPENDENCE_HOLDINGS]
    if len(symbols) < 2:
        return None
    try:
        fit = await asyncio.to_thread(fit_copulas, returns[symbols])
    except (ValueError, ArithmeticError, np.linalg.LinAlgError) as exc:
        logger.info("No copula fit for a review: %s", exc)
        return None
    tail = fit.t_tail_dependence
    t_preferred = fit.t_aic < fit.gaussian_aic
    pairs = [
        TailPair(
            symbols=(fit.symbols[i], fit.symbols[j]),
            kendall_tau=round(float(fit.kendall_tau[i, j]), 3),
            tail_dependence=round(float(tail[i, j]), 3),
            observed_lower_tail=round(float(fit.empirical_lower_tail[i, j]), 3),
        )
        for i in range(fit.dimension)
        for j in range(i + 1, fit.dimension)
    ]
    pairs.sort(
        key=lambda pair: -(pair.tail_dependence if t_preferred else pair.observed_lower_tail)
    )
    return ReviewDependence(
        symbols=fit.symbols,
        start=returns.index[0].date(),
        end=returns.index[-1].date(),
        observations=fit.observations,
        kendall_tau=_rounded(fit.kendall_tau),
        tail_dependence=_rounded(tail),
        preferred_copula="student_t" if t_preferred else "gaussian",
        degrees_of_freedom=round(fit.degrees_of_freedom, 2),
        aic_difference=round(abs(fit.gaussian_aic - fit.t_aic), 1),
        strongest_tails=pairs[:REVIEW_TAIL_PAIRS],
        warnings=_warnings(fit, timezones),
    )


def matching_simulation(
    stored: Sequence[SimulationResponse], weights: dict[str, float]
) -> SimulationResponse | None:
    """The newest of ``stored`` that simulates the holdings in ``weights`` at about the
    same weights (each within :data:`SIMULATION_WEIGHT_TOLERANCE`), or ``None``."""
    for result in stored:
        theirs = {holding.symbol: holding.weight for holding in result.holdings}
        total = sum(theirs.values())
        if set(theirs) != set(weights) or total <= 0:
            continue
        if all(
            abs(theirs[symbol] / total - weight) <= SIMULATION_WEIGHT_TOLERANCE
            for symbol, weight in weights.items()
        ):
            return result
    return None


def _percentiles(percentiles: Sequence[Percentile]) -> dict[str, float]:
    return {f"p{int(p.percentile):02d}": round(p.value, 4) for p in percentiles}


def review_simulation(
    result: SimulationResponse, source: Literal["stored", "run"]
) -> ReviewSimulation:
    """``result`` in the compact form a review is given."""
    summary = result.simulation
    start_value = summary.initial_value
    fan = summary.fan_chart
    step = max(1, math.ceil((len(fan) - 1) / REVIEW_FAN_POINTS))
    days = sorted({*range(0, len(fan), step), len(fan) - 1})
    return ReviewSimulation(
        source=source,
        saved_at=result.saved_at if source == "stored" else None,
        start=result.start,
        end=result.end,
        horizon_days=summary.horizon,
        paths=summary.paths,
        dependence=summary.dependence,
        marginals=summary.marginals,
        rebalancing=summary.rebalancing,
        expected_return=round(summary.expected_return, 4),
        median_return=round(summary.median_return, 4),
        probability_of_loss=round(summary.probability_of_loss, 3),
        return_percentiles=_percentiles(summary.terminal_return.percentiles),
        value_at_risk={
            f"{measure.confidence * 100:.0f}": round(measure.value_at_risk, 4)
            for measure in summary.risk
        },
        conditional_value_at_risk={
            f"{measure.confidence * 100:.0f}": round(measure.conditional_value_at_risk, 4)
            for measure in summary.risk
        },
        max_drawdown_percentiles=_percentiles(summary.max_drawdown.percentiles),
        fan_chart=[
            {
                "day": fan[day].day,
                **{
                    name: round(getattr(fan[day], name) / start_value, 4)
                    for name in ("p05", "p25", "p50", "p75", "p95")
                },
            }
            for day in days
        ],
        understated_tails=[check.symbols for check in summary.tail_checks if check.understated],
        weights={holding.symbol: round(holding.weight, 4) for holding in result.simulated},
        warnings=summary.warnings,
    )


def review_horizon_days(horizon_years: float | None, assets: int) -> tuple[int, int]:
    """The trading days a review's simulation looks ahead and its paths: the person's
    horizon (a year without one, five at most), shortened for a large portfolio so it
    keeps :data:`FEWEST_REVIEW_PATHS` within the server's limits."""
    years = 1.0 if horizon_years is None else min(max(horizon_years, 1 / 12), 5.0)
    horizon = max(1, min(round(years * 252), MAX_HORIZON_DAYS))
    most = MAX_DRAWS // max(1, assets)
    horizon = max(1, min(horizon, most // FEWEST_REVIEW_PATHS))
    paths = min(REVIEW_SIMULATION_PATHS, MAX_PATH_DAYS // horizon, most // horizon)
    return horizon, paths


async def run_review_simulation(
    usable: UsableReturns,
    weights: dict[str, float],
    horizon_years: float | None,
    total_value: float,
    period: PortfolioPeriod,
) -> tuple[ReviewSimulation | None, str | None]:
    """Simulate the portfolio as the Portfolio page would, with its default models, on the
    returns the review already fetched, so no provider is asked again. Holdings without
    enough history are left out and the rest scaled up, as there. Returns the simulation, or
    ``None`` with why."""
    kept = [str(symbol) for symbol in usable.panel.returns.columns]
    included = sum(weights.get(symbol, 0.0) for symbol in [*kept, *usable.cash])
    if not kept or included <= 0:
        return None, None
    scaled = {
        symbol: weights[symbol] / included
        for symbol in [*kept, *usable.cash]
        if weights.get(symbol, 0.0) > 0
    }
    horizon, paths = review_horizon_days(horizon_years, len(kept))
    # The same holdings on the same prices draw the same paths, so the prompt copied for
    # use outside the app holds exactly the figures the app's own review is given.
    fingerprint = ",".join(f"{symbol}={weight:.6f}" for symbol, weight in sorted(scaled.items()))
    last = usable.panel.returns.index[-1].date()
    seed = int(hashlib.sha256(f"{fingerprint}|{last}|{horizon}".encode()).hexdigest()[:8], 16)
    try:
        await asyncio.wait_for(_simulation_slots.acquire(), SIMULATION_QUEUE_SECONDS)
    except TimeoutError:
        return None, "The Monte Carlo simulation was left out: the server was busy."
    try:
        summary = await asyncio.to_thread(
            simulate_portfolio,
            usable.panel.returns,
            {symbol: scaled.get(symbol, 0.0) for symbol in kept},
            horizon=horizon,
            paths=paths,
            dependence="student_t",
            marginals="empirical",
            initial_value=total_value,
            rebalancing="daily",
            seed=seed,
            cash={symbol: scaled[symbol] for symbol in usable.cash if symbol in scaled},
        )
    except SimulationError as exc:
        return None, f"The Monte Carlo simulation was left out: {exc}"
    finally:
        _simulation_slots.release()
    if asynchronous := asynchronous_trading_warning(usable.timezones):
        summary.warnings.append(asynchronous)
    result = SimulationResponse(
        holdings=[Holding(symbol=s, weight=w) for s, w in scaled.items()],
        period=period,
        start=usable.panel.returns.index[0].date(),
        end=usable.panel.returns.index[-1].date(),
        observations=usable.panel.observations,
        excluded_dates=usable.panel.excluded_dates,
        simulation=summary,
        simulated=[Holding(symbol=s, weight=w) for s, w in scaled.items()],
        cash=list(usable.cash),
        left_out=usable.left_out,
    )
    return review_simulation(result, "run"), None


async def _stored_simulations(session: AsyncSession, user_id: str) -> list[SimulationResponse]:
    """``user_id``'s simulations of the last :data:`STORED_SIMULATION_DAYS` days, which a
    review uses when one matches its holdings."""
    since = datetime.now(timezone.utc) - timedelta(days=STORED_SIMULATION_DAYS)
    return await recent_simulations(session, user_id, since)


async def _portfolio_context(
    holdings: list[HoldingShares],
    period: PortfolioPeriod,
    profile: InvestorProfile,
    months: int | None = None,
    accounts: list[tuple[str, list[HoldingShares]]] | None = None,
    stored: Sequence[SimulationResponse] = (),
) -> PortfolioContext:
    """Value the holdings and compute the statistics a review is written from, with how
    the holdings move together (Kendall's tau and tail dependence) and a Monte Carlo
    simulation: the newest of ``stored`` that matches the holdings, else one run on the
    same prices.

    With ``accounts``, the holdings are those accounts' combined, and each holding and
    the context say which account holds what and what each is worth.

    Raises:
        HTTPException: 422 when no holding can be priced or the window is too short, and
            the statuses of :func:`upstream_error` when prices cannot be fetched.
    """
    valued = await _value_holdings(holdings)
    priced = [h for h in valued.holdings if h.value is not None and h.value > 0]
    if not priced:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"None of your holdings could be priced. {valued.notice or ''}".strip(),
        )
    usable = await _load_usable_returns([h.symbol for h in priced], period, months=months)
    panel = usable.panel
    # Cash earns nothing in these statistics: a column of zero returns.
    returns = panel.returns.assign(**{symbol: 0.0 for symbol in usable.cash})
    # The statistics cover the holdings with enough prices; the review covers every one.
    measured = [h for h in priced if h.symbol in returns.columns]
    left_out = [h.symbol for h in valued.holdings if h not in measured]
    total = sum(h.value for h in priced if h.value is not None)
    measured_total = sum(h.value for h in measured if h.value is not None)
    weights = pd.Series({h.symbol: (h.value or 0.0) / total for h in priced})
    stats = portfolio_stats(
        returns[[h.symbol for h in measured]],
        pd.Series({h.symbol: (h.value or 0.0) / measured_total for h in measured}),
    )
    most, least = ranked_pairs(stats.correlations, CORRELATED_PAIRS)
    largest_first = [h.symbol for h in sorted(measured, key=lambda h: -(h.value or 0.0))]
    dependence = await review_dependence(usable.panel.returns, largest_first, usable.timezones)
    weight_map = {str(symbol): float(weight) for symbol, weight in weights.items()}
    stored_match = matching_simulation(stored, weight_map)
    simulation_notice: str | None = None
    if stored_match is not None:
        simulation: ReviewSimulation | None = review_simulation(stored_match, "stored")
    else:
        simulation, simulation_notice = await run_review_simulation(
            usable, weight_map, profile.horizon_years, total, period
        )
    funds = await _fund_profiles(
        [h.symbol for h in sorted(priced, key=lambda h: -(h.value or 0.0)) if h.kind in FUNDS]
    )
    looked_through = {fund.symbol: fund for fund in funds if fund.sectors or fund.asset_mix}
    sectors: dict[str, float] = {}

    def add(sector: str, share: float) -> None:
        if share > 1e-9:
            sectors[sector] = sectors.get(sector, 0.0) + share

    for h in priced:
        weight = float(weights[h.symbol])
        fund = looked_through.get(h.symbol)
        if fund is not None and h.symbol not in usable.cash:
            # A fund counts under what it holds: its stocks' sectors, its bonds, and cash.
            for name, share in look_through(weight, fund).items():
                add(name, share)
            continue
        add("Cash" if h.symbol in usable.cash else h.sector or "Unclassified", weight)
    short = {holding.symbol: holding.detail for holding in usable.left_out}
    data_notes = {
        h.symbol: (
            f"Too little price history for the statistics ({short[h.symbol]})."
            if h.symbol in short
            else "Could not be priced, so it has no value or weight here."
        )
        for h in valued.holdings
        if h.symbol in left_out
    }
    notices = [
        notice
        for notice in (
            _window_notice(panel, usable.closes, period, months),
            (
                f"Could not be priced, so left out of the values and statistics but still "
                f"reviewed: {valued.notice}"
                if valued.notice
                else None
            ),
            (
                f"Left out of the statistics for too little price history, but still "
                f"reviewed: {_left_out_text(usable.left_out)}. The statistics cover "
                f"{measured_total / total:.0%} of the portfolio's value."
                if usable.left_out
                else None
            ),
            (
                f"Counted as cash: {listed(list(usable.cash))}, money-market "
                f"{'fund' if len(usable.cash) == 1 else 'funds'} earning nothing in these "
                "statistics."
                if usable.cash
                else None
            ),
            simulation_notice,
        )
        if notice
    ]
    prices = {h.symbol: h.price for h in valued.holdings if h.price is not None}
    recent = recent_volatilities(usable.closes, list(usable.panel.returns.columns))
    held_by = {
        h.symbol: [
            AccountShares(account=name, shares=held_holding.shares)
            for name, held in accounts or []
            for held_holding in held
            if held_holding.symbol == h.symbol
        ]
        for h in valued.holdings
    }
    return PortfolioContext(
        profile=profile,
        period=period,
        history_months=months,
        total_value=total,
        accounts=[
            AccountValue(
                account=name,
                value=sum(h.shares * prices.get(h.symbol, 0.0) for h in held),
                holdings=len(held),
            )
            for name, held in accounts or []
        ],
        holdings=[
            AssetRisk(
                symbol=h.symbol,
                name=h.name,
                sector=h.sector,
                industry=h.industry,
                shares=h.shares,
                price=h.price or None,
                value=h.value or None,
                weight=float(weights[h.symbol]) if h.symbol in weights.index else None,
                cash=h.symbol in usable.cash or h.cash,
                accounts=held_by.get(h.symbol, []),
                data_note=data_notes.get(h.symbol),
                recent_volatility=recent.get(h.symbol),
                **(vars(stats.assets[h.symbol]) if h.symbol in stats.assets else {}),
            )
            for h in valued.holdings
        ],
        sectors=dict(sorted(sectors.items(), key=lambda item: -item[1])),
        funds=funds,
        portfolio=PortfolioRiskStats(
            start=stats.start.to_pydatetime(),
            end=stats.end.to_pydatetime(),
            observations=stats.observations,
            annualized_return=stats.annualized_return,
            volatility=stats.volatility,
            max_drawdown=stats.max_drawdown,
            current_drawdown=stats.current_drawdown,
            return_to_volatility=(
                stats.annualized_return / stats.volatility if stats.volatility > 0 else None
            ),
            diversification_ratio=stats.diversification_ratio,
            effective_holdings=stats.effective_holdings,
            largest_weight=float(weights.max()),
            covered_weight=min(1.0, measured_total / total),
            average_correlation=stats.average_correlation,
        ),
        most_correlated=[PairCorrelation(first=a, second=b, correlation=c) for a, b, c in most],
        least_correlated=[PairCorrelation(first=a, second=b, correlation=c) for a, b, c in least],
        dependence=dependence,
        simulation=simulation,
        left_out=left_out,
        notice=" ".join(notices) or None,
    )


async def with_holding_facts(
    user_id: str,
    context: PortfolioContext,
    wait_seconds: float = 0,
    candidates: ReviewCandidates | None = None,
    brief_articles: bool = False,
) -> PortfolioContext:
    """``context`` with what Claude's Picks are given of each holding: the screener's
    figures and sector ranks, the next earnings date, news, SEC filings, and the market
    backdrop (:func:`app.api.v1.endpoints.picks.holding_facts`), and, when ``candidates``
    are asked for, the screener's securities to weigh buying, with the same facts as the
    wait allows after the holdings'. A database failure leaves the context as it was.

    The stored screener is read in short sessions, each closed before any provider is
    asked, so no connection sits idle while the data is gathered."""
    held = sorted(
        (holding for holding in context.holdings if not holding.cash),
        key=lambda holding: -(holding.weight or 0.0),
    )
    symbols = list(dict.fromkeys(holding.symbol for holding in held))
    if any(holding.accounts for holding in held):
        # Several accounts: each one's largest holdings take turns, so news reaches all.
        by_account: dict[str, list[tuple[float, str]]] = {}
        for holding in held:
            for share in holding.accounts:
                value = share.shares * (holding.price or 0.0)
                by_account.setdefault(share.account, []).append((value, holding.symbol))
        ranked = [
            [symbol for _, symbol in sorted(rows, reverse=True)] for rows in by_account.values()
        ]
        symbols = list(dict.fromkeys([*taking_turns(ranked), *symbols]))
    funds = {fund.symbol for fund in context.funds}
    whole = candidates is not None and candidates.whole_screener
    horizon = context.profile.horizon_years
    review_days = DEFAULT_REVIEW_HORIZON_DAYS if horizon is None else horizon * 365.25
    try:
        async with get_sessionmaker()() as session:
            offered = await _offered(session, user_id, candidates, {h.symbol for h in held})
            old_prices = (
                await screener_prices_notice(session, user_id, review_days / 7) if offered else None
            )
        facts = await holding_facts(
            user_id,
            symbols,
            funds,
            review_days,
            wait_seconds,
            picked_stocks(context.claude_picks, symbols),
            offered,
            WHOLE_SCREENER_EVENTS if whole else MAX_CANDIDATE_EVENTS,
            every_competitor=whole,
            article_chars=candidate_article_chars(brief_articles),
        )
    except SQLAlchemyError as exc:
        logger.error("Could not read the holdings' screener figures: %s", exc)
        return context
    notice = " ".join(part for part in (context.notice, *facts.notices, old_prices) if part) or None
    return context.model_copy(
        update={
            "holding_figures": facts.figures,
            "sector_medians": facts.sectors,
            "holding_events": facts.events,
            "news_focus": focus_note(news_focus(review_days)),
            "market": None if facts.backdrop is None else facts.backdrop.market,
            "deal_headlines": [] if facts.backdrop is None else facts.backdrop.deals,
            "forex_headlines": [] if facts.backdrop is None else facts.backdrop.forex,
            "crypto_headlines": [] if facts.backdrop is None else facts.backdrop.crypto,
            "screener_candidates": facts.candidates,
            "competitor_figures": facts.competitors,
            "screener_first_pass": candidates.first_pass if candidates and whole else None,
            "notice": notice,
        }
    )


async def _offered(
    session: AsyncSession, user_id: str, candidates: ReviewCandidates | None, held: set[str]
) -> list[PickCandidate]:
    """The screener candidates a review was asked to weigh, none of them held."""
    if candidates is None:
        return []
    return await screener_candidates(
        session,
        user_id,
        candidates.asset_types,
        set(candidates.sectors),
        set(candidates.sizes),
        candidates.count,
        candidates.added_symbols,
        held,
        candidates.first_pass if candidates.whole_screener else None,
    )


async def fit_review(
    context: PortfolioContext,
    request: PortfolioAnalysisRequest,
    api_key: SecretStr | None,
    outside: bool = False,
) -> Fitted[PortfolioContext]:
    """``context`` trimmed, if it must be, so the review's prompt fits what Claude reads at
    once: the candidates' and holdings' news from the last one up, then competitors' and
    candidates' rows, counted on ``api_key`` when there is one, else estimated
    (:func:`fit_to_window`). With ``outside``, room is kept for claude.ai's own
    instructions too."""
    return await fit_to_window(
        context,
        review_prompt,
        events="holding_events",
        tables=("competitor_figures", "screener_candidates"),
        web_search=request.web_search,
        outside=outside,
        api_key=api_key,
        kind="holdings or candidates",
    )


def review_prompt(context: PortfolioContext) -> str:
    """The whole prompt a review is written from, as it is pasted outside the app."""
    return render_prompt(PORTFOLIO_SYSTEM_PROMPT, review_messages(context), PortfolioReview, True)


def _whole(request: PortfolioAnalysisRequest) -> bool:
    """Whether ``request`` weighs the whole screener's shortlist."""
    return request.candidates is not None and request.candidates.whole_screener


async def _with_first_pass(
    user_id: str,
    request: PortfolioAnalysisRequest,
    api_key: SecretStr | None,
) -> PortfolioAnalysisRequest:
    """``request`` with its candidates' first pass over the whole screener made on
    ``api_key`` when it asks for one and none was pasted, and as it was otherwise.

    The earnings calendar is fetched, and Claude asked, with no database session open; the
    stored screener is read in a short session of its own between the two.

    Raises:
        HTTPException: 409 when a first pass is needed and there is no ``api_key`` (a
            prompt for outside the app), or as :func:`ai_error` when it fails.
        sqlalchemy.exc.SQLAlchemyError: When the database cannot be read.
    """
    candidates = request.candidates
    if candidates is None or not candidates.whole_screener or candidates.first_pass is not None:
        return request
    # Without a key only whether a first pass is needed matters, not its tables.
    earnings = await first_pass_earnings(True) if api_key is not None else None
    async with get_sessionmaker()() as session:
        plan = await review_first_pass_plan(
            session, user_id, request, tables=api_key is not None, earnings=earnings
        )
    if plan is None or not plan.needed:
        return request
    if api_key is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NO_FIRST_PASS)
    try:
        first = await read_first_pass(plan, api_key)
    except AnalysisError as exc:
        raise ai_error(exc) from exc
    return request.model_copy(
        update={"candidates": candidates.model_copy(update={"first_pass": first})}
    )


def recent_volatilities(closes: pd.DataFrame, symbols: Sequence[str]) -> dict[str, float]:
    """Each of ``symbols``' EWMA volatility at its latest close, from ``closes``, the prices
    the review already has; a symbol too short for an estimate is left out."""
    found: dict[str, float] = {}
    for symbol in symbols:
        if symbol not in closes.columns:
            continue
        try:
            fit = fit_ewma(closes[symbol].dropna(), PERIODS_PER_YEAR["1d"])
        except InsufficientDataError:
            continue
        found[symbol] = fit.forecast[0].volatility
    return found


def picked_stocks(picks: PicksForReview | None, held: Collection[str]) -> list[str]:
    """The stocks among a review's latest Claude's Picks that it does not hold, whose news
    is fetched after the holdings', since the review weighs adding them."""
    if picks is None:
        return []
    return [p.symbol for p in picks.picks if p.kind == "stock" and p.symbol not in held]


def picks_for_review(picks: PicksResponse | None) -> PicksForReview | None:
    """The account's latest Claude's Picks as a review is given them: each pick with the
    screener's figures for it when it was picked."""
    if picks is None:
        return None
    figures = {stock.symbol: stock for stock in picks.securities}
    return PicksForReview(
        generated_at=picks.generated_at,
        profile=picks.context.profile,
        horizon=picks.context.horizon,
        prices_as_of=picks.context.universe.prices_as_of,
        headline=picks.report.headline,
        market_view=picks.report.market_view,
        approach=picks.report.approach,
        picks=[
            ReviewedPick(**pick.model_dump(), metrics=figures.get(pick.symbol))
            for pick in picks.report.picks
        ],
    )


def _review_key(
    covered: ReviewHoldings, request: PortfolioAnalysisRequest, picks: PicksResponse | None = None
) -> str:
    """Fingerprint the holdings, which account holds what, what the review was asked to
    tailor to and cover, and the Claude's Picks it is given."""
    months = "" if request.history_months is None else f"|{request.history_months}mo"
    split = "".join(f"|{name}=" + holdings_key(held) for name, held in covered.accounts)
    if covered.settings:
        split += "|types=" + ";".join(
            f"{number}:{settings.model_dump_json()}"
            for number, settings in sorted(covered.settings.items())
        )
    if request.group:
        split += f"|{request.group_mode}=" + ",".join(map(str, request.group))
    if request.accounts:
        split += "|goals=" + ";".join(
            goals.model_dump_json() for goals in sorted(request.accounts, key=lambda g: g.portfolio)
        )
    # Added only when present, so reviews stored before either existed are still reused.
    web = "|web" if request.web_search else ""
    if request.brief_articles:
        web += "|brief"
    if request.extra_context:
        web += "|context=" + hashlib.sha256(request.extra_context.encode()).hexdigest()
    picked = (
        ""
        if picks is None or not request.include_picks
        else f"|picks={picks.id or picks.generated_at.isoformat()}"
    )
    if request.candidates is not None:
        picked += "|candidates=" + request.candidates.model_dump_json()
    return holdings_key(
        covered.holdings, request.profile.model_dump_json() + months + split + web + picked
    )


def _window_label(request: PortfolioAnalysisRequest) -> str:
    """The review's window as a file name part: 1y, or 18mo for a custom one."""
    return request.period if request.history_months is None else f"{request.history_months}mo"


@dataclass(frozen=True)
class PreparedReview:
    """What a portfolio review needs before Claude is asked: or a recent one to reuse."""

    user_id: str
    request: PortfolioAnalysisRequest
    key: str
    context: PortfolioContext | None = None
    api_key: SecretStr | None = None
    cached: PortfolioAnalysisResponse | None = None

    def response(
        self,
        context: PortfolioContext,
        report: PortfolioReview,
        model: str,
        plan: RebalancePlan | None,
        orders: list[AccountOrders],
    ) -> PortfolioAnalysisResponse:
        """Wrap a finished review with ``context``, the data it was written from, which
        holds the web findings when the web was searched."""
        return PortfolioAnalysisResponse(
            period=self.request.window,
            history_months=self.request.history_months,
            report=report,
            plan=plan,
            account_orders=orders,
            portfolios=self.request.group,
            group_mode=self.request.group_mode if self.request.group else None,
            context=context,
            model=model,
            generated_at=datetime.now(timezone.utc),
        )


async def prepare_portfolio_review(
    user: CurrentUser,
    request: Annotated[PortfolioAnalysisRequest, Body()] = PortfolioAnalysisRequest(),
) -> PreparedReview:
    """Load the saved holdings, then reuse a recent review of them or gather the data for
    a new one. Runs as a dependency, so a streamed review fails with an HTTP status before
    its stream opens."""
    started = time.monotonic()
    settings = get_settings()
    try:
        async with get_sessionmaker()() as session:
            covered = await _review_holdings(session, user.id, request)
            holdings = covered.holdings
            picks = await latest_picks(session, user.id)
            stored = await _stored_simulations(session, user.id)
            key = _review_key(covered, request, picks)
            cached = None
            if holdings and not request.refresh and settings.analysis_cache_ttl_seconds > 0:
                cached = await find_recent_portfolio_analysis(
                    session,
                    user.id,
                    request.window,
                    key,
                    settings.anthropic_model,
                    settings.anthropic_effort,
                    datetime.now(timezone.utc)
                    - timedelta(seconds=settings.analysis_cache_ttl_seconds),
                    _stored_portfolio(request),
                )
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if not holdings:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Save your holdings first; the review is of your saved portfolio.",
        )
    if cached is not None:
        return PreparedReview(
            user_id=user.id,
            request=request,
            key=key,
            cached=cached.model_copy(update={"cached": True}),
        )
    api_key = anthropic_key()
    await check_ai_limits(user)
    context = await _portfolio_context(
        holdings,
        request.window,
        request.profile,
        request.history_months,
        covered.accounts,
        stored,
    )
    context = with_accounts(context, covered, request)
    context = context.model_copy(
        update={
            "claude_picks": picks_for_review(picks) if request.include_picks else None,
            "additional_context": (request.extra_context or "").strip() or None,
        }
    )
    # No session is held open from here on: the first pass and the data are gathered with
    # each read of the stored screener in a short session of its own.
    try:
        asked = await _with_first_pass(user.id, request, api_key)
    except SQLAlchemyError as exc:
        logger.error("Could not read the screener for the first pass: %s", exc)
        asked = request
    # The first pass and Claude's writing share the request's hour with the wait.
    wait = await fitting_wait(
        request.wait_seconds,
        started,
        "review",
        asked.candidates is not None and asked.candidates.whole_screener,
        request.web_search,
        writes=True,
    )
    context = await with_holding_facts(
        user.id, context, wait, asked.candidates, request.brief_articles
    )
    context = (await fit_review(context, request, api_key)).context
    return PreparedReview(
        user_id=user.id, request=request, key=key, context=context, api_key=api_key
    )


PreparedPortfolioReview = Annotated[PreparedReview, Depends(prepare_portfolio_review)]


async def _recent_review(prepared: PreparedReview) -> PortfolioAnalysisResponse | None:
    """A review just stored for the same request, as by one that held the slot before, or
    ``None``; a database failure counts as none."""
    settings = get_settings()
    if prepared.request.refresh or settings.analysis_cache_ttl_seconds <= 0:
        return None
    try:
        async with get_sessionmaker()() as session:
            found = await find_recent_portfolio_analysis(
                session,
                prepared.user_id,
                prepared.request.window,
                prepared.key,
                settings.anthropic_model,
                settings.anthropic_effort,
                datetime.now(timezone.utc) - timedelta(seconds=settings.analysis_cache_ttl_seconds),
                _stored_portfolio(prepared.request),
            )
    except SQLAlchemyError:
        return None
    return None if found is None else found.model_copy(update={"cached": True})


@dataclass(frozen=True)
class Holdings:
    """What one plan's orders start from: the whole review's holdings, or one account's."""

    shares: dict[str, float]
    """Shares of each holding."""
    extra_cash: float
    """Cash to put to work besides the money-market funds held: new cash, and cash in
    the account."""
    note: str | None = None
    """What the plan's notes should say about where the orders go."""


def _account_shares(context: PortfolioContext, account: str) -> dict[str, float]:
    """Shares of each holding ``account`` holds, from the review's data."""
    return {
        h.symbol: held.shares
        for h in context.holdings
        for held in h.accounts
        if held.account == account
    }


def _cash_fund(context: PortfolioContext, shares: dict[str, float]) -> str | None:
    """The money-market fund the cash among ``shares`` sits in: the largest, or ``None``."""
    funds = [h for h in context.holdings if h.cash and shares.get(h.symbol)]
    return max(funds, key=lambda h: shares[h.symbol] * (h.price or 0.0)).symbol if funds else None


def _cash_symbol(context: PortfolioContext) -> str | None:
    """The money-market fund the portfolio's cash sits in: its largest, or ``None``."""
    return _cash_fund(context, {h.symbol: h.shares for h in context.holdings})


def _weights(context: PortfolioContext, shares: dict[str, float]) -> dict[str, float]:
    """Each holding's share of the value of ``shares``, at the latest prices."""
    values = {
        h.symbol: shares[h.symbol] * h.price
        for h in context.holdings
        if h.symbol in shares and h.price is not None
    }
    total = sum(values.values())
    return {symbol: value / total for symbol, value in values.items()} if total > 0 else {}


def _settle_positions(
    context: PortfolioContext, positions: list[TargetPosition], shares: dict[str, float]
) -> list[TargetPosition]:
    """``positions`` as the orders will carry them out, for the holdings ``shares``."""
    holdings = {h.symbol: h for h in context.holdings}
    weights = _weights(context, shares)
    legacy = not any(position.cash for position in positions) and "CASH" not in holdings
    settled: list[TargetPosition] = []
    cash: list[TargetPosition] = []
    cash_at: int | None = None
    for position in positions:
        symbol = position.symbol.strip().upper()
        held = holdings.get(symbol)
        if position.cash or (held is not None and held.cash) or (legacy and symbol == "CASH"):
            cash_at = len(settled) if cash_at is None else cash_at
            cash.append(position)
            continue
        update: dict[str, object] = {"symbol": symbol}
        if position.keep and symbol in weights:
            update["target_weight"] = weights[symbol]
        settled.append(position.model_copy(update=update))
    if cash:
        fund = _cash_fund(context, shares)
        kept = fund is not None and all(position.keep for position in cash)
        weight = weights.get(fund) if kept and fund else None
        settled.insert(
            cash_at or 0,
            TargetPosition(
                symbol=fund or CASH,
                cash=True,
                keep=kept,
                target_weight=min(
                    1.0, weight if weight is not None else sum(p.target_weight for p in cash)
                ),
                order_type="market",
                rationale=" ".join(position.rationale for position in cash),
            ),
        )
    return settled


def _account_plans(context: PortfolioContext, plans: list[AccountPlan]) -> list[AccountPlan]:
    """``plans`` for the snapshot's accounts alone, each once and in its order, with the
    new cash each takes held to its contribution room and, together, to the new cash
    there is."""
    by_name = {plan.account.strip().casefold(): plan for plan in plans}
    kept: list[AccountPlan] = []
    for account in context.accounts:
        plan = by_name.get(account.account.casefold())
        if plan is None:
            continue
        cash = plan.new_cash
        if account.contribution_room is not None:
            cash = min(cash, account.contribution_room)
        kept.append(
            plan.model_copy(
                update={
                    "account": account.account,
                    "new_cash": cash,
                    "target_allocation": _settle_positions(
                        context, plan.target_allocation, _account_shares(context, account.account)
                    ),
                }
            )
        )
    total = sum(plan.new_cash for plan in kept)
    available = context.profile.cash_to_invest
    if total > available:
        scale = available / total if total > 0 else 0.0
        kept = [plan.model_copy(update={"new_cash": plan.new_cash * scale}) for plan in kept]
    return kept


def settle_review(context: PortfolioContext, report: PortfolioReview) -> PortfolioReview:
    """Make the targets say exactly what the orders will do.

    A holding Claude keeps is held at its current weight, so a rounded target never turns
    into a small order. Cash is one target, under the money-market fund the portfolio
    holds it in (e.g. SPAXX), or under Cash when it holds none, whichever names Claude gave
    it: the fund's ticker, or CASH in answers written before cash was marked, unless the
    portfolio holds the stock CASH. In a review giving each account its own plan, each
    plan is settled against its account's holdings, and the new cash given to the
    accounts is held to what there is and to each one's contribution room.
    """
    if context.group_mode == "separate":
        return report.model_copy(
            update={
                "target_allocation": [],
                "account_plans": _account_plans(context, report.account_plans),
            }
        )
    shares = {h.symbol: h.shares for h in context.holdings}
    return report.model_copy(
        update={
            "target_allocation": _settle_positions(context, report.target_allocation, shares),
            "account_plans": [],
        }
    )


async def _orders(
    context: PortfolioContext, positions: list[TargetPosition], start: Holdings
) -> RebalancePlan | None:
    """The orders that carry out the settled ``positions`` (see :func:`settle_review`)
    from the holdings ``start``, sized at latest prices.

    Cash, and the money-market fund it sits in, is never ordered: it is what the orders
    leave over. New symbols are priced here; one that cannot be is planned by value alone,
    and a holding that could not be priced gets no order. Returns ``None`` when there are
    no targets.
    """
    # Targets come from Claude, or from an answer pasted from outside the app: only real
    # ticker symbols are planned, and few enough to price, since each new one is looked up.
    targets: dict[str, Target] = {}
    for position in positions[:MAX_PLANNED_POSITIONS]:
        symbol = CASH if position.cash else position.symbol.strip().upper()
        if symbol != CASH and not re.fullmatch(SYMBOL_PATTERN, symbol):
            continue
        targets[symbol] = Target(
            position.target_weight,
            position.order_type,
            position.limit_offset_percent,
            position.rationale,
            position.keep,
        )
    if not targets:
        return None
    funds = {h.symbol for h in context.holdings if h.cash}
    held = {
        h.symbol: (start.shares[h.symbol], h.price)
        for h in context.holdings
        if h.price is not None and h.symbol not in funds and start.shares.get(h.symbol)
    }
    unpriced = [
        h.symbol
        for h in context.holdings
        if h.price is None and h.symbol in targets and start.shares.get(h.symbol)
    ]
    for symbol in unpriced:
        del targets[symbol]
    cash_held = sum(
        start.shares.get(h.symbol, 0.0) * (h.price or 0.0)
        for h in context.holdings
        if h.symbol in funds
    )
    held_symbols = {h.symbol for h in context.holdings}
    new = [s for s in targets if s not in held and s != CASH]
    known = {h.symbol: h.price for h in context.holdings if h.price is not None}
    lookups = [s for s in new if s not in held_symbols or s not in known]
    found = await asyncio.gather(*(fetch_ticker_info(s) for s in lookups), return_exceptions=True)
    rates = await asyncio.gather(
        *(
            dollars_per_unit(None if isinstance(info, BaseException) else info.currency)
            for info in found
        )
    )
    prices: dict[str, float | None] = {
        symbol: (
            None
            if isinstance(info, BaseException) or info.price is None or rate is None
            else info.price * rate
        )
        for symbol, info, rate in zip(lookups, found, rates, strict=True)
    }
    # A holding of another account, bought into this one, is priced as it is held.
    prices.update({s: known[s] for s in new if s in known})
    plan = plan_trades(
        held,
        targets,
        prices,
        start.extra_cash + cash_held,
        fractional=context.profile.fractional_shares,
        tidy=context.profile.round_shares,
    )
    notes = list(plan.notes)
    if unpriced:
        notes.append(
            f"No order for {listed(unpriced)}: "
            f"{'it' if len(unpriced) == 1 else 'they'} could not be priced."
        )
    if start.note:
        notes.append(start.note)
    return RebalancePlan(
        total_value=plan.total_value,
        trades=[PlannedTrade(**vars(trade)) for trade in plan.trades],
        cash_after=plan.cash_after,
        cash_symbol=_cash_fund(context, start.shares),
        notes=notes,
    )


async def _plan(context: PortfolioContext, report: PortfolioReview) -> RebalancePlan | None:
    """The orders that carry out a review's whole-portfolio plan; ``None`` when it gives
    each account its own."""
    if context.group_mode == "separate":
        return None
    several = len([a for a in context.accounts if a.portfolio is not None]) > 1
    start = Holdings(
        {h.symbol: h.shares for h in context.holdings},
        context.profile.cash_to_invest,
        (
            "These orders are for your accounts combined: each position's reason says "
            "which account to place it in."
            if several
            else None
        ),
    )
    return await _orders(context, report.target_allocation, start)


async def _account_orders(
    context: PortfolioContext, report: PortfolioReview
) -> list[AccountOrders]:
    """The orders for each account's own plan, in a review that gives them, each from its
    account's holdings, the cash in it, and the new cash the plan puts into it."""
    accounts = {account.account: account for account in context.accounts}
    orders: list[AccountOrders] = []
    for plan in report.account_plans:
        account = accounts.get(plan.account)
        if account is None:
            continue
        start = Holdings(
            _account_shares(context, plan.account),
            account.cash_available + plan.new_cash,
            f"Place these orders in {plan.account}."
            + (
                f" They use ${plan.new_cash:,.0f} of the new cash, deposited there first."
                if plan.new_cash
                else ""
            ),
        )
        orders.append(
            AccountOrders(
                account=plan.account,
                portfolio=account.portfolio,
                plan=await _orders(context, plan.target_allocation, start),
            )
        )
    return orders


async def _remember(
    prepared: PreparedReview, response: PortfolioAnalysisResponse
) -> PortfolioAnalysisResponse:
    """Store a new review; if the database fails, return it unsaved rather than lose it."""
    settings = get_settings()
    try:
        async with get_sessionmaker()() as session:
            return await save_portfolio_analysis(
                session,
                prepared.user_id,
                prepared.key,
                response,
                settings.anthropic_model,
                settings.anthropic_effort,
                _stored_portfolio(prepared.request),
                _group(prepared.request),
            )
    except SQLAlchemyError as exc:
        logger.error("Could not store a portfolio review: %s", exc)
        return response


@router.post(
    "/analysis",
    response_model=PortfolioAnalysisResponse,
    summary="AI-written review of your saved portfolio",
)
async def create_portfolio_review(prepared: PreparedPortfolioReview) -> PortfolioAnalysisResponse:
    """Have Claude review your saved portfolio's construction and risk.

    The review is grounded in your holdings valued at the latest prices, their sectors,
    and statistics of today's weights over ``period`` of daily returns: each holding's
    return, volatility, drawdown, and share of the portfolio's risk, the portfolio's
    volatility, drawdowns and diversification, and the most and least correlated pairs.
    Your latest Claude's Picks, when you have any, are given to it as candidates for new
    investments, with the screener's figures for each (``context.claude_picks``). With
    ``web_search``, Claude searches the web first, and every fact it brings back is in
    ``context.web_research`` with its sources. All of it is in ``context``.

    It is written with, and billed to, your own Anthropic key (the ``X-Anthropic-Key``
    header), within your AI limits, and stored under your account. A review of the same
    holdings and period within ``ANALYSIS_CACHE_TTL_SECONDS`` is returned again with
    ``cached`` set and no charge, unless ``refresh`` is true.

    Returns 403 without a valid Anthropic key, 422 with no saved holdings, a window too
    short, or when the model declines, 429 beyond your AI limits, 502 when a provider
    fails, and 503 when Anthropic rate limits your account.
    """
    if prepared.cached is not None:
        return prepared.cached
    async with request_slot(("review", prepared.user_id, prepared.key)):
        again = await _recent_review(prepared)
        if again is not None:
            return again
        assert prepared.api_key is not None and prepared.context is not None
        context = prepared.context
        try:
            async with anthropic_client(prepared.api_key) as client:
                if prepared.request.web_search:
                    async with search_timer():
                        context = await add_web_research(
                            context, review_research_task(context), client=client
                        )
                async with writing_timer("review", _whole(prepared.request)):
                    report, model = await write_portfolio_review(context, client=client)
        except AnalysisError as exc:
            raise ai_error(exc) from exc
        report = settle_review(context, report)
        plan, orders = await _plan(context, report), await _account_orders(context, report)
        return await _remember(prepared, prepared.response(context, report, model, plan, orders))


@router.post(
    "/analysis/stream",
    response_class=EventSourceResponse,
    dependencies=[Depends(one_stream)],
    summary="Stream an AI-written review of your saved portfolio as Server-Sent Events",
)
async def stream_portfolio_review_events(
    prepared: PreparedPortfolioReview,
) -> AsyncIterator[ServerSentEvent]:
    """Stream the review of ``create_portfolio_review`` as Claude writes it.

    The same failures return the same statuses before the stream opens. Then it sends
    ``context`` (the :class:`PortfolioContext`), ``thinking``, and ``report`` fragments,
    ``search`` (a :class:`WebSearchQuery`) for each web search when ``web_search`` is on,
    ``fallback`` when a model declines part-way and another continues, and ``result``
    (the :class:`PortfolioAnalysisResponse`) or ``error``, as the stock analysis stream
    does. A reused review is sent as ``context`` then ``result`` alone.
    """
    if prepared.cached is not None:
        yield ServerSentEvent(event="context", data=prepared.cached.context)
        yield ServerSentEvent(event="result", data=prepared.cached)
        return
    async with request_slot(("review", prepared.user_id, prepared.key)):
        again = await _recent_review(prepared)
        if again is not None:
            yield ServerSentEvent(event="context", data=again.context)
            yield ServerSentEvent(event="result", data=again)
            return
        assert prepared.api_key is not None and prepared.context is not None
        context = prepared.context
        yield ServerSentEvent(event="context", data=context)
        try:
            async with anthropic_client(prepared.api_key) as client:
                if prepared.request.web_search:
                    async with search_timer():
                        async for found in with_web_research(
                            context, review_research_task(context), client=client
                        ):
                            if isinstance(found, AnalysisDelta):
                                yield ServerSentEvent(event=found.channel, data=found)
                            elif isinstance(found, WebSearchQuery):
                                yield ServerSentEvent(event="search", data=found)
                            else:
                                context = found
                async for item in timed_writing(
                    stream_portfolio_review(context, client=client),
                    "review",
                    _whole(prepared.request),
                    lambda item: isinstance(item, Written),
                ):
                    if isinstance(item, Written):
                        report = settle_review(context, item.output)
                        plan = await _plan(context, report)
                        orders = await _account_orders(context, report)
                        response = await _remember(
                            prepared, prepared.response(context, report, item.model, plan, orders)
                        )
                        yield ServerSentEvent(event="result", data=response)
                    elif isinstance(item, AnalysisDelta):
                        yield ServerSentEvent(event=item.channel, data=item)
                    else:
                        yield ServerSentEvent(event="fallback", data=item)
        except AnalysisError as exc:
            error = ai_error(exc)
            yield ServerSentEvent(
                event="error",
                data=AnalysisStreamError(
                    status=error.status_code,
                    detail=str(error.detail),
                    retry_after=exc.retry_after if isinstance(exc, AIRateLimitError) else None,
                ),
            )


@router.get(
    "/analysis",
    response_model=PortfolioAnalysisResponse,
    summary="Your latest portfolio review",
)
async def read_portfolio_review(
    session: Session,
    user: CurrentUser,
    portfolio: PortfolioQuery = 1,
    portfolios: Annotated[
        list[PortfolioNumber],
        Query(description="The review of these portfolios together, not ``portfolio``."),
    ] = [],  # noqa: B006 (FastAPI copies a query's default)
    mode: Annotated[
        GroupMode, Query(description="How ``portfolios`` were reviewed together.")
    ] = "combined",
) -> PortfolioAnalysisResponse:
    """Return your newest stored review of ``portfolio``, or of ``portfolios`` together as
    ``mode`` says, whatever it was written for, so it can be shown again without a charge.
    A portfolio's newest review may be one of several portfolios each given its own plan
    (``separate``), which it was one of. Returns 404 when you have none."""
    group = sorted(set(portfolios))
    try:
        review = (
            await latest_portfolio_analysis(
                session, user.id, GROUP_PORTFOLIO, ReviewGroup(mode, group)
            )
            if len(group) > 1
            else await latest_portfolio_analysis(session, user.id, portfolio)
        )
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if review is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No portfolio review yet."
        )
    return review.model_copy(update={"cached": True})


async def _saved_holdings(
    session: AsyncSession, user_id: str, request: PortfolioAnalysisRequest
) -> ReviewHoldings:
    """The saved holdings a review covers; 422 when there are none, 503 when unreadable."""
    try:
        covered = await _review_holdings(session, user_id, request)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if not covered.holdings:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Save your holdings first; the review is of your saved portfolio.",
        )
    return covered


@router.post(
    "/analysis/wait-plans",
    response_model=WaitPlans,
    summary="What each wait would gather for a portfolio review",
)
async def read_review_wait_plans(
    session: Session,
    user: CurrentUser,
    request: Annotated[PortfolioAnalysisRequest, Body()] = PortfolioAnalysisRequest(),
) -> WaitPlans:
    """For each wait on offer, how many of the reviewed holdings, then of your latest
    Claude's Picks not held (when the review may see them), then of the screener
    candidates asked for, would get their own news,
    full articles, headlines, and analysts' ratings, earnings, and insiders, and how much
    calendar. The holdings come first, the largest first. Nothing is fetched and no
    request is spent. Returns 503 when the database is unavailable."""
    try:
        covered = await _review_holdings(session, user.id, request)
        picks = picks_for_review(await latest_picks(session, user.id))
        universe = await user_universe(session, user.id) or await shared_universe(session)
        found = (
            {}
            if universe is None
            else await universe_stocks(session, universe, [h.symbol for h in covered.holdings])
        )
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    held = [
        h.symbol
        for h in covered.holdings
        if not is_money_market(h.symbol)
        and not (h.symbol in found and found[h.symbol].asset_type == "etf")
    ]
    picked = picked_stocks(picks if request.include_picks else None, held)
    try:
        offered = await _offered(session, user.id, request.candidates, set(held))
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    stocks = [c.symbol for c in offered if c.asset_type != "etf" and c.symbol not in picked]
    candidates = request.candidates
    whole = candidates is not None and candidates.whole_screener
    shortlist = 0
    if candidates is not None and whole and candidates.first_pass is None:
        # Before the first pass, its shortlist is counted at the size asked for.
        shortlist = candidates.shortlist_size
    horizon = request.profile.horizon_years
    groups = [
        ("Your holdings", len(held)),
        ("Claude's Picks not held", len(picked)),
        ("Screener candidates", len(stocks)),
        ("First pass's shortlist", shortlist),
    ]
    # Finnhub's lists of competitors: every held stock's, then the candidates'.
    offered_stocks = len([c for c in offered if c.asset_type == "stock"])
    peers_wanted = (
        len(held)
        + (offered_stocks if whole else min(offered_stocks, COMPETITOR_STOCKS))
        + shortlist
    )
    return await wait_plans(
        [(name, count) for name, count in groups if count],
        DEFAULT_REVIEW_HORIZON_DAYS if horizon is None else horizon * 365.25,
        most=WHOLE_SCREENER_EVENTS if whole else MAX_CANDIDATE_EVENTS,
        peers_wanted=peers_wanted,
        kind="review",
        whole_screener=whole,
        priority_groups=REVIEW_PRIORITY_GROUPS,
    )


async def _review_plan(
    session: AsyncSession, user_id: str, request: PortfolioAnalysisRequest
) -> FirstPassPlan:
    """The first pass ``request``'s candidates would take; 422 without candidates, 503
    without a screener or a database."""
    if request.candidates is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Ask for screener candidates first: the first pass chooses among them.",
        )
    try:
        plan = await review_first_pass_plan(session, user_id, request)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Your account has no screener yet to choose candidates from.",
        )
    return plan


@router.post(
    "/analysis/first-pass/estimate",
    response_model=FirstPassEstimate,
    summary="What weighing the whole screener for a review's candidates would read and cost",
)
async def estimate_review_first_pass(
    session: Session,
    user: CurrentUser,
    request: Annotated[PortfolioAnalysisRequest, Body()] = PortfolioAnalysisRequest(),
) -> FirstPassEstimate:
    """Say what ``candidates.whole_screener`` would do for this review before it is
    started: the screener's securities that fit the candidates' filters and are not held,
    the parts the first pass reads them in, about how many tokens it reads and what that
    costs on your Anthropic key, about how long it takes, and what its shortlist adds to
    the review. Built from the stored screener, so it costs nothing.

    Returns 422 without ``candidates``, and 503 when you have no screener yet or the
    database is unavailable.
    """
    plan = await _review_plan(session, user.id, request)
    return await first_pass_estimate(plan, review_picks_request(request))


@router.post(
    "/analysis/first-pass/prompt",
    response_model=FirstPassPromptExport,
    summary="A review's first-pass prompts over the whole screener, for Claude outside the app",
)
async def export_review_first_pass_prompts(
    session: Session,
    user: CurrentUser,
    request: Annotated[PortfolioAnalysisRequest, Body()] = PortfolioAnalysisRequest(),
) -> FirstPassPromptExport:
    """Return the first pass over the whole screener for this review's candidates as one
    prompt per part, each to paste into its own chat with Claude, and the answers to send,
    in order, to ``/analysis/first-pass/import``. When the candidates asked for already
    cover every security that fits, ``needed`` is false and there is nothing to paste.

    Returns 422 without ``candidates``, and 503 when you have no screener yet or the
    database is unavailable.
    """
    plan = await _review_plan(session, user.id, request)
    return first_pass_prompts(plan, "review-first-pass")


@router.post(
    "/analysis/first-pass/import",
    response_model=FirstPassResult,
    summary="Bring back a review's first pass Claude made outside the app",
)
async def import_review_first_pass(
    session: Session, user: CurrentUser, body: Annotated[ReviewFirstPassImport, Body()]
) -> FirstPassResult:
    """Check Claude's answers to a review's first-pass prompts, one per part in order, and
    return the shortlist they make. Send it as ``candidates.first_pass`` to
    ``/analysis/prompt`` for the review's prompt. Nothing is stored.

    Returns 422 without ``candidates``, when an answer does not match the format, or when
    the count of answers is not the count of parts; 503 when you have no screener yet or
    the database is unavailable.
    """
    plan = await _review_plan(session, user.id, body.request)
    return pasted_first_pass(plan, body.responses, body.effort_used)


@router.post(
    "/analysis/prompt",
    response_model=PortfolioPromptExport,
    summary="The portfolio review prompt, to paste into Claude outside the app",
)
async def export_portfolio_prompt(
    user: CurrentUser,
    request: Annotated[PortfolioAnalysisRequest, Body()] = PortfolioAnalysisRequest(),
) -> PortfolioPromptExport:
    """Return exactly what a review of your saved portfolio would send Claude.

    No Anthropic key is needed and nothing counts against your AI limits. With
    ``web_search``, the prompt tells Claude to search the web itself and name its sources;
    without it, to keep to the data given. Paste ``prompt`` into Claude, then send its
    answer to ``/analysis/import`` with the ``context`` returned here. A prompt longer than
    Claude reads at once is trimmed to fit, least likely first, and says what it left out;
    ``prompt_tokens`` gives its size, counted free with Anthropic's token counting when the
    request carries an Anthropic key, else estimated.

    With ``outside_articles``, no news article is read on the Anthropic key: the export
    carries their prompts, one per batch, for Claude outside the app (``outside_articles``),
    and its prompt holds headlines and summaries until ``/analysis/articles/import``
    completes it.

    Returns 409 when the candidates are to weigh the whole screener and its first pass
    is needed but not given: make it with ``/analysis/first-pass/prompt`` and
    ``/analysis/first-pass/import``, and send it as ``candidates.first_pass``.
    """
    started = time.monotonic()
    # The saved holdings are read in a short session, closed before any provider is asked.
    async with get_sessionmaker()() as session:
        covered = await _saved_holdings(session, user.id, request)
        try:
            picks = await latest_picks(session, user.id)
            stored = await _stored_simulations(session, user.id)
        except SQLAlchemyError as exc:
            raise _database_error(exc) from exc
    context = await _portfolio_context(
        covered.holdings,
        request.window,
        request.profile,
        request.history_months,
        covered.accounts,
        stored,
    )
    context = with_accounts(context, covered, request)
    context = context.model_copy(
        update={
            "claude_picks": picks_for_review(picks) if request.include_picks else None,
            "additional_context": (request.extra_context or "").strip() or None,
        }
    )
    try:
        asked = await _with_first_pass(user.id, request, None)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    wait = await fitting_wait(request.wait_seconds, started, "review", False, False, writes=False)
    outside = request.outside_articles
    unattended = UNATTENDED.get()
    with articles_left_unread(outside, unattended) as wanted:
        context = await with_holding_facts(
            user.id, context, wait, asked.candidates, request.brief_articles
        )
    articles = await outside_articles(wanted, unattended) if outside else None
    return await _review_export(context, request, articles)


async def _review_export(
    context: PortfolioContext,
    request: PortfolioAnalysisRequest,
    articles: OutsideArticles | None = None,
) -> PortfolioPromptExport:
    """``context`` fitted to what Claude outside the app reads at once, as the prompt to
    paste, with the data it holds."""
    fitted = await fit_review(context, request, current_provider_keys().anthropic, outside=True)
    context = fitted.context
    return PortfolioPromptExport(
        prompt=render_prompt(
            PORTFOLIO_SYSTEM_PROMPT,
            review_messages(context),
            PortfolioReview,
            request.web_search,
        ),
        prompt_tokens=fitted.tokens,
        tokens_counted=fitted.counted,
        filename=f"pyqxel-portfolio-review-{_window_label(request)}-prompt.md",
        context=context,
        outside_articles=articles,
    )


@router.post(
    "/analysis/articles/import",
    response_model=PortfolioPromptExport,
    summary="Complete a review prompt with the articles Claude wrote up outside the app",
)
async def import_review_article_write_ups(
    user: CurrentUser, body: Annotated[ReviewArticlesImport, Body()]
) -> PortfolioPromptExport:
    """Fill a prompt exported with ``outside_articles`` with the write-ups Claude made
    outside the app, and return it ready to paste, as ``/analysis/prompt`` returns one.

    Send the answers, one per batch in any order, with the export's ``context`` and
    ``outside_articles.jobs``; count one answer first with ``/picks/articles/check``. Only
    links a batch listed are kept, each write-up is cut to the length the app keeps and
    made unable to close its tag, and an article with none keeps its headline and
    summary: a batch left out keeps its stocks' headlines only. Nothing is fetched, and
    nothing of yours is stored: only how many articles each publisher's site gave and
    refused, with no account, so sites that nearly always refuse are left out of later
    batches. Returns 422 when the jobs are missing.
    """
    plan = articles_from_jobs(body.jobs)
    # Choosing among hundreds of write-ups is pure computation, kept off the event loop.
    completed, articles = await asyncio.to_thread(
        with_write_ups,
        body.context,
        plan,
        body.answers,
        body.effort_used,
    )
    await record_outcomes(await new_outcomes(plan, body.answers))
    return await _review_export(completed, body.request, articles)


@router.post(
    "/analysis/import",
    dependencies=[Depends(one_import)],
    response_model=PortfolioAnalysisResponse,
    summary="Save a portfolio review Claude wrote outside the app",
)
async def import_portfolio_review(
    session: Session, user: CurrentUser, body: Annotated[PortfolioReviewImport, Body()]
) -> PortfolioAnalysisResponse:
    """Check Claude's answer to an exported prompt and store it as your latest review.

    Its target allocation is turned into orders at the latest prices, as for reviews the
    app writes. It is marked as pasted and never reused in place of a new review.
    Returns 422 when the answer does not match the review's format.
    """
    try:
        report = parse_response(body.response, PortfolioReview)
    except ExternalResponseError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    covered = await _saved_holdings(session, user.id, body.request)
    report = settle_review(body.context, report)
    plan = await _plan(body.context, report)
    response = PortfolioAnalysisResponse(
        period=body.context.period,
        history_months=body.context.history_months,
        report=report,
        plan=plan,
        account_orders=await _account_orders(body.context, report),
        portfolios=body.request.group,
        group_mode=body.request.group_mode if body.request.group else None,
        context=body.context,
        model=pasted_model(report.written_by),
        generated_at=datetime.now(timezone.utc),
    )
    try:
        return await save_portfolio_analysis(
            session,
            user.id,
            _review_key(covered, body.request, await latest_picks(session, user.id)),
            response,
            PASTED_MODEL,
            outside_effort(body.effort_used, body.response) or PASTED_MODEL,
            _stored_portfolio(body.request),
            _group(body.request),
        )
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.get(
    "/analyses", response_model=PortfolioReviewList, summary="Your stored portfolio reviews"
)
async def read_portfolio_reviews(
    session: Session, user: CurrentUser, limit: Annotated[int, Query(ge=1, le=100)] = 30
) -> PortfolioReviewList:
    """Return your stored portfolio reviews, newest first, each with the portfolios it
    reviewed, the model that wrote it, and what it was tailored to, but not its plan.
    Reading them costs nothing. Returns 503 when the database is unavailable."""
    try:
        return await list_portfolio_analyses(session, user.id, limit)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.get(
    "/analyses/{analysis_id}",
    response_model=PortfolioAnalysisResponse,
    summary="A stored portfolio review in full",
)
async def read_stored_portfolio_review(
    analysis_id: UUID, session: Session, user: CurrentUser
) -> PortfolioAnalysisResponse:
    """Return one of your stored reviews with the data it was written from.

    Returns 404 for unknown IDs and other accounts' reviews, and 503 when the database is
    unavailable.
    """
    try:
        review = await get_portfolio_analysis(session, user.id, analysis_id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if review is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"No review with ID {analysis_id}."
        )
    return review.model_copy(update={"cached": True})


@router.delete(
    "/analyses/{analysis_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a stored portfolio review",
)
async def remove_portfolio_review(
    analysis_id: UUID, session: Session, user: CurrentUser
) -> Response:
    """Delete one of your stored reviews.

    Returns 404 for unknown IDs and other accounts' reviews, and 503 when the database is
    unavailable.
    """
    try:
        deleted = await delete_portfolio_analysis(session, user.id, analysis_id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"No review with ID {analysis_id}."
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
