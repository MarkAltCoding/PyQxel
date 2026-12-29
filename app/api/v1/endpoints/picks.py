"""Claude's Picks: the securities Claude would buy now and hold for a period you choose.

The picks come from the screener: its leaders on value, growth, quality, momentum, and
steadiness are the candidates, Claude picks among them for the holding period and profile
given, and each pick is stored with the screener's figures for it. The screener's own
table can then show the picks alone (``symbols`` of a screen), and a portfolio review is
given the latest picks as candidates for new investments.
"""

import asyncio
from contextvars import ContextVar
import hashlib
import logging
import math
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Any, Literal

import pandas as pd
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from httpx2 import AsyncClient
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import market_day, market_today
from app.ai.cache import request_slot
from app.ai.claude import AIRateLimitError, AnalysisError, Written, anthropic_client
from app.ai.external import (
    OUTSIDE_SUFFIX,
    PASTED_MODEL,
    ExternalResponseError,
    parse_response,
    outside_effort,
    pasted_model,
    render_prompt,
)
from app.ai.first_pass import first_pass_messages, read_parts, tokens_of
from app.ai.metering import UsageMeter, metered
from app.ai.outside_articles import (
    articles_from_jobs,
    batch_count,
    new_outcomes,
    outside_articles,
    with_write_ups,
)
from app.ai.pricing import dollars
from app.ai.picks import (
    COLUMNS,
    candidates_table,
    picks_messages,
    picks_research_task,
    stream_picks,
    write_picks,
)
from app.ai.prompts import FIRST_PASS_SYSTEM_PROMPT, PICKS_SYSTEM_PROMPT
from app.ai.prompt_budget import Fitted, fit_to_window
from app.ai.web import add_web_research, with_web_research
from app.api.auth import CurrentUser
from app.api.limits import one_import, one_stream
from app.api.v1.endpoints.markets import (
    DEFAULT_REVIEW_HORIZON_DAYS,
    DEAL_ARTICLES_READ,
    MARKET_ARTICLES_READ,
    PICKS_CRYPTO_HEADLINES,
    PICKS_DEAL_HEADLINES,
    PICKS_EARNINGS_DAYS,
    PICKS_FOREX_HEADLINES,
    PICKS_HEADLINES,
    PicksBackdrop,
    backdrop_days,
    backdrop_finnhub_requests,
    fetch_picks_backdrop,
)
from app.api.v1.endpoints.research import ai_error, anthropic_key, check_ai_limits
from app.api.v1.endpoints.stocks import upstream_error
from app.core.config import get_settings
from app.core.credentials import current_provider_keys
from app.core.cloud_run import JobStartError, run_job
from app.core.security import CredentialsUnavailableError, encryption_available
from app.data.alternative import fetch_company_filings
from app.data.articles import articles_left_unread, with_article_texts
from app.core.text import listed
from app.data.cash import MONEY_MARKET_PRICE, is_money_market
from app.data.exchange_rates import dollars_per_unit
from app.data.treasury import fetch_bill_returns
from app.data.fetcher import (
    DataFetchError,
    fetch_quote,
    finnhub_key,
    finnhub_patience,
    finnhub_requests_per_minute,
    recall_finnhub_limit,
    finnhub_sent_this_minute,
    split_adjusted,
)
from app.data.finnhub import (
    fetch_earnings_surprises,
    fetch_finnhub_peers,
    fetch_insider_trades,
    fetch_recommendations,
)
from app.data.markets import fetch_earnings_calendar, uncached_earnings_weeks
from app.data.news import NEWS_DAYS, NewsFetchError, fetch_company_news
from app.data.panel import daily_bars, fetch_close_panel
from app.data.sec_edgar import FilingFetchError, edgar_client
from app.db.background_picks import (
    BackgroundRunGoingError,
    background_export,
    background_prompt,
    background_request,
    background_status,
    cancel_background,
    keep_background_prompt,
    start_background,
)
from app.db.billing import PICKS_RUN_SECONDS, refresh_paid_for, run_cost_micros
from app.db.checks import checks_of, claude_checks_of, start_for_new_list
from app.db.publisher_outcomes import record_outcomes
from app.db.follow import start_following, stop_following
from app.db.scheduled_picks import MissingAnthropicKeyError
from app.db.picks import (
    delete_picks,
    list_costs,
    made_at,
    previous_twin,
    recent_horizons,
    recent_picks,
    record_lists,
    find_recent_picks,
    get_picks,
    latest_picks,
    list_picks,
    save_outcome,
    save_picks,
    saved_summaries,
    stored_outcomes,
)
from app.db.holdings import account_settings, get_holdings, get_portfolio_name
from app.db.holdings import held_symbols as stored_held_symbols
from app.db.screener import (
    clear_securities_memory,
    company_classes,
    index_classes,
    Universe,
    index_symbols,
    remember_universe,
    remembered_universe,
    screen_leaders,
    shared_universe,
    shows_universe,
    universe_companies,
    universe_counts,
    universe_securities,
    universe_stocks,
    user_universe,
)
from app.db.session import get_session, get_sessionmaker
from app.db.timings import (
    FIRST_PASS_STAGE,
    claude_seconds,
    corrected_seconds,
    first_pass_variant,
    gather_stage,
    search_timer,
    timed,
    timed_writing,
    timing_factor,
    writing_timer,
)
from app.models.checks import PicksCheck
from app.models.external import (
    FirstPassImport,
    PicksArticlesImport,
    PicksImport,
    PicksPromptExport,
)
from app.models.outside_articles import (
    ArticleBatchCheck,
    ArticleBatchCount,
    OutsideArticles,
    OutsideEffort,
)
from app.models.first_pass import (
    FirstPassAnswer,
    FirstPassEstimate,
    FirstPassPart,
    FirstPassPromptExport,
    FirstPassResult,
)
from app.models.accounts import account_sales_taxed, any_sales_taxed
from app.models.alternative import SecFiling
from app.models.markets import EarningsEvent
from app.models.news import CompanyNews
from app.models.security_facts import MAX_COMPETITOR_FIGURES
from app.models.picks import (
    BackgroundPicksRequest,
    BackgroundPicksStatus,
    MarketRegime,
    PlanRisk,
    MissingData,
    MAX_HORIZON_YEARS,
    WEEKS_PER_YEAR,
    Horizon,
    PicksProfile,
    BENCHMARK_NAMES,
    MAX_CANDIDATE_EVENTS,
    MAX_PICKS,
    WHOLE_SCREENER_EVENTS,
    MAX_REBUILD_PICKS,
    MIN_PICKS,
    CandidateEvents,
    CandidateFiling,
    FirstPassContext,
    Pick,
    PickAllocation,
    PickOrder,
    PickCandidate,
    PickSell,
    PicksCandidateList,
    PicksCandidateRow,
    PicksAccount,
    PicksAccountHolding,
    PicksContext,
    PicksHolding,
    PicksList,
    PicksRecord,
    PicksRecordRequest,
    PicksAnswer,
    PicksReport,
    PicksRequest,
    PicksResponse,
    PicksTwin,
    PicksScorecard,
    PicksTwinPerformance,
    PicksUsage,
    PicksBenchmark,
    PicksScope,
    PicksPerformance,
    PicksUniverse,
    SavedPicks,
    SavedPicksList,
    ScoredFacts,
    ScreenerFacts,
    SectorSnapshot,
    WAIT_CHOICES,
    WaitGroupPlan,
    WaitPlan,
    WaitPlans,
)
from app.models.research import (
    MAX_EXTRA_CONTEXT,
    MAX_PICKS_WAIT_SECONDS,
    AnalysisDelta,
    AnalysisStreamError,
)
from app.models.screener import ScreenedStock
from app.models.portfolio_analysis import PortfolioAnalysisRequest, ReviewCandidates
from app.models.stock import SYMBOL_PATTERN
from app.models.web import WebSearchQuery
from app.stats.timing import ReportKind
from app.stats.evidence import (
    CANDIDATE_ARTICLE_CHARS,
    PICKS_ARTICLE_CHARS,
    with_article_openings,
    article_budget,
    article_shares,
    articles_read,
    focus_note,
    news_focus,
    reading_seconds,
)
from app.stats.first_pass import Part, eligible, merge_answers, quotas, split_parts
from app.stats.picks_orders import settle_orders, settle_sell
from app.stats.share_classes import main_classes, other_classes
from app.stats.schedule import holding_window, sessions_since
from app.stats.picks_performance import (
    MARKET_TIME,
    REBUILD_TOLERANCE,
    ends_on,
    history_period,
    measure,
    period_over,
    record,
    record_returns,
    start_day,
    track,
    twin_record,
)
from app.stats.picks_stats import ALPHA_FACTORS, FACTOR_DAYS, ListCost, ai_cost, factor_alpha
from app.data.factors import fetch_factors
from app.data.etf_factors import factor_notice
from app.stats.check_state import with_checks
from app.stats.picks_outcome import (
    ABSENT,
    Outcome,
    frozen,
    is_absent,
    ready_to_freeze,
    thawed,
    variant_key,
)
from app.stats.picks_taxes import ListTrades, estimated_taxes, list_trades, tax_notice
from app.stats.picks_twin import (
    chained_twins,
    twin_list,
    twin_of,
    twin_spread_cost,
    twin_turnover,
)
from app.stats.follow import final_on, followable
from app.stats.plan_risk import market_regime, plan_risk
from app.stats.screening import month_figures
from app.stats.competitors import with_competitors
from app.stats.handoff import (
    gap_note,
    checks_text,
    handoff_block,
    handoff_with_orders,
    scorecard_text,
    with_handoff,
)
from app.stats.scorecard import SCORECARD_LISTS, follow_symbols, scorecard
from app.stats.picks_limits import (
    CLEAN_STEP,
    clean_weights,
    OVERPLANNED,
    account_shares,
    account_splits,
    fitted_to_accounts,
    idle_notice,
    limited_report,
    sized_report,
    sizes_by_risk,
)
from app.stats.picks import (
    signal_facts,
    with_signal_facts,
    candidate_events,
    headlines_each,
    EVENTS_SHORTLIST,
    events_shortlist,
    likeliest_stocks,
    SCORE_LEADERS,
    Lens,
    lenses_for,
    merge_candidates,
    screener_facts,
    sector_snapshots,
    with_listing_facts,
    with_months,
    score_leaders,
    wants_stocks,
    with_composite_ranks,
    with_composite_scores,
    with_held_ranks,
    with_sector_percentiles,
)

logger = logging.getLogger(__name__)

router = APIRouter()

Session = Annotated[AsyncSession, Depends(get_session)]

NO_SCREENER: str = (
    "Claude's Picks are chosen from the screener, which has no securities for your account "
    "yet. Turn on the nightly screener refresh in Settings to build your own; the picks are "
    "available once it has run."
)


def _database_error(exc: SQLAlchemyError) -> HTTPException:
    """Log a database failure and translate it into a 503."""
    logger.error("Picks database request failed: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="The picks database is unavailable.",
    )


async def _universe(session: AsyncSession, user_id: str) -> Universe | None:
    """The screener ``user_id`` may pick from: their own, else the shared one when it may
    be shown to them, else ``None``. Worked out once per request (until the session
    commits), so its rows are read from the database once however many steps use them."""
    known, universe = remembered_universe(session, user_id)
    if known:
        return universe
    universe = await user_universe(session, user_id)
    if universe is None and await shows_universe(session):
        universe = await shared_universe(session)
    remember_universe(session, user_id, universe)
    return universe


async def _market(
    horizon_days: float | None, calendar_days: int | None = None
) -> tuple[PicksBackdrop | None, str | None]:
    """The market backdrop for a holding period of ``horizon_days``, with a calendar of
    ``calendar_days``, or a notice saying it is missing."""
    try:
        return await fetch_picks_backdrop(market_today(), horizon_days, calendar_days), None
    except DataFetchError as exc:
        logger.info("No market backdrop for Claude's Picks: %s", exc)
        return None, "The market calendar and headlines could not be fetched."


NEWS_MARGIN: int = 2
"""Finnhub requests a minute kept free besides the backdrop's and the news', for the pages
the person has open."""


SIGNAL_REQUESTS: int = 3
"""Finnhub requests one stock's signals take: its analysts' ratings, its earnings
surprises, and its insiders' trades."""


@dataclass(frozen=True)
class FetchPlan:
    """What a report gathers from Finnhub within the time the person will wait."""

    news: int
    """Stocks that get their own news."""
    calendar_days: int
    """Days the backdrop's calendar covers."""
    signals: int
    """Stocks, of those with news, that get their analysts' ratings, earnings surprises,
    and insiders' trades."""
    minutes: int
    """Minutes of Finnhub's limit the plan spans: one without waiting."""
    more: str | None
    """What waiting longer would add, for the context's notice; ``None`` when nothing."""
    requests: int = 0
    """Finnhub requests the plan sends."""
    peers: int = 0
    """Stocks, the likeliest first, that get Finnhub's own list of their peers."""
    full_minutes: int = 1
    """Minutes of Finnhub's limit that gathering everything wanted would span."""


PATIENCE_SLACK_SECONDS: float = 30.0
"""Seconds of waiting allowed beyond what the person chose, since the plan counts whole
minutes of Finnhub's limit and the first may already be partly spent."""


def _patience(wait_seconds: float) -> float:
    """How long Finnhub requests may wait for the next minute, for a report the person
    will wait ``wait_seconds`` for; nothing when they chose not to wait."""
    return wait_seconds + PATIENCE_SLACK_SECONDS if wait_seconds > 0 else 0.0


def _minutes_for(requests: int, per_minute: int) -> int:
    return max(1, math.ceil(requests / per_minute))


COMPETITOR_STOCKS: int = 40
"""Most of the likeliest picks, or of a review's screener candidates, whose closest
competitors are named; every held stock's are, and with the whole screener weighed, every
candidate's, since the shortlisted stocks beyond those whose news is fetched have little
else to set them against their rivals."""

CORE_NEWS: int = 25
"""Stocks, the likeliest picks or largest holdings first, whose news comes before the rest
of the calendar and the other stocks' signals."""

PRIORITY_NEWS_GROUPS: tuple[str, ...] = (
    "Tickers you added",
    "First pass's wildcards",
    "Likeliest picks",
)
"""The groups of :func:`fetch_order` whose stocks matter most to a list of picks, and get
more articles each than the rest (:func:`~app.stats.evidence.article_shares`)."""

REVIEW_PRIORITY_GROUPS: tuple[str, ...] = ("Your holdings",)
"""The same for a portfolio review: the holdings it is about."""

CORE_SIGNALS: int = 5
"""Stocks whose analysts' ratings and earnings surprises come before the rest of the
calendar and the other stocks' news."""


async def plan_requests(
    news_wanted: int,
    horizon_days: float | None,
    wait_seconds: float = 0,
    signals_wanted: int | None = None,
    peers_wanted: int = 0,
) -> FetchPlan:
    """How much a report gathers from Finnhub when the person waits up to ``wait_seconds``
    beyond the key's first minute of requests.

    Requests go where each adds the most, step by step, each step taking what the budget
    left allows: the calendar's first four weeks (every stock's report date in the next
    month, four requests in all); the news of the :data:`CORE_NEWS` likeliest stocks; the
    signals of the first :data:`CORE_SIGNALS` (:data:`SIGNAL_REQUESTS` each); the rest of
    the calendar, up to the holding period or a quarter, when every company reports once;
    the other stocks' news; then their signals, and those of up to ``signals_wanted``
    stocks in all (by default the stocks with news), which only long waits reach, since
    each costs three requests; last, Finnhub's peer lists for up to ``peers_wanted``
    stocks, one request each, which name rivals the screener's industry match can miss.
    Calendar weeks already cached cost nothing.
    So no wait gets news alone: a free plan's minute gives 25 stocks' news, five stocks'
    signals, and six weeks of calendar, and a minute's wait more gives every stock's news
    and a quarter's calendar. FOMC meetings, from the Federal Reserve with no key, cover the
    whole period either way. Without a Finnhub key, news comes from Alpha Vantage's one
    shared feed, which costs nothing per company, and there are no signals.
    """
    days = backdrop_days(horizon_days)
    signals_wanted = max(news_wanted, signals_wanted or 0)
    api_key = finnhub_key()
    if api_key is None:
        return FetchPlan(news_wanted, days, 0, 1, None, 0)
    await recall_finnhub_limit(api_key)
    per_minute = finnhub_requests_per_minute(api_key)
    minutes = 1 + int(max(wait_seconds, 0) // 60)
    today = market_today()
    fewest = min(PICKS_EARNINGS_DAYS, days)
    first_weeks = await uncached_earnings_weeks(today, today + timedelta(days=fewest - 1))
    all_weeks = await uncached_earnings_weeks(today, today + timedelta(days=days - 1))
    later_weeks = max(0, all_weeks - first_weeks)
    left = per_minute * minutes - NEWS_MARGIN - backdrop_finnhub_requests(0)

    def take(wanted: int, cost: int) -> int:
        nonlocal left
        taken = max(0, min(wanted, left // cost)) if cost else wanted
        left -= taken * cost
        return taken

    take(first_weeks, 1)
    news = take(min(news_wanted, CORE_NEWS), 1)
    signals = take(min(news, CORE_SIGNALS), SIGNAL_REQUESTS)
    later = take(later_weeks, 1)
    news += take(news_wanted - news, 1)
    signals += take(news - signals, SIGNAL_REQUESTS)
    if news == news_wanted:
        signals += take(signals_wanted - signals, SIGNAL_REQUESTS)
    peers = take(peers_wanted, 1) if signals == signals_wanted and later == later_weeks else 0
    calendar_days = days if later == later_weeks else min(days, fewest + later * 7)

    whole = (
        backdrop_finnhub_requests(0)
        + all_weeks
        + news_wanted
        + signals_wanted * SIGNAL_REQUESTS
        + peers_wanted
        + NEWS_MARGIN
    )
    more = None
    if (
        news < news_wanted
        or calendar_days < days
        or signals < signals_wanted
        or peers < peers_wanted
    ):
        extra = max(1, _minutes_for(whole, per_minute) - minutes)
        parts = []
        if news < news_wanted:
            parts.append(f"news for {news_wanted - news} more stocks")
        if signals < signals_wanted:
            parts.append(
                f"analysts' ratings and earnings surprises for {signals_wanted - signals} "
                "more stocks"
            )
        if calendar_days < days:
            parts.append(f"{days - calendar_days} more days of calendar")
        if peers < peers_wanted:
            parts.append(f"Finnhub's lists of competitors for {peers_wanted - peers} more stocks")
        more = (
            f"Your Finnhub plan's {per_minute} requests a minute left out {listed(parts)}; "
            f"waiting about {extra} {'minute' if extra == 1 else 'minutes'} more would "
            "add them all."
        )
    spent = per_minute * minutes - NEWS_MARGIN - left
    return FetchPlan(
        news,
        calendar_days,
        signals,
        minutes,
        more,
        spent,
        peers,
        full_minutes=_minutes_for(whole, per_minute),
    )


async def wait_plans(
    groups: list[tuple[str, int]],
    horizon_days: float | None,
    signals_wanted: int | None = None,
    signals_skip: Collection[str] = (),
    most: int = MAX_CANDIDATE_EVENTS,
    peers_wanted: int = 0,
    kind: ReportKind = "picks",
    whole_screener: bool = False,
    priority_groups: Collection[str] = PRIORITY_NEWS_GROUPS,
) -> WaitPlans:
    """What each wait in :data:`~app.models.picks.WAIT_CHOICES` would gather, by
    :func:`plan_requests`, the same plan the request itself makes: the stocks of
    ``groups`` (name and count, in the order the wait is spent on them) get their news, then
    their analysts' ratings, earnings, and insiders as far as each wait allows. The groups
    named in ``signals_skip`` get no signals (a list of picks asks them for candidates
    alone), and ``signals_wanted`` counts those wanted beyond the news. At most ``most``
    stocks get their news, and up to ``peers_wanted`` Finnhub's lists of competitors. The
    stocks of ``priority_groups`` get more articles each than the rest
    (:func:`~app.stats.evidence.article_shares`).
    Each wait's time, and Claude's writing of ``kind`` after it, are corrected by what
    recent runs took."""
    total = min(sum(count for _, count in groups), most)
    per_minute, room = await _minute_room()
    factor = await timing_factor(gather_stage(kind))

    async def plan_for(wait: int) -> tuple[WaitPlan, tuple[int, ...], int]:
        """What waiting ``wait`` seconds gathers, what it amounts to (to compare waits),
        and the minutes gathering everything would take."""
        plan = await plan_requests(total, horizon_days, wait, signals_wanted, peers_wanted)
        headlines = headlines_each(plan.news)
        budget = article_budget(wait)
        # The stocks with news, group by group in order: how many are among those that
        # matter most.
        left, priority = plan.news, 0
        for name, count in groups:
            news = min(count, left)
            left -= news
            priority += news if name in priority_groups else 0
        top, each = article_shares(plan.news, priority, budget)
        read = articles_read(plan.news, priority, budget)
        amount = (plan.news, plan.signals, plan.calendar_days, read, plan.peers)
        news_left, signals_left = plan.news, plan.signals
        planned: list[WaitGroupPlan] = []
        for name, count in groups:
            news = min(count, news_left)
            news_left -= news
            signals = 0 if name in signals_skip else min(count, signals_left)
            signals_left -= signals
            planned.append(
                WaitGroupPlan(
                    name=name,
                    stocks=count,
                    with_news=news,
                    with_signals=signals,
                    articles_each=(top if name in priority_groups else each) if news else 0,
                    headlines_each=headlines if news else 0,
                )
            )
        found = WaitPlan(
            wait_seconds=wait,
            minutes=plan.minutes,
            groups=planned,
            articles=read,
            headlines=headlines * plan.news,
            market_articles=MARKET_ARTICLES_READ + DEAL_ARTICLES_READ,
            market_headlines=PICKS_HEADLINES
            + PICKS_DEAL_HEADLINES
            + PICKS_FOREX_HEADLINES
            + PICKS_CRYPTO_HEADLINES,
            calendar_days=plan.calendar_days,
            full_calendar_days=backdrop_days(horizon_days),
            peer_lists=plan.peers,
            complete=plan.more is None,
            more=plan.more,
            estimated_seconds=round(gather_seconds(plan.requests, room, per_minute, read) * factor),
        )
        return found, amount, plan.full_minutes

    choices: list[WaitPlan] = []
    gathered: tuple[int, ...] | None = None
    full_minutes = 1
    for wait in WAIT_CHOICES:
        found, amount, full_minutes = await plan_for(wait)
        # A wait is worth offering only if it gathers more than every shorter one.
        adds = gathered is None or any(a > b for a, b in zip(amount, gathered, strict=True))
        gathered = (
            amount
            if gathered is None
            else tuple(max(a, b) for a, b in zip(amount, gathered, strict=True))
        )
        choices.append(found.model_copy(update={"adds": adds}))
    full = await _full_plan(choices, full_minutes, plan_for)
    writing, search = await claude_seconds(kind, whole_screener)
    return WaitPlans(
        per_minute=per_minute,
        choices=choices,
        writing_seconds=writing,
        web_search_seconds=search,
        full=full,
    )


FULL_PLAN_TRIES: int = 5
"""Minutes added, one at a time, past the estimate of the wait that gathers everything,
should the estimate fall short (it counts requests, not the articles read)."""


async def _full_plan(
    choices: list[WaitPlan],
    full_minutes: int,
    plan_for: Callable[[int], Awaitable[tuple[WaitPlan, tuple[int, ...], int]]],
) -> WaitPlan | None:
    """The shortest wait that gathers everything: the first choice on offer that does,
    else the wait of ``full_minutes`` of Finnhub's limit (one more for each try that falls
    short), up to :data:`~app.models.research.MAX_PICKS_WAIT_SECONDS`; ``None`` when even
    that leaves something out."""
    complete = next((choice for choice in choices if choice.complete), None)
    if complete is not None:
        return complete
    for extra in range(FULL_PLAN_TRIES):
        wait = (full_minutes - 1 + extra) * 60
        if wait > MAX_PICKS_WAIT_SECONDS:
            return None
        found, _, _ = await plan_for(wait)
        if found.complete:
            return found
    return None


GATHER_SECONDS: int = 20
"""Seconds a list of picks or a review takes to gather what needs no waiting: the stored
screener and holdings, keyless SEC filings, and the requests the key's current minute
allows, sent at once."""


RUN_SECONDS: int = 3600
"""Longest one request may run: Cloud Run's request timeout (``--timeout`` in
``deploy/cloud-run.sh``), and a scheduled job's task timeout."""

RUN_LIMIT: ContextVar[int] = ContextVar("RUN_LIMIT", default=RUN_SECONDS)
"""The longest the current run may take: :data:`RUN_SECONDS` for a request or a scheduled
run, longer for a list made in the background, which its job sets."""

UNATTENDED: ContextVar[bool] = ContextVar("UNATTENDED", default=False)
"""Whether no person waits on the current run: a scheduled or background list or prompt,
made by the nightly job. It then waits out every provider's limit for as long as the run
has left, rather than leave data out, and a background run (:data:`RUN_LIMIT` past
:data:`RUN_SECONDS`, made only for "All data") plans to gather everything."""

RUN_MARGIN_SECONDS: int = 240
"""Seconds kept free of the run's limit besides the wait, Claude's writing, and the web
search: the minute of requests sent before any waiting, :data:`GATHER_SECONDS`, the
articles read, the patience allowed past the wait, and the estimates' own error."""


async def fitting_wait(
    wait_seconds: int,
    started: float,
    kind: ReportKind,
    whole_screener: bool,
    web_search: bool,
    writes: bool,
) -> int:
    """The wait a run that began at ``started`` (on :func:`time.monotonic`'s clock) may
    spend and still finish within :data:`RUN_LIMIT` (:data:`RUN_SECONDS` in a request):
    ``wait_seconds``, or less when the first pass took long or Claude's writing (and the
    web search, when on) will, as recent runs took them. A prompt taken outside the app
    (``writes`` false) leaves no room for writing. The plan's notice says what a
    shortened wait left out."""
    reserve = RUN_MARGIN_SECONDS + (time.monotonic() - started)
    if writes:
        writing, search = await claude_seconds(kind, whole_screener)
        reserve += writing + (search if web_search else 0)
    return max(0, min(wait_seconds, int(RUN_LIMIT.get() - reserve)))


async def _minute_room() -> tuple[int | None, int]:
    """The Finnhub key's requests a minute (``None`` without a key), and how many it may
    still send this minute."""
    api_key = finnhub_key()
    if api_key is not None:
        await recall_finnhub_limit(api_key)
    per_minute = None if api_key is None else finnhub_requests_per_minute(api_key)
    if api_key is None or per_minute is None:
        return per_minute, 0
    return per_minute, max(0, per_minute - await finnhub_sent_this_minute(api_key))


async def gather_estimate(plan: FetchPlan, wait_seconds: float, priority: int = 0) -> int:
    """The uncorrected estimate of gathering ``plan`` with ``wait_seconds``, as the wait's
    menu works it out, for timing the gathering against it; ``priority`` is how many of
    the stocks with news get more articles."""
    per_minute, room = await _minute_room()
    read = articles_read(plan.news, min(priority, plan.news), article_budget(wait_seconds))
    return gather_seconds(plan.requests, room, per_minute, read)


def gather_seconds(requests: int, room: int, per_minute: int | None, articles: int) -> int:
    """About how long gathering takes: :data:`GATHER_SECONDS`, the minutes of Finnhub's
    limit that ``requests`` spill into beyond the ``room`` left this minute (the next
    starting half a minute away on average), and the articles read, a few at a time."""
    waiting = 0
    if per_minute and requests > room:
        later = math.ceil((requests - room) / per_minute)
        waiting = 30 + 60 * (later - 1)
    return GATHER_SECONDS + waiting + reading_seconds(articles)


@router.get(
    "/background",
    response_model=BackgroundPicksStatus,
    summary="Your list of picks being made in the background",
)
async def read_background_picks(user: CurrentUser, session: Session) -> BackgroundPicksStatus:
    """Where your latest list made in the background stands: waiting for the job, running,
    done (with the list's id), failed (with why), or canceled. Returns 503 when the
    database is unavailable."""
    try:
        return await background_status(session, user.id, encryption_available())
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.post(
    "/background",
    response_model=BackgroundPicksStatus,
    summary="Make a list of picks in the background, gathering all the data",
)
async def make_background_picks(
    user: CurrentUser, session: Session, body: Annotated[BackgroundPicksRequest, Body()]
) -> BackgroundPicksStatus:
    """Make a list of picks for ``body.request`` in the nightly job rather than in this
    request, so it may wait as long as gathering all the data takes, up to seven hours,
    where a request to the app stops at an hour. No browser need stay open: the list
    joins your saved picks when it is done.

    The Anthropic key and market data keys this request carries are stored, encrypted,
    until the run ends, and then deleted. It is written on your Anthropic key, within your
    AI limits; on a server that bills, the job's time is charged at cost, as a refresh is.

    With ``kind`` ``prompt``, the run makes the prompt for Claude outside the app instead,
    the same prompt with the same data, ready at ``GET /picks/background/prompt``; no
    Anthropic key is stored, and nothing counts against your AI limits.

    Returns 409 while another is waiting or running, 402 when billing is on and your credit
    would not cover it, 422 without an Anthropic key for a list, and 503 when this server
    cannot store keys or the database is unavailable.
    """
    try:
        expected = run_cost_micros(body.estimated_seconds or PICKS_RUN_SECONDS)
        if not await refresh_paid_for(session, user.id, expected):
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail="A list made in the background runs in the nightly job, which needs "
                "enough credit to cover it: add some in Settings.",
            )
        await start_background(
            session,
            user.id,
            body.request,
            current_provider_keys(),
            body.estimated_seconds,
            kind=body.kind,
        )
        found = await background_status(session, user.id, encryption_available())
    except MissingAnthropicKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except BackgroundRunGoingError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except CredentialsUnavailableError as exc:
        logger.error("Cannot store keys for picks in the background: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="This server cannot store keys, so picks cannot be made in the background.",
        ) from None
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    await start_background_job()
    return found


@router.get(
    "/background/request",
    response_model=PicksRequest,
    summary="What your latest background run was asked for",
)
async def read_background_request(user: CurrentUser, session: Session) -> PicksRequest:
    """The request your latest list or prompt made in the background was asked with: its
    accounts, their cash and which count as untaxed, the notes, and the additional context,
    so the app can say what a built prompt holds on any device, whatever its form says now.
    Returns 404 when none was asked for, and 503 when the database is unavailable."""
    try:
        found = await background_request(session, user.id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if found is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Nothing was made in the background."
        )
    return found


@router.get(
    "/background/prompt",
    response_model=PicksPromptExport,
    summary="The prompt your background run made for Claude outside the app",
)
async def read_background_prompt(user: CurrentUser, session: Session) -> PicksPromptExport:
    """The prompt your latest background run made, to paste into Claude outside the app;
    send its answer to ``/picks/import`` with the ``context`` given here. Returns 404 when
    no run has made one, and 503 when the database is unavailable."""
    try:
        found = await background_prompt(session, user.id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if found is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No prompt was made in the background."
        )
    return PicksPromptExport.model_validate(found)


@router.delete(
    "/background",
    response_model=BackgroundPicksStatus,
    summary="Cancel a list of picks waiting to be made in the background",
)
async def cancel_background_picks(user: CurrentUser, session: Session) -> BackgroundPicksStatus:
    """Cancel your list waiting to be made in the background, deleting the stored keys at
    once. One already running finishes. Returns 503 when the database is unavailable."""
    try:
        await cancel_background(session, user.id)
        return await background_status(session, user.id, encryption_available())
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


async def start_background_job() -> None:
    """Start the nightly job at once for a run just asked for, rather than at the next
    hourly check; where the server has no job (as on a laptop), run it here instead. A
    job that does not start is left to the hourly check, which starts it for any run
    waiting."""
    settings = get_settings()
    if settings.nightly_job is None:
        from app.jobs.nightly import run_background_picks_due

        _background_tasks.add(task := asyncio.create_task(run_background_picks_due()))
        task.add_done_callback(_background_tasks.discard)
        return
    try:
        await run_job(settings.nightly_job)
    except JobStartError as exc:
        logger.warning("The job for picks in the background was not started: %s", exc)


_background_tasks: set["asyncio.Task[int]"] = set()
"""Background runs made in this process where there is no job, kept until done."""


@router.post(
    "/wait-plans",
    response_model=WaitPlans,
    summary="What each wait would gather for a list of picks",
)
async def read_picks_wait_plans(
    session: Session, user: CurrentUser, request: Annotated[PicksRequest, Body()] = PicksRequest()
) -> WaitPlans:
    """For each wait on offer, how many stocks would get their own news, full articles,
    headlines, and analysts' ratings, earnings, and insiders, by group (tickers you added,
    the likeliest picks, your holdings, the other candidates), and how much calendar, for a
    list of picks asked for with ``request``. Nothing is fetched and no request is spent.
    Returns 503 when the account has no screener."""
    universe = await _universe(session, user.id)
    if universe is None or universe.refreshed_at is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NO_SCREENER)
    first = request.first_pass if request.whole_screener else None
    try:
        candidates, _ = await gather_candidates(session, universe, request, first)
        # Only how many holdings there are matters here, not their sector ranks, so the
        # whole universe's companies are not read.
        held, held_figures, _ = await _holdings(
            session, user.id, universe, request.holdings_portfolios, []
        )
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    likeliest = signal_order(candidates, request)
    most = WHOLE_SCREENER_EVENTS if request.whole_screener else MAX_CANDIDATE_EVENTS
    _, groups = fetch_order(
        candidates,
        request.added_symbols,
        held,
        held_figures,
        request.added_first,
        wildcards=[pick.symbol for pick in first.shortlist if pick.wildcard] if first else (),
        most=most,
    )
    signals_wanted = len(likeliest)
    shortlisted = 0
    if request.whole_screener and first is None:
        # The first pass has yet to name its shortlist: plan for its size, in place of the
        # likeliest picks and other candidates, which it reorders.
        kept = [
            (name, count)
            for name, count in groups
            if name in ("Tickers you added", "Your holdings")
        ]
        room = max(0, most - sum(count for _, count in kept))
        shortlisted = min(request.shortlist_size, room)
        # Its favorites become the likeliest picks, which get more articles, as many as
        # the run's own order (:func:`fetch_order`) leaves room for.
        added = sum(count for name, count in kept if name == "Tickers you added")
        likeliest_count = min(
            shortlisted, max(0, CORE_NEWS - added) if request.added_first else CORE_NEWS
        )
        shortlist = [
            ("Likeliest picks", likeliest_count),
            ("First pass's shortlist", shortlisted - likeliest_count),
        ]
        groups = (
            [*kept[:1], *shortlist, *kept[1:]]
            if kept and kept[0][0] == "Tickers you added"
            else [*shortlist, *kept]
        )
        groups = [(name, count) for name, count in groups if count]
        # The run asks every candidate's signals, the leaders' and the shortlist's alike.
        signals_wanted = max(signals_wanted + shortlisted, sum(count for _, count in groups))
    _, peers_order = rival_symbols(
        candidates, request.added_symbols, held_figures, every=request.whole_screener
    )
    peers_wanted = len(peers_order)
    # The shortlist's own, as many as the plan above makes room for.
    peers_wanted += shortlisted
    return await wait_plans(
        groups,
        request.profile.horizon.total_weeks * 7,
        signals_wanted,
        signals_skip={"Your holdings"},
        most=most,
        peers_wanted=peers_wanted,
        kind="picks",
        whole_screener=request.whole_screener,
    )


NEWS_REQUESTS_AT_ONCE: int = 6
"""Company news requests to Finnhub in flight together, well inside its 30 a second."""

EDGAR_REQUESTS_AT_ONCE: int = 4
"""Requests to EDGAR in flight together, inside the SEC's ten a second."""


async def _news(symbol: str, slots: asyncio.Semaphore, days: int = NEWS_DAYS) -> CompanyNews | None:
    """A candidate's news of the last ``days`` days, or ``None`` when it cannot be had."""
    async with slots:
        try:
            return await fetch_company_news(symbol, days=days)
        except NewsFetchError as exc:
            logger.info("No news on %s for Claude's Picks: %s", symbol, exc)
            return None


async def _filings(
    cik: int | None, client: AsyncClient | None, since: date, slots: asyncio.Semaphore
) -> list[SecFiling] | None:
    """A candidate's recent SEC filings, or ``None`` when they cannot be had."""
    if cik is None or client is None:
        return None
    async with slots:
        try:
            return await fetch_company_filings(cik, since, client)
        except DataFetchError as exc:
            logger.info("No SEC filings of CIK %s for Claude's Picks: %s", cik, exc)
            return None


async def _candidate_events(
    shortlist: list[PickCandidate],
    ciks: dict[str, int | None],
    wait_seconds: float = 0,
    horizon_days: float | None = None,
    article_chars: int = CANDIDATE_ARTICLE_CHARS,
    priority: int = 0,
    failed_filings: list[str] | None = None,
) -> list[CandidateEvents]:
    """The news and SEC filings of each candidate on ``shortlist``: one Finnhub request
    each (cached for ten minutes, and shared with the stock page for a short hold) and one
    keyless request to EDGAR, over the windows a hold of ``horizon_days`` asks for, with
    the headlines and the articles read chosen for it (:func:`news_focus`). The first
    ``priority`` (the stocks that matter most) get more articles than the rest, read
    first (:func:`~app.stats.evidence.article_shares`). A source that cannot be read is
    left out for that candidate; the SEC filers whose filings could not be read are added to
    ``failed_filings``, when given."""
    if not shortlist:
        return []
    focus = news_focus(horizon_days)
    today = market_today()
    news_slots = asyncio.Semaphore(NEWS_REQUESTS_AT_ONCE)
    edgar_slots = asyncio.Semaphore(EDGAR_REQUESTS_AT_ONCE)
    edgar: AsyncClient | None
    try:
        edgar = edgar_client()
    except FilingFetchError as exc:
        logger.info("No SEC filings for Claude's Picks: %s", exc)
        edgar = None
    try:
        news, filings = await asyncio.gather(
            asyncio.gather(*(_news(c.symbol, news_slots, focus.news_days) for c in shortlist)),
            asyncio.gather(
                *(
                    _filings(
                        ciks.get(c.symbol),
                        edgar,
                        today - timedelta(days=focus.filing_days),
                        edgar_slots,
                    )
                    for c in shortlist
                )
            ),
        )
    finally:
        if edgar is not None:
            await edgar.aclose()
    if failed_filings is not None:
        failed_filings.extend(
            c.symbol
            for c, found in zip(shortlist, filings, strict=True)
            if found is None and ciks.get(c.symbol) is not None
        )
    now = datetime.now(timezone.utc)
    # The budget of headlines is shared among the candidates whose news was fetched.
    each = headlines_each(sum(1 for found in news if found is not None))
    # Labeling and ranking thousands of articles takes seconds of pure computation, done
    # off the event loop so other requests are not held up meanwhile.
    events = await asyncio.to_thread(
        lambda: [
            candidate_events(
                candidate.symbol,
                None if found_news is None else found_news.articles,
                found,
                now,
                each,
                candidate.name,
                focus,
            )
            for candidate, found_news, found in zip(shortlist, news, filings, strict=True)
        ]
    )
    budget = article_budget(wait_seconds)
    top, rest = article_shares(
        sum(1 for found in news if found is not None),
        sum(1 for found in news[:priority] if found is not None),
        budget,
    )
    read = await with_article_texts(
        [event.headlines for event in events],
        rest,
        article_chars,
        budget,
        first_groups=min(priority, len(events)),
        first_each=top,
        names=[event.symbol for event in events],
    )
    return [
        event.model_copy(update={"headlines": headlines})
        for event, headlines in zip(events, read, strict=True)
    ]


SIGNALS_AT_ONCE: int = 4
"""Stocks whose signals are asked of Finnhub together (three requests each)."""


async def _stock_signals(
    symbol: str, today: date, slots: asyncio.Semaphore
) -> dict[str, float | int | None] | None:
    """One stock's signal columns, or ``None`` when Finnhub supplied none of them."""
    async with slots:
        results = await asyncio.gather(
            fetch_recommendations(symbol),
            fetch_earnings_surprises(symbol),
            fetch_insider_trades(symbol, today),
            return_exceptions=True,
        )
    parts: list[Any] = []
    for result in results:
        if isinstance(result, DataFetchError):
            logger.info("A signal of %s was left out: %s", symbol, result)
            parts.append(None)
        elif isinstance(result, BaseException):
            raise result
        else:
            parts.append(result)
    if all(part is None for part in parts):
        return None
    return signal_facts(parts[0], parts[1], parts[2])


async def _signals(symbols: list[str]) -> dict[str, dict[str, float | int | None]]:
    """The signal columns of each of ``symbols`` that Finnhub could supply."""
    if not symbols or finnhub_key() is None:
        return {}
    slots = asyncio.Semaphore(SIGNALS_AT_ONCE)
    today = market_today()
    found = await asyncio.gather(*(_stock_signals(symbol, today, slots) for symbol in symbols))
    return {symbol: facts for symbol, facts in zip(symbols, found, strict=True) if facts}


async def _peer_lists(
    symbols: Sequence[str], failed: list[str] | None = None
) -> dict[str, list[str]]:
    """Finnhub's list of competitors for each of ``symbols`` it could give; one that
    fails is left to the screener's industry match, and added to ``failed`` when given."""
    if not symbols or finnhub_key() is None:
        return {}
    slots = asyncio.Semaphore(SIGNALS_AT_ONCE)

    async def one(symbol: str) -> list[str]:
        async with slots:
            try:
                return await fetch_finnhub_peers(symbol)
            except DataFetchError as exc:
                logger.info("No Finnhub peers for %s: %s", symbol, exc)
                if failed is not None:
                    failed.append(symbol)
                return []

    found = await asyncio.gather(*(one(symbol) for symbol in symbols))
    return {symbol: names for symbol, names in zip(symbols, found, strict=True) if names}


def rival_symbols(
    candidates: Sequence[PickCandidate],
    added: Sequence[str],
    held: Sequence[ScreenerFacts],
    every: bool = False,
) -> tuple[list[str], list[str]]:
    """The candidates whose closest competitors are named (``added`` and the
    :data:`COMPETITOR_STOCKS` likeliest stocks, or every one when ``every``), and the
    order Finnhub's peer lists are asked for: those, then the held stocks."""
    named = list(
        dict.fromkeys(
            [
                *added,
                *(
                    c.symbol
                    for c in likeliest_stocks(candidates)[: None if every else COMPETITOR_STOCKS]
                ),
            ]
        )
    )
    stocks = {c.symbol for c in candidates if c.asset_type == "stock"}
    owned = [f.symbol for f in held if f.asset_type == "stock"]
    return named, list(dict.fromkeys([*(s for s in named if s in stocks), *owned]))


@dataclass(frozen=True)
class HoldingFacts:
    """What a portfolio review is given of its holdings beyond their prices, gathered as
    for Claude's Picks."""

    figures: list[ScreenerFacts]
    """The screener's facts on each holding it holds, in the order asked."""
    sectors: list[SectorSnapshot]
    """The whole screener's medians, then those of the holdings' sectors."""
    events: list[CandidateEvents]
    backdrop: PicksBackdrop | None
    notices: list[str]
    candidates: list[PickCandidate] = field(default_factory=list)
    """The screener candidates asked for, with their next earnings dates, index
    membership, and signals as far as the wait allowed."""
    competitors: list[ScreenerFacts] = field(default_factory=list)
    """The figures of the holdings' and candidates' closest competitors in neither table."""


SIZE_BOUNDS: dict[str, tuple[float, float]] = {
    "mega": (200e9, math.inf),
    "large": (10e9, 200e9),
    "mid": (2e9, 10e9),
    "small": (0.0, 2e9),
}
"""Each company size's market value, from (inclusive) and to (exclusive), in dollars."""


async def screener_candidates(
    session: AsyncSession,
    user_id: str,
    asset_types: Sequence[str],
    sectors: Collection[str],
    sizes: Collection[str],
    count: int,
    added: Sequence[str] = (),
    exclude: Collection[str] = (),
    first_pass: FirstPassResult | None = None,
) -> list[PickCandidate]:
    """Up to ``count`` securities for a review to weigh buying, none of ``exclude`` (the
    holdings): the tickers ``added`` the screener holds first, then the securities
    ``first_pass`` shortlisted (its wildcards first), then the screener's leaders
    on each measure for ``asset_types``, as Claude's Picks gets them, narrowed to
    ``sectors`` and ``sizes`` (stocks alone; ETFs have neither), strongest first, each with
    where its figures fall in its sector and PyQxel's composite score, as a list of picks
    gives them. Empty without a screener. Costs no request."""
    universe = await _universe(session, user_id)
    if universe is None or universe.refreshed_at is None:
        return []
    leaders = await _leaders(session, universe, tuple(sorted(set(asset_types))))
    # A held class stands for its company, so the review never suggests buying another
    # class of a company the person already owns.
    leaders = await one_class_each(session, universe, leaders, {*added, *exclude})
    found = await universe_stocks(session, universe, list(added))
    chosen = [
        PickCandidate(**screener_facts(found[symbol]).model_dump(), lenses=[])
        for symbol in added
        if symbol in found and symbol not in exclude
    ]
    if first_pass is not None:
        # The first pass's shortlist, after the added tickers and before the leaders,
        # each with its rank there, its wildcards first so their news is fetched.
        ranks: dict[str, int] = {}
        for rank, pick in enumerate(first_pass.shortlist, start=1):
            ranks.setdefault(pick.symbol, rank)
        wild = {pick.symbol for pick in first_pass.shortlist if pick.wildcard}
        lenses = {leader.symbol: leader.lenses for leader in leaders}
        named = await universe_stocks(session, universe, list(ranks))
        shortlisted = [
            PickCandidate(
                **screener_facts(named[symbol]).model_dump(),
                lenses=list(lenses.get(symbol, [])),
                first_pass_rank=rank,
            )
            for symbol, rank in ranks.items()
            if symbol in named and symbol not in exclude
        ]
        chosen = [c.model_copy(update={"first_pass_rank": ranks.get(c.symbol)}) for c in chosen]
        taken = {candidate.symbol for candidate in chosen}
        chosen += sorted(
            (c for c in shortlisted if c.symbol not in taken),
            key=lambda c: (c.symbol not in wild, c.first_pass_rank or 0),
        )
    taken = {candidate.symbol for candidate in chosen} | set(exclude)
    ranked = sorted(
        (c for c in leaders if c.symbol not in taken and fits_filters(c, sectors, sizes)),
        key=lambda c: (-len(c.lenses), -(c.market_cap or 0.0)),
    )
    picked = len([c for c in chosen if c.first_pass_rank is None])
    chosen += ranked[: max(0, count - picked)]
    return with_composite_scores(
        with_sector_percentiles(chosen, await universe_companies(session, universe))
    )


def fits_filters(
    security: ScreenedStock | PickCandidate, sectors: Collection[str], sizes: Collection[str]
) -> bool:
    """Whether ``security`` is of ``sectors`` and ``sizes`` (any, when empty); an ETF has
    neither and always fits."""
    if security.asset_type == "etf":
        return True
    if sectors and security.sector not in sectors:
        return False
    if sizes:
        cap = security.market_cap
        return cap is not None and any(
            SIZE_BOUNDS[size][0] <= cap < SIZE_BOUNDS[size][1] for size in sizes
        )
    return True


async def holding_facts(
    user_id: str,
    symbols: list[str],
    funds: Collection[str] = (),
    horizon_days: float | None = None,
    wait_seconds: float = 0,
    also_news: Sequence[str] = (),
    candidates: Sequence[PickCandidate] = (),
    most: int = MAX_CANDIDATE_EVENTS,
    every_competitor: bool = False,
    kind: ReportKind = "review",
    article_chars: int = CANDIDATE_ARTICLE_CHARS,
) -> HoldingFacts:
    """The screener's figures, sector ranks, next earnings dates, and index membership of
    ``symbols`` (most important first), the news and SEC filings of the first
    ``most`` (:data:`~app.models.picks.MAX_CANDIDATE_EVENTS`) that are not ``funds``, and the market
    backdrop, all from what the picks use: the stored screener, keyless SEC data, and a
    request to Finnhub per company (cached) plus the shared calendars, and each holding's
    analysts' ratings, earnings surprises, and insiders' trades as far as
    :func:`plan_requests` allows within ``wait_seconds``; then the news and filings of
    ``also_news`` (a review's latest picks), which get no figures here, and of the stocks
    among ``candidates`` (screener candidates a review may suggest buying), which come back
    with their listing facts and signals. Every held stock's closest competitors are named,
    and those of the first :data:`COMPETITOR_STOCKS` candidates, or of every one with
    ``every_competitor``. A source that cannot be read is left out with a notice. The
    gathering is timed as ``kind``'s, to correct the times shown before the next.

    The stored screener is read in a short session of its own, closed before any provider
    is asked: a review may wait minutes for its data, and the database may close a
    connection left idle meanwhile.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: When the database cannot be read.
    """
    figures: list[ScreenerFacts] = []
    sectors: list[SectorSnapshot] = []
    companies: list[ScreenedStock] = []
    sp500: set[str] | None = None
    ciks: dict[str, int | None] = {}
    known_funds = set(funds)
    found: dict[str, ScreenedStock] = {}
    async with get_sessionmaker()() as session:
        universe = await _universe(session, user_id)
        if universe is not None and universe.refreshed_at is not None:
            found = await universe_stocks(session, universe, symbols)
            companies = await universe_companies(session, universe)
            sp500 = await _sp500(session, universe)
    # No session is open from here on: what follows asks providers.
    if universe is not None and universe.refreshed_at is not None:
        figures = [screener_facts(found[symbol]) for symbol in symbols if symbol in found]
        known_funds |= {stock.symbol for stock in found.values() if stock.asset_type == "etf"}
        ciks = {symbol: stock.cik for symbol, stock in found.items()}
        figures = with_sector_percentiles(figures, companies)
        sectors = sector_snapshots(
            companies, {figure.sector for figure in figures if figure.sector}
        )
    shortlist = [
        PickCandidate(symbol=symbol, name=symbol, price=0.0, avg_dollar_volume=0.0, lenses=[])
        for symbol in dict.fromkeys(
            [*symbols, *also_news, *(c.symbol for c in candidates if c.asset_type != "etf")]
        )
        if symbol not in known_funds
    ]
    named = [c.symbol for c in candidates if c.asset_type == "stock"][
        : None if every_competitor else COMPETITOR_STOCKS
    ]
    # A review is of the holdings, so their peer lists come first.
    owned = [figure.symbol for figure in figures if figure.asset_type == "stock"]
    peers_order = list(dict.fromkeys([*owned, *named]))
    plan = await plan_requests(
        min(len(shortlist), most), horizon_days, wait_seconds, peers_wanted=len(peers_order)
    )
    shortlist = shortlist[: plan.news]
    # A review is of the holdings: they lead the order and get more articles each.
    priority = sum(1 for symbol in dict.fromkeys(symbols) if symbol not in known_funds)
    estimate = await gather_estimate(plan, wait_seconds, priority)
    async with timed(gather_stage(kind), estimate):
        with finnhub_patience(_patience(wait_seconds)):
            (backdrop, market_notice), events, signals, listed_peers = await asyncio.gather(
                _market(horizon_days, plan.calendar_days),
                _candidate_events(
                    shortlist, ciks, wait_seconds, horizon_days, article_chars, priority
                ),
                _signals([c.symbol for c in shortlist[: plan.signals]]),
                _peer_lists(peers_order[: plan.peers]),
            )
    earnings = None if backdrop is None else backdrop.earnings
    figures = with_signal_facts(with_listing_facts(figures, earnings, sp500), signals)
    offered = with_signal_facts(with_listing_facts(list(candidates), earnings, sp500), signals)
    rivals: list[ScreenerFacts] = []
    if companies:
        offered, figures, rivals = named_competitors(
            offered, figures, companies, named, listed_peers
        )
    notices = [
        notice
        for notice in (
            market_notice,
            plan.more,
            (
                None
                if universe is not None
                else "The screener's figures (valuations, growth, margins, momentum) are "
                "missing: your account has no screener yet."
            ),
            (
                "No holding's own news could be fetched: it comes from Finnhub on your key, "
                "or a paid Alpha Vantage plan."
                if events and all(event.news_articles is None for event in events)
                else None
            ),
        )
        if notice
    ]
    return HoldingFacts(
        figures=figures,
        sectors=sectors,
        events=events,
        backdrop=backdrop,
        notices=notices,
        candidates=offered,
        competitors=rivals,
    )


def fetch_order(
    candidates: list[PickCandidate],
    added: Collection[str],
    held: list[PicksHolding],
    held_figures: list[ScreenerFacts],
    added_first: bool = True,
    wildcards: Collection[str] = (),
    most: int = MAX_CANDIDATE_EVENTS,
) -> tuple[list[PickCandidate], list[tuple[str, int]]]:
    """The stocks whose own news is fetched for a list of picks, in the order the wait is
    spent on them, and the groups they fall in, as (name, count): the tickers the person
    added and the :data:`CORE_NEWS` likeliest picks, in the order ``added_first`` says,
    with the first pass's ``wildcards`` right after the added tickers, since their case
    may rest on news alone; the person's largest held stocks, so Claude knows what they
    already carry; then the other candidates, up to ``most`` in all. ETFs are left out,
    since their news is the market's."""
    count = most if most > MAX_CANDIDATE_EVENTS else EVENTS_SHORTLIST
    likely = events_shortlist(candidates, count, first=added, most=most)
    mine = [c for c in likely if c.symbol in added]
    wild = [
        c for c in likeliest_stocks(candidates) if c.symbol in wildcards and c.symbol not in added
    ]
    picked = {c.symbol for c in mine + wild}
    others = [c for c in likely if c.symbol not in picked]
    core = others[: max(0, CORE_NEWS - len(mine) - len(wild))]
    if not added_first:
        # The likeliest come first; the added tickers then lose no place to make room.
        core = others[:CORE_NEWS]
    taken = {c.symbol for c in mine + wild + core}
    funds = {f.symbol for f in held_figures if f.asset_type == "etf"}
    holdings = [
        PickCandidate(symbol=h.symbol, name=h.symbol, price=0.0, avg_dollar_volume=0.0, lenses=[])
        for h in held
        if h.symbol not in taken and h.symbol not in funds
    ][:MAX_HELD_NEWS]
    taken |= {c.symbol for c in holdings}
    rest = [c for c in likely if c.symbol not in taken]
    leading = [
        ("Tickers you added", mine),
        ("First pass's wildcards", wild),
        ("Likeliest picks", core),
    ]
    if not added_first:
        leading = [leading[2], leading[0], leading[1]]
    order = ([c for _, group in leading for c in group] + holdings + rest)[:most]
    groups = [
        *((name, len(group)) for name, group in leading),
        ("Your holdings", len(holdings)),
        ("Other candidates", len(rest)),
    ]
    return order, [(name, count) for name, count in groups if count]


def signal_order(candidates: list[PickCandidate], request: PicksRequest) -> list[PickCandidate]:
    """Every stock candidate, in the order their analysts' ratings, earnings, and insiders
    are fetched: the added tickers first, or, without ``added_first``, after the
    :data:`CORE_NEWS` likeliest."""
    ordered = likeliest_stocks(candidates, first=request.added_symbols)
    if request.added_first:
        return ordered
    others = [c for c in ordered if c.symbol not in request.added_symbols]
    mine = [c for c in ordered if c.symbol in request.added_symbols]
    return others[:CORE_NEWS] + mine + others[CORE_NEWS:]


MAX_HELD_NEWS: int = 15
"""Most held stocks whose news a list of picks fetches, the largest first."""


@dataclass(frozen=True)
class SecurityFacts:
    """What a stock report is given of its security beyond its own news and signals, as
    Claude's Picks and portfolio reviews are given it."""

    figures: ScreenerFacts | None
    sectors: list[SectorSnapshot]
    filings: list[CandidateFiling]
    backdrop: PicksBackdrop | None
    notices: list[str]


@dataclass(frozen=True)
class ScreenedSecurity:
    """What the stored screener holds of one security, read before anything is fetched."""

    figures: ScreenerFacts | None = None
    sectors: list[SectorSnapshot] = field(default_factory=list)
    sp500: set[str] | None = None
    cik: int | None = None


async def screened_security(symbol: str) -> ScreenedSecurity:
    """``symbol``'s screener figures and sector ranks, its sector's medians, and the
    S&P 500's members, from the screener the account whose request this is may use;
    empty when it has none or the database cannot be read. Read on its own, before a
    report's fetches, since they use the database too."""
    user_id = current_provider_keys().user_id
    figures: ScreenerFacts | None = None
    sectors: list[SectorSnapshot] = []
    sp500: set[str] | None = None
    cik: int | None = None
    if user_id is not None:
        try:
            async with get_sessionmaker()() as session:
                universe = await _universe(session, user_id)
                if universe is not None and universe.refreshed_at is not None:
                    found = await universe_stocks(session, universe, [symbol])
                    if symbol in found:
                        cik = found[symbol].cik
                        companies = await universe_companies(session, universe)
                        [figures] = with_sector_percentiles(
                            [screener_facts(found[symbol])], companies
                        )
                        sectors = sector_snapshots(
                            companies, {figures.sector} if figures.sector else set()
                        )
                        sp500 = await _sp500(session, universe)
        except SQLAlchemyError as exc:
            logger.error("Could not read the screener for a stock report: %s", exc)
    return ScreenedSecurity(figures=figures, sectors=sectors, sp500=sp500, cik=cik)


async def security_facts(
    symbol: str, screened: ScreenedSecurity, horizon_days: float | None
) -> SecurityFacts:
    """What :func:`screened_security` read of ``symbol``, with its next earnings date and
    S&P 500 membership, its keyless SEC filings of the last month, and the market backdrop
    of a period of ``horizon_days``. Its news and signals are left to the caller, which
    fetches more of them. A source that cannot be read is left out, with a notice where it
    matters."""
    figures, sectors, sp500, cik = (
        screened.figures,
        screened.sectors,
        screened.sp500,
        screened.cik,
    )
    filings: list[SecFiling] | None = None
    edgar: AsyncClient | None = None
    if cik is not None:
        try:
            edgar = edgar_client()
        except FilingFetchError:
            edgar = None
    try:
        (backdrop, notice), filings = await asyncio.gather(
            _market(horizon_days),
            _filings(
                cik,
                edgar,
                market_today() - timedelta(days=news_focus(None).filing_days),
                asyncio.Semaphore(1),
            ),
        )
    finally:
        if edgar is not None:
            await edgar.aclose()
    if figures is not None:
        [figures] = with_listing_facts(
            [figures], None if backdrop is None else backdrop.earnings, sp500
        )
    events = candidate_events(symbol, None, filings, datetime.now(timezone.utc))
    return SecurityFacts(
        figures=figures,
        sectors=sectors,
        filings=events.filings,
        backdrop=backdrop,
        notices=[notice] if notice else [],
    )


async def _sp500(session: AsyncSession, universe: Universe) -> set[str] | None:
    """The symbols in ``universe`` the S&P 500 holds, from the SEC's filings of a fund that
    tracks it (keyless, stored by the screener refresh); ``None`` when they cannot be read."""
    try:
        classes = await index_classes(session, "sp500", universe)
    except (DataFetchError, FilingFetchError) as exc:
        logger.info("No S&P 500 members for Claude's Picks: %s", exc)
        return None
    return await index_symbols(session, universe, classes) if classes else None


@dataclass(frozen=True)
class HeldPortfolio:
    """One portfolio shown to Claude: its account and the shares it holds of each security."""

    number: int
    name: str
    account_type: str | None
    contribution_room: float | None
    sales_taxed: bool | None
    shares: dict[str, float]


async def _holdings(
    session: AsyncSession,
    user_id: str,
    universe: Universe,
    portfolios: list[int],
    companies: list[ScreenedStock],
    untaxed: Collection[int] = (),
) -> tuple[list[PicksHolding], list[ScreenerFacts], list[HeldPortfolio]]:
    """What the person holds in ``portfolios``, combined, largest first, priced and
    described from the screener alone, so showing them costs no request, and what each
    portfolio holds on its own. Each says whether selling it may be taxed, from its
    portfolios' account types, a portfolio in ``untaxed`` counting as one whose sales are
    not taxed whatever its type."""
    if not portfolios:
        return [], [], []
    types = await account_settings(session, user_id)
    shares: dict[str, float] = {}
    accounts: dict[str, list[str]] = {}
    taxed: dict[str, list[bool | None]] = {}
    # Shares held where sales are not taxed, apart from the rest, for a holding held in
    # both kinds of account.
    untaxed_shares: dict[str, float] = {}
    each: list[HeldPortfolio] = []
    for number in sorted(set(portfolios)):
        name = await get_portfolio_name(session, user_id, number)
        settings = types.get(number)
        kind = settings.account_type if settings is not None else None
        status = portfolio_sales_taxed(kind, number in untaxed)
        own: dict[str, float] = {}
        for holding in await get_holdings(session, user_id, number):
            shares[holding.symbol] = shares.get(holding.symbol, 0.0) + holding.shares
            own[holding.symbol] = own.get(holding.symbol, 0.0) + holding.shares
            accounts.setdefault(holding.symbol, []).append(f"{name} ({holding.shares:g})")
            taxed.setdefault(holding.symbol, []).append(status)
            if status is False:
                untaxed_shares[holding.symbol] = (
                    untaxed_shares.get(holding.symbol, 0.0) + holding.shares
                )
        room = settings.contribution_room if settings is not None else None
        each.append(HeldPortfolio(number, name, kind, room, status, own))
    if not shares:
        return [], [], each
    found = await universe_stocks(session, universe, list(shares))
    values = {
        symbol: count * found[symbol].price
        for symbol, count in shares.items()
        if symbol in found and found[symbol].price
    }
    total = sum(values.values())
    held = sorted(
        (
            PicksHolding(
                symbol=symbol,
                shares=count,
                accounts=accounts[symbol],
                value=values.get(symbol),
                weight=None if symbol not in values or not total else values[symbol] / total,
                sales_taxed=any_sales_taxed(taxed[symbol]),
                taxed_shares=split[0],
                untaxed_shares=split[1],
            )
            for symbol, count in shares.items()
            for split in [_tax_split(count, untaxed_shares.get(symbol, 0.0))]
        ),
        key=lambda holding: -(holding.value or 0.0),
    )
    figures = with_sector_percentiles(
        [screener_facts(found[h.symbol]) for h in held if h.symbol in found], companies
    )
    return held, figures, each


def _tax_split(shares: float, untaxed: float) -> tuple[float | None, float | None]:
    """A merged holding's taxed and untaxed shares, given only when it is held in both
    kinds of account; both ``None`` otherwise, since ``sales_taxed`` then speaks for every
    share."""
    taxed = shares - untaxed
    if untaxed <= 0 or taxed <= 1e-9:
        return None, None
    return round(taxed, 6), round(untaxed, 6)


def account_snapshots(
    portfolios: list[HeldPortfolio],
    held: list[PicksHolding],
    request: PicksRequest,
) -> list[PicksAccount]:
    """Each portfolio as an account of a plan made for each account apart: its holdings
    valued at the prices ``held`` was valued at (a money-market fund at $1), and, when
    rebuilding, its cash to trade plus its money-market funds and its whole value, else
    its new money."""
    prices: dict[str, float] = {}
    for holding in held:
        if holding.money_market or is_money_market(holding.symbol):
            prices[holding.symbol] = MONEY_MARKET_PRICE
        elif holding.price is not None:
            prices[holding.symbol] = holding.price
        elif holding.value is not None:
            prices[holding.symbol] = holding.value / holding.shares
    accounts: list[PicksAccount] = []
    for portfolio in portfolios:
        holdings = sorted(
            (
                PicksAccountHolding(
                    symbol=symbol,
                    shares=count,
                    value=None if symbol not in prices else round(count * prices[symbol], 2),
                    money_market=is_money_market(symbol),
                )
                for symbol, count in portfolio.shares.items()
            ),
            key=lambda h: -(h.value or 0.0),
        )
        cash: float | None = None
        value: float | None = None
        if request.rebuild:
            cash = request.cash_by_portfolio.get(portfolio.number, 0.0) + sum(
                h.value or 0.0 for h in holdings if h.money_market
            )
            value = cash + sum(h.value or 0.0 for h in holdings if not h.money_market)
        accounts.append(
            PicksAccount(
                portfolio=portfolio.number,
                name=portfolio.name,
                account_type=portfolio.account_type,
                sales_taxed=portfolio.sales_taxed,
                contribution_room=portfolio.contribution_room,
                cash=None if cash is None else round(cash, 2),
                value=None if value is None else round(value, 2),
                new_money=(
                    None
                    if request.rebuild
                    else request.amount_by_portfolio.get(portfolio.number, 0.0)
                ),
                holdings=holdings,
            )
        )
    return accounts


def portfolio_sales_taxed(account_type: str | None, untaxed: bool) -> bool | None:
    """Whether selling at a gain in a portfolio of ``account_type`` may owe tax for this
    list: never when the person marked it ``untaxed``, else as its account type says."""
    return False if untaxed else account_sales_taxed(account_type)


@dataclass(frozen=True)
class RebuildValues:
    """The holdings of a portfolio to rebuild, each priced, and what they are worth."""

    holdings: list[PicksHolding]
    cash: float
    total: float
    unpriced: list[str]


async def rebuild_values(held: list[PicksHolding], cash_available: float) -> RebuildValues:
    """Value every holding for a rebuild: a money-market fund at $1 a share (it is cash),
    the screener's price where it has one, else a quote on the user's keys, in dollars;
    then each
    holding's weight in the whole portfolio, cash included. A holding no key can price is
    left out of the total and named."""

    async def quote(symbol: str) -> float | None:
        try:
            found = await fetch_quote(symbol)
        except DataFetchError as exc:
            logger.info("No price for held %s: %s", symbol, exc)
            return None
        # A listing abroad is quoted in its own currency; the portfolio is in dollars.
        rate = await dollars_per_unit(found.currency)
        return found.price * rate if found.price and rate else None

    missing = [h.symbol for h in held if h.value is None and not is_money_market(h.symbol)]
    quoted = dict(zip(missing, await asyncio.gather(*(quote(s) for s in missing)), strict=True))
    priced: list[PicksHolding] = []
    for holding in held:
        if is_money_market(holding.symbol):
            price: float | None = MONEY_MARKET_PRICE
        elif holding.value is not None:
            price = holding.value / holding.shares
        else:
            price = quoted.get(holding.symbol)
        priced.append(
            holding.model_copy(
                update={
                    "price": price,
                    "value": None if price is None else holding.shares * price,
                    "money_market": is_money_market(holding.symbol),
                }
            )
        )
    cash = cash_available + sum(h.value or 0.0 for h in priced if h.money_market)
    total = cash + sum(h.value or 0.0 for h in priced if not h.money_market)
    weighted = sorted(
        (
            h.model_copy(
                update={"weight": None if h.value is None or not total else h.value / total}
            )
            for h in priced
        ),
        key=lambda h: -(h.value or 0.0),
    )
    unpriced = [h.symbol for h in weighted if h.value is None]
    return RebuildValues(holdings=weighted, cash=cash, total=total, unpriced=unpriced)


LEADERS_TTL_SECONDS: float = 10 * 60
"""How long the screener's leaders on every lens are reused for the same universe and kinds
of security: screening the whole universe once per lens takes seconds, and the wait plans,
the candidate list, and the picks themselves all ask for them."""

_leaders_memory: OrderedDict[tuple[object, ...], tuple[float, list[PickCandidate]]] = OrderedDict()
"""(universe, its refresh, kinds) -> (when, the leaders), the most recent few."""


def clear_leaders_memory() -> None:
    """Forget the screener's leaders, and every security of a universe, kept in memory."""
    _leaders_memory.clear()
    clear_securities_memory()


async def _leaders(
    session: AsyncSession, universe: Universe, kinds: tuple[str, ...]
) -> list[PickCandidate]:
    """The screener's leaders on each lens for ``kinds``, merged, reused for
    :data:`LEADERS_TTL_SECONDS` while the universe is not refreshed. A user's own universe
    is kept for that user alone."""
    owner = current_provider_keys().user_id if universe.own else None
    key = (universe.own, owner, universe.refreshed_at, kinds)
    found = _leaders_memory.get(key)
    if found is not None and time.monotonic() - found[0] < LEADERS_TTL_SECONDS:
        _leaders_memory.move_to_end(key)
        return list(found[1])
    lenses = lenses_for(list(kinds))  # type: ignore[arg-type]
    # Every lens from one read of the figures they rank on, rather than a screen each.
    ranked = await screen_leaders(
        session, universe, [(lens.request(), lens.skips) for lens in lenses]
    )
    led: list[tuple[Lens | str, Sequence[ScreenedStock]]] = list(zip(lenses, ranked, strict=True))
    if wants_stocks(kinds):  # type: ignore[arg-type]
        # The whole screener's best-scored stocks lead the table, from the companies the
        # sector ranks are read from anyway, so they cost no more of the database.
        companies = await universe_companies(session, universe)
        led.insert(0, (SCORE_LEADERS, await asyncio.to_thread(score_leaders, companies)))
    leaders = merge_candidates(led)
    _leaders_memory[key] = (time.monotonic(), leaders)
    while len(_leaders_memory) > 32:
        _leaders_memory.popitem(last=False)
    return list(leaders)


async def held_symbols(session: AsyncSession, user_id: str | None) -> set[str]:
    """Every symbol ``user_id`` holds in any of their portfolios."""
    if user_id is None:
        return set()
    return await stored_held_symbols(session, user_id)


async def one_class_each(
    session: AsyncSession,
    universe: Universe,
    candidates: list[PickCandidate],
    kept: Collection[str] = (),
) -> list[PickCandidate]:
    """``candidates`` with a company that lists several share classes offered once, as the
    class that stands for it (:func:`app.stats.share_classes.main_classes`: one in
    ``kept``, those held or added by hand, else the most traded), with the lenses any of
    its classes led on, and each told its company's other classes. Order is kept."""
    found = await universe_stocks(session, universe, [c.symbol for c in candidates])
    ciks = {stock.cik for stock in found.values() if stock.cik is not None}
    classes = await company_classes(session, universe, ciks)
    main = main_classes(classes, kept)
    others = other_classes(classes)
    by_symbol = {stock.symbol: stock for stock in classes}
    merged: dict[str, PickCandidate] = {}
    for candidate in candidates:
        symbol = main.get(candidate.symbol, candidate.symbol)
        known = merged.get(symbol)
        if known is not None:
            known.lenses.extend(lens for lens in candidate.lenses if lens not in known.lenses)
            continue
        if symbol != candidate.symbol and symbol in by_symbol:
            candidate = PickCandidate(
                **screener_facts(by_symbol[symbol]).model_dump(), lenses=list(candidate.lenses)
            )
        merged[symbol] = candidate.model_copy(
            update={"other_classes": others.get(symbol, []), "lenses": list(candidate.lenses)}
        )
    return list(merged.values())


async def gather_candidates(
    session: AsyncSession,
    universe: Universe,
    request: PicksRequest,
    first_pass: FirstPassResult | None = None,
) -> tuple[list[PickCandidate], list[str]]:
    """The candidates for ``request``: the screener's leaders on each lens for the kinds of
    security asked for, then each added ticker the screener holds that they do not already
    include, then each security ``first_pass`` named, with its figures as any candidate
    has them and its rank there, each company once in the share class that stands for it
    (:func:`one_class_each`); and the added tickers the screener does not hold, which are
    left out. Reading the stored screener costs no request."""
    candidates = await _leaders(session, universe, tuple(request.profile.asset_types))
    added = request.added_symbols
    shortlisted = [pick.symbol for pick in first_pass.shortlist] if first_pass else []
    held = await universe_stocks(session, universe, [*added, *shortlisted])
    for symbol in [*added, *shortlisted]:
        if symbol in held and symbol not in {c.symbol for c in candidates}:
            candidates.append(PickCandidate(**screener_facts(held[symbol]).model_dump(), lenses=[]))
    owned = await held_symbols(session, current_provider_keys().user_id)
    candidates = await one_class_each(session, universe, candidates, {*added, *owned})
    if shortlisted:
        ranks: dict[str, int] = {}
        for rank, symbol in enumerate(shortlisted, start=1):
            ranks.setdefault(symbol, rank)
        candidates = [
            c.model_copy(update={"first_pass_rank": ranks.get(c.symbol)}) for c in candidates
        ]
    return candidates, [symbol for symbol in added if symbol not in held]


# The first pass over the whole screener.


NO_FIRST_PASS: str = (
    "Weighing the whole screener outside the app takes its first pass first: get its "
    "prompts, paste each answer back, then get the main prompt."
)


@dataclass(frozen=True)
class PlannedPart:
    """One part as :mod:`app.stats.first_pass` split it, and its quota."""

    part: Part
    quota: int


@dataclass(frozen=True)
class FirstPassPlan:
    """What a first pass over the whole screener would read, part by part."""

    securities: int
    """Securities the screener holds."""
    eligible: int
    """Of them, those that could be picked, which the first pass reads."""
    parts: list[tuple[FirstPassContext, list[PickCandidate]]]
    """Each part's snapshot and table."""
    plan: list[PlannedPart]
    needed: bool
    """Whether a first pass is needed: false when every eligible security is already among
    the leaders and the tickers added, which the main pass weighs anyway."""


async def first_pass_earnings(fetch: bool) -> list[EarningsEvent] | None:
    """The next four weeks of earnings reports for the first pass's table, or ``None``
    when they cannot be had. With ``fetch``, the weeks not cached are fetched from Finnhub:
    the main pass, which runs next, would fetch the same weeks, and finds them cached.
    Without it, only a calendar already cached is used, so an estimate or a prompt for
    outside the app sends no request."""
    today = market_today()
    end = today + timedelta(days=PICKS_EARNINGS_DAYS - 1)
    try:
        if not fetch and await uncached_earnings_weeks(today, end) > 0:
            return None
        return await fetch_earnings_calendar(today, end)
    except DataFetchError as exc:
        logger.info("No earnings calendar for the first pass: %s", exc)
        return None


async def first_pass_plan(
    session: AsyncSession,
    user_id: str,
    universe: Universe,
    request: PicksRequest,
    *,
    sectors: Collection[str] = (),
    sizes: Collection[str] = (),
    offered: int | None = None,
    purpose: Literal["picks", "review"] = "picks",
    fetch_calendar: bool = False,
    earnings: list[EarningsEvent] | None = None,
    tables: bool = True,
) -> FirstPassPlan:
    """The parts a first pass for ``request`` reads, from the stored screener alone: every
    eligible security of ``sectors`` and ``sizes`` (any, when empty). For a review
    (``purpose``), the securities held are left out, and a first pass is needed when more
    fit than the ``offered`` leaders it would otherwise be given.

    Each row also says when the company next reports earnings (from a cached calendar, or
    a fetched one with ``fetch_calendar``, or ``earnings`` when the caller fetched it
    before opening ``session``), whether the S&P 500 holds it, and its other share classes.
    Without ``tables``, only whether it is needed and how many fit are worked out, with no
    parts, for a caller that reads nothing else."""
    profile = request.profile
    kinds = tuple(profile.asset_types)
    securities = await universe_securities(session, universe)
    owned = await held_symbols(session, user_id)
    held = await stored_held_symbols(session, user_id, request.holdings_portfolios)
    rows = [
        stock
        for stock in eligible(securities, kinds, {*request.added_symbols, *owned})
        if fits_filters(stock, sectors, sizes)
        and not (purpose == "review" and stock.symbol in held)
    ]
    leaders = await _leaders(session, universe, kinds)
    lenses = {leader.symbol: leader.lenses for leader in leaders}
    if offered is None:
        given = set(lenses) | set(request.added_symbols)
        needed = any(stock.symbol not in given for stock in rows)
    else:
        added = set(request.added_symbols)
        needed = len([stock for stock in rows if stock.symbol not in added]) > offered
    if not tables:
        return FirstPassPlan(
            securities=len(securities), eligible=len(rows), parts=[], plan=[], needed=needed
        )
    companies = [stock for stock in securities if stock.asset_type == "stock"]
    split = split_parts(rows)
    counts = quotas([len(part.stocks) for part in split], request.shortlist_size)
    snapshots = sector_snapshots(companies)
    if not needed:
        earnings = None
    elif earnings is None:
        earnings = await first_pass_earnings(fetch_calendar)
    sp500 = await _sp500(session, universe) if needed else None
    classes = other_classes(companies)
    parts: list[tuple[FirstPassContext, list[PickCandidate]]] = []
    for number, (part, quota) in enumerate(zip(split, counts, strict=True), start=1):
        table = with_listing_facts(
            with_sector_percentiles(
                [
                    PickCandidate(
                        **screener_facts(stock).model_dump(exclude={"other_classes"}),
                        lenses=list(lenses.get(stock.symbol, [])),
                        other_classes=classes.get(stock.symbol, []),
                    )
                    for stock in part.stocks
                ],
                companies,
            ),
            earnings,
            sp500,
        )
        context = FirstPassContext(
            profile=profile,
            horizon=profile.horizon.label,
            horizon_weeks=round(profile.horizon.total_weeks, 1),
            today=market_today(),
            added=list(request.added_symbols),
            held=sorted(held),
            additional_context=(request.extra_context or "").strip() or None,
            sectors=snapshots,
            prices_as_of=universe.prices_as_of,
            part=number,
            parts=len(split),
            part_sectors=part.sectors,
            part_securities=len(part.stocks),
            eligible=len(rows),
            quota=max(quota, 1),
            purpose=purpose,
        )
        parts.append((context, table))
    return FirstPassPlan(
        securities=len(securities),
        eligible=len(rows),
        parts=parts,
        plan=[PlannedPart(part, quota) for part, quota in zip(split, counts, strict=True)],
        needed=needed,
    )


def review_picks_request(request: PortfolioAnalysisRequest) -> PicksRequest:
    """A review's options as the picks' first pass takes them: its profile, horizon, and
    notes, the kinds of security and tickers its screener candidates were asked for, and
    the portfolios it reviews as the holdings."""
    candidates = request.candidates or ReviewCandidates()
    profile = request.profile
    years = profile.horizon_years or DEFAULT_REVIEW_HORIZON_DAYS / 365.25
    weeks = max(1, min(round(years * WEEKS_PER_YEAR), int(MAX_HORIZON_YEARS * WEEKS_PER_YEAR)))
    return PicksRequest(
        profile=PicksProfile(
            horizon=Horizon(weeks=weeks),
            risk_tolerance=profile.risk_tolerance,
            asset_types=list(candidates.asset_types),
            notes=profile.notes,
        ),
        holdings_portfolios=request.group or [request.portfolio],
        added_symbols=list(candidates.added_symbols),
        extra_context=request.extra_context,
        whole_screener=True,
        shortlist_size=candidates.shortlist_size,
    )


async def review_first_pass_plan(
    session: AsyncSession,
    user_id: str,
    request: PortfolioAnalysisRequest,
    *,
    fetch_calendar: bool = False,
    tables: bool = True,
    earnings: list[EarningsEvent] | None = None,
) -> FirstPassPlan | None:
    """The first pass a review weighing the whole screener for its candidates reads, or
    ``None`` when it asks for no candidates or the account has no screener;
    ``fetch_calendar``, ``tables``, and ``earnings`` as :func:`first_pass_plan` takes
    them."""
    candidates = request.candidates
    universe = await _universe(session, user_id)
    if candidates is None or universe is None or universe.refreshed_at is None:
        return None
    return await first_pass_plan(
        session,
        user_id,
        universe,
        review_picks_request(request),
        sectors=set(candidates.sectors),
        sizes=set(candidates.sizes),
        offered=candidates.count,
        purpose="review",
        fetch_calendar=fetch_calendar,
        tables=tables,
        earnings=earnings,
    )


def first_pass_result(
    plan: FirstPassPlan,
    answers: Sequence[FirstPassAnswer],
    model: str,
    effort: str | None,
    outside: bool = False,
) -> FirstPassResult:
    """The shortlist from each part's answer, and what made it."""
    joined = merge_answers(
        answers, [item.part for item in plan.plan], [item.quota for item in plan.plan]
    )
    return FirstPassResult(
        shortlist=joined.picks,
        weighed=plan.eligible,
        parts=max(len(plan.parts), 1),
        model=model,
        effort=effort,  # type: ignore[arg-type]
        outside=outside,
        made_at=datetime.now(timezone.utc),
        dropped=joined.dropped,
    )


async def run_first_pass(
    user_id: str,
    universe: Universe,
    request: PicksRequest,
    api_key: SecretStr,
) -> FirstPassResult | None:
    """Make the first pass for ``request`` on the user's Anthropic key, or ``None`` when
    the main pass can weigh every eligible security itself.

    The earnings calendar is fetched, and Claude asked, with no database session open: a
    connection held idle through them may be closed by the database meanwhile. The stored
    screener is read in a short session of its own between the two.

    Raises:
        AnalysisError: As :func:`app.ai.first_pass.read_parts` does.
        sqlalchemy.exc.SQLAlchemyError: When the database cannot be read.
    """
    earnings = await first_pass_earnings(True)
    async with get_sessionmaker()() as session:
        plan = await first_pass_plan(session, user_id, universe, request, earnings=earnings)
    return await read_first_pass(plan, api_key)


async def read_first_pass(plan: FirstPassPlan, api_key: SecretStr) -> FirstPassResult | None:
    """Make the first pass ``plan`` sets out on the user's Anthropic key, or ``None`` when
    none is needed.

    Raises:
        AnalysisError: As :func:`app.ai.first_pass.read_parts` does.
    """
    if not plan.needed or not plan.parts:
        return None
    settings = get_settings()
    async with (
        anthropic_client(api_key) as client,
        timed(FIRST_PASS_STAGE, first_pass_seconds(plan), first_pass_variant()),
    ):
        written = await read_parts(
            plan.parts,
            client=client,
            model=settings.first_pass_model,
            effort=settings.first_pass_effort,
        )
    return first_pass_result(
        plan, [item.output for item in written], written[0].model, settings.first_pass_effort
    )


FIRST_PASS_PART_SECONDS: int = 30
"""About how long a part takes to start answering."""

FIRST_PASS_TOKENS_PER_SECOND: int = 60
"""About how fast the first pass writes its answer, thinking included."""

FIRST_PASS_PICK_TOKENS: int = 60
"""About how many tokens one shortlisted security's line takes in the answer."""

FIRST_PASS_THINKING_TOKENS: int = 6_000
"""About how many tokens a part thinks for before it answers."""


def first_pass_seconds(plan: FirstPassPlan) -> int:
    """The uncorrected estimate of how long ``plan``'s first pass takes: its parts run at
    the same time, so the one with the longest shortlist sets it."""
    if not plan.needed:
        return 0
    longest = max((item.quota for item in plan.plan), default=0)
    return (
        FIRST_PASS_PART_SECONDS
        + (longest * FIRST_PASS_PICK_TOKENS + FIRST_PASS_THINKING_TOKENS)
        // FIRST_PASS_TOKENS_PER_SECOND
    )


async def first_pass_estimate(plan: FirstPassPlan, request: PicksRequest) -> FirstPassEstimate:
    """What ``plan`` would read and cost, and what its shortlist adds to the main pass,
    its time corrected by what recent first passes took."""
    settings = get_settings()
    rendered = [
        render_prompt(FIRST_PASS_SYSTEM_PROMPT, first_pass_messages(context, rows), FirstPassAnswer)
        for context, rows in plan.parts
    ]
    first_tokens = sum(tokens_of(text) for text in rendered) if plan.needed else 0
    quotas_ = [item.quota for item in plan.plan] if plan.needed else []
    output = sum(q * FIRST_PASS_PICK_TOKENS + FIRST_PASS_THINKING_TOKENS for q in quotas_)
    seconds = await corrected_seconds(
        FIRST_PASS_STAGE, first_pass_seconds(plan), first_pass_variant()
    )
    added = min(request.shortlist_size, plan.eligible) if plan.needed else 0
    sample = [row for _, rows in plan.parts for row in rows[:50]]
    row_tokens = (
        tokens_of(candidates_table(sample, (*COLUMNS, "first_pass_rank"))) / len(sample)
        if sample
        else 0
    )
    # Each shortlisted row, and its reason in the snapshot.
    added_tokens = round(added * (row_tokens + FIRST_PASS_PICK_TOKENS))
    return FirstPassEstimate(
        securities=plan.securities,
        eligible=plan.eligible,
        parts=len(plan.parts) if plan.needed else 0,
        shortlist=sum(quotas_),
        first_pass_model=settings.first_pass_model,
        first_pass_tokens=first_tokens,
        first_pass_cost=round(dollars(settings.first_pass_model, first_tokens, output), 2),
        first_pass_seconds=seconds,
        main_pass_model=settings.anthropic_model,
        main_pass_added_candidates=added,
        main_pass_added_tokens=added_tokens,
        main_pass_added_cost=round(dollars(settings.anthropic_model, added_tokens), 2),
        needed=plan.needed,
    )


SHORT_HORIZON_WEEKS: float = 13
"""Holding periods up to a quarter, for which a screener a few sessions old is worth
refreshing before picks are made: their prices move a larger share of the expected gain."""

REFRESH_SOONER_SHORT: int = 3
"""Sessions a screener's prices may be behind before a short holding period's picks
suggest refreshing it more often."""

REFRESH_SOONER_ANY: int = 10
"""Sessions behind, about two weeks, after which any picks suggest refreshing more often."""


def old_prices_notice(
    prices_as_of: date | None,
    horizon_weeks: float,
    now: datetime | None = None,
    review: bool = False,
) -> str | None:
    """What a screener whose prices are older than the last close means for picks, or for
    a ``review``'s suggested buys: Claude weighs its figures as of then, the orders are
    moved to the latest quotes (a review's trades are sized at them anyway), and, when they
    are old for the holding period, a suggestion to refresh more often. ``None`` when its
    prices are the latest closes."""
    if prices_as_of is None:
        return None
    behind = sessions_since(prices_as_of, now or datetime.now(timezone.utc))
    if behind <= 0:
        return None
    days = "trading day" if behind == 1 else "trading days"
    notice = (
        f"Your screener's prices are from {prices_as_of:%B %-d}, {behind} {days} before the "
        "last close, so Claude weighed its figures as of then; "
        + (
            "the trades are sized at the latest prices."
            if review
            else "each pick's order is moved to its latest quote where one can be had."
        )
    )
    when = "a review" if review else "picks"
    short = horizon_weeks <= SHORT_HORIZON_WEEKS
    if (short and behind >= REFRESH_SOONER_SHORT) or behind >= REFRESH_SOONER_ANY:
        notice += (
            " For a holding period this short, refresh your screener more often, ideally the "
            f"evening before {when} (Screener, Refresh Schedule)."
            if short
            else " Refresh your screener more often (Screener, Refresh Schedule), so "
            f"{when} weigh{'s' if review else ''} recent figures."
        )
    return notice


async def screener_prices_notice(
    session: AsyncSession, user_id: str, horizon_weeks: float
) -> str | None:
    """:func:`old_prices_notice` for a review's suggested buys from ``user_id``'s
    screener."""
    universe = await _universe(session, user_id)
    if universe is None:
        return None
    return old_prices_notice(universe.prices_as_of, horizon_weeks, review=True)


REGIME_INDEX: str = "SPY"
"""The fund that stands for the market in the regime's facts and a plan's beta."""


async def _regime(held: Sequence[PicksHolding], cash: float | None) -> MarketRegime | None:
    """Where the market stands (:func:`app.stats.plan_risk.market_regime`), from a year of
    SPY's closes, with the holdings shown valued daily at today's shares (a money-market
    fund and ``cash`` as steady) for their drawdown; ``None`` when SPY cannot be priced."""
    symbols = [h.symbol for h in held if not (h.money_market or is_money_market(h.symbol))]
    try:
        panel = await fetch_close_panel(
            list(dict.fromkeys([REGIME_INDEX, *symbols])), "1y", tolerate_failures=True
        )
    except DataFetchError as exc:
        logger.info("No market regime for the picks: %s", exc)
        return None
    closes = panel.closes
    if REGIME_INDEX not in closes.columns:
        return None
    value: pd.Series | None = None
    priced = [h for h in held if h.symbol in closes.columns and h.symbol != REGIME_INDEX]
    if priced:
        steady = (cash or 0.0) + sum(
            h.value or 0.0 for h in held if h.money_market or is_money_market(h.symbol)
        )
        value = closes[priced[0].symbol].ffill() * priced[0].shares + steady
        for holding in priced[1:]:
            value = value + closes[holding.symbol].ffill() * holding.shares
    return await asyncio.to_thread(market_regime, closes[REGIME_INDEX], value)


MONTHS_FETCHED: int = 25
"""Most candidates whose missing one-month return a list of picks fetches a price history
for: about half of what a free Tiingo key allows an hour, and, made each week, a fifth of
the different symbols it allows a month."""


def months_wanted(
    first: Sequence[PickCandidate], held_figures: Sequence[ScreenerFacts]
) -> list[str]:
    """The securities whose missing one-month return is worth a price history: the
    holdings, whose histories the market's regime reads anyway, then the first
    :data:`MONTHS_FETCHED` of ``first``, the stocks most likely to be picked."""
    held = [f.symbol for f in held_figures if f.return_1m is None]
    mine = {f.symbol for f in held_figures}
    likely = [c.symbol for c in first if c.return_1m is None and c.symbol not in mine]
    return [*dict.fromkeys(held), *dict.fromkeys(likely[:MONTHS_FETCHED])]


async def _months(symbols: Sequence[str], as_of: date | None) -> dict[str, dict[str, float]]:
    """The last month's figures (:func:`app.stats.screening.month_figures`) of each of
    ``symbols`` a price-history key can serve, as of the screener's own date; a stock none
    can serve is left out, and stays without them."""
    if not symbols:
        return {}
    try:
        panel = await fetch_close_panel(list(symbols), "1y", tolerate_failures=True)
    except DataFetchError as exc:
        logger.info("No one-month returns fetched for the picks: %s", exc)
        return {}
    return {
        symbol: figures
        for symbol in panel.closes.columns
        if (symbol not in panel.frames or split_adjusted(panel.frames[symbol]))
        and (figures := month_figures(panel.closes[symbol], as_of))
    }


async def picks_context(
    user_id: str,
    request: PicksRequest,
    api_key: SecretStr | None = None,
) -> PicksContext:
    """Gather the candidates and the backdrop the picks are made from. With
    ``whole_screener``, the first pass's shortlist joins the candidates: the one in the
    request, else one made now on ``api_key``.

    The stored screener and holdings are read in short sessions, each closed before any
    provider or Claude is asked: gathering can take hours in the background, and the
    database closes a connection left idle that long, which would fail the whole run.

    Raises:
        HTTPException: 503 when the account has no screener to pick from, 422 when the
            screener holds nothing of the kinds asked for that is liquid enough to offer,
            and 409 when the whole screener is to be weighed without ``api_key`` or a
            first pass made outside the app, but needs one.
        AnalysisError: When the first pass fails.
        sqlalchemy.exc.SQLAlchemyError: When the database cannot be read.
    """
    started = time.monotonic()
    async with get_sessionmaker()() as session:
        universe = await _universe(session, user_id)
        first_pass_needed = (
            universe is not None
            and universe.refreshed_at is not None
            and request.whole_screener
            and request.first_pass is None
            and api_key is None
            and (await first_pass_plan(session, user_id, universe, request, tables=False)).needed
        )
    if universe is None or universe.refreshed_at is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NO_SCREENER)
    profile = request.profile
    if request.rebuild and not request.holdings_portfolios:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Choose the portfolios to rebuild: their holdings are what the picks replace.",
        )
    if not request.rebuild and request.amount_by_portfolio:
        if sum(request.amount_by_portfolio.values()) <= 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Enter the new money for at least one account.",
            )
    first: FirstPassResult | None = None
    if request.whole_screener:
        first = request.first_pass
        if first is None and api_key is not None:
            # A run no one waits on waits out Finnhub for the first pass's calendar too.
            unattended = RUN_LIMIT.get() - RUN_MARGIN_SECONDS if UNATTENDED.get() else 0
            with finnhub_patience(unattended):
                first = await run_first_pass(user_id, universe, request, api_key)
        elif first_pass_needed:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NO_FIRST_PASS)
    async with get_sessionmaker()() as session:
        candidates, _ = await gather_candidates(session, universe, request, first)
        if not candidates:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="The screener holds nothing to pick from of the kinds you asked for: "
                "candidates must trade at least $5 million a day.",
            )
        securities, etfs = await universe_counts(session, universe)
        companies = await universe_companies(session, universe)
        sp500 = await _sp500(session, universe)
        held, held_figures, portfolios = await _holdings(
            session, user_id, universe, request.holdings_portfolios, companies, request.untaxed()
        )
    # No session is open from here on: what follows asks providers, for as long as hours.
    candidates = with_sector_percentiles(candidates, companies)
    ciks = {stock.symbol: stock.cik for stock in companies}
    classes = other_classes(companies)
    held_figures = [
        figure.model_copy(update={"other_classes": classes.get(figure.symbol, [])})
        for figure in held_figures
    ]
    rebuilt: RebuildValues | None = None
    if request.rebuild:
        rebuilt = await rebuild_values(held, request.cash_total())
        held = rebuilt.holdings
        if rebuilt.total <= 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="The portfolios to rebuild have no value PyQxel can price, and no cash.",
            )
    horizon_days = profile.horizon.total_weeks * 7
    window = holding_window(datetime.now(timezone.utc), round(horizon_days))
    # The first pass and Claude's writing share the request's hour with the wait.
    wait = await fitting_wait(
        request.wait_seconds,
        started,
        "picks",
        request.whole_screener,
        request.web_search,
        writes=api_key is not None,
    )
    # Every stock's signals fit in the table at little cost in tokens, so a long wait
    # fills them in for the candidates beyond those whose news is fetched.
    likeliest = signal_order(candidates, request)
    shortlist, order_groups = fetch_order(
        candidates,
        request.added_symbols,
        held,
        held_figures,
        request.added_first,
        wildcards=[pick.symbol for pick in first.shortlist if pick.wildcard] if first else (),
        most=WHOLE_SCREENER_EVENTS if first else MAX_CANDIDATE_EVENTS,
    )
    # The added tickers, wildcards, and likeliest picks lead the order and get more
    # articles each.
    priority = sum(count for name, count in order_groups if name in PRIORITY_NEWS_GROUPS)
    months_order = months_wanted(shortlist[:priority], held_figures)
    named, peers_order = rival_symbols(
        candidates, request.added_symbols, held_figures, every=first is not None
    )
    # A run no one waits on may wait out providers' limits for all the time it has left,
    # after Claude's writing; a background run also gathers everything in that time.
    room = _patience(wait)
    plan_wait = wait
    if UNATTENDED.get():
        room = max(
            room,
            await fitting_wait(
                RUN_LIMIT.get(),
                started,
                "picks",
                request.whole_screener,
                request.web_search,
                writes=api_key is not None,
            ),
        )
        if RUN_LIMIT.get() > RUN_SECONDS:
            plan_wait = max(wait, int(room))
    plan = await plan_requests(
        len(shortlist), horizon_days, plan_wait, len(likeliest), peers_wanted=len(peers_order)
    )
    wanted_news = shortlist
    shortlist = shortlist[: plan.news]
    estimate = await gather_estimate(plan, wait, priority)
    failed_filings: list[str] = []
    failed_peers: list[str] = []
    async with timed(gather_stage("picks"), estimate):
        with finnhub_patience(room):
            (
                (backdrop, market_notice),
                events,
                signals,
                listed_peers,
                regime,
                months,
            ) = await asyncio.gather(
                _market(horizon_days, plan.calendar_days),
                _candidate_events(
                    shortlist,
                    ciks,
                    wait,
                    horizon_days,
                    # Every list's articles are written up briefly, at the length Claude
                    # is given them; brief_articles is still accepted from older apps.
                    PICKS_ARTICLE_CHARS,
                    priority,
                    failed_filings,
                ),
                _signals([c.symbol for c in likeliest[: plan.signals]]),
                _peer_lists(peers_order[: plan.peers], failed_peers),
                _regime(held, None if rebuilt is None else rebuilt.cash),
                _months(months_order, universe.prices_as_of),
            )
    candidates = with_months(candidates, months)
    held_figures = with_months(held_figures, months)
    missing = missing_data(
        wanted_news,
        plan.news,
        events,
        failed_filings,
        ciks,
        likeliest,
        signals,
        peers_order,
        plan.peers,
        failed_peers,
        finnhub=finnhub_key() is not None,
    )
    candidates = with_listing_facts(
        candidates, None if backdrop is None else backdrop.earnings, sp500
    )
    candidates = with_signal_facts(candidates, signals)
    notices = [
        market_notice,
        plan.more,
        (
            "Each candidate's next earnings date comes from Finnhub's calendar, which could "
            "not be fetched."
            if backdrop is not None and backdrop.earnings is None
            else None
        ),
        (
            "No candidate's own news could be fetched: it comes from Finnhub on your key, "
            "or a paid Alpha Vantage plan."
            if events and all(event.news_articles is None for event in events)
            else None
        ),
        (
            f"{listed(rebuilt.unpriced)} could not be priced, so the rebuild leaves "
            f"{'it' if len(rebuilt.unpriced) == 1 else 'them'} as they are."
            if rebuilt is not None and rebuilt.unpriced
            else None
        ),
        (
            "The screener holds no ETFs, so the candidates are stocks alone."
            if etfs == 0 and "etf" in (profile.asset_types or ["etf"])
            else None
        ),
        old_prices_notice(universe.prices_as_of, profile.horizon.total_weeks),
    ]
    candidates, held_figures, rivals = named_competitors(
        candidates, held_figures, companies, named, listed_peers
    )
    # Claude reads who sets the stocks' weights: an unset sizing resolved as it is settled.
    profile = profile.model_copy(update={"sizing": "risk" if sizes_by_risk(profile) else "claude"})
    if request.rebuild:
        # The portfolio's value is what a rebuild invests, not a separate amount.
        profile = profile.model_copy(update={"amount": None})
    elif request.amount_by_portfolio:
        # New money given for each account is, together, the amount invested.
        profile = profile.model_copy(
            update={"amount": round(sum(request.amount_by_portfolio.values()), 2) or None}
        )
    per_account = request.per_account()
    accounts = account_snapshots(portfolios, held, request) if per_account else []
    scored = with_composite_scores(candidates)
    context = PicksContext(
        profile=profile,
        horizon=profile.horizon.label,
        horizon_weeks=round(profile.horizon.total_weeks, 1),
        today=market_today(),
        holding_from=window[0],
        holding_until=window[1],
        universe=PicksUniverse(
            securities=securities,
            own=universe.own,
            prices_as_of=universe.prices_as_of,
            refreshed_at=universe.refreshed_at,
            has_etfs=etfs > 0,
        ),
        candidates=scored,
        first_pass=first,
        market=None if backdrop is None else backdrop.market,
        deal_headlines=[] if backdrop is None else backdrop.deals,
        forex_headlines=[] if backdrop is None else backdrop.forex,
        crypto_headlines=[] if backdrop is None else backdrop.crypto,
        sectors=sector_snapshots(companies),
        candidate_events=events,
        news_focus=focus_note(news_focus(horizon_days)),
        holdings=held,
        rebuild=request.rebuild,
        cash=None if rebuilt is None else round(rebuilt.cash, 2),
        portfolio_value=None if rebuilt is None else round(rebuilt.total, 2),
        untaxed_account=request.untaxed_account,
        per_account=per_account,
        portfolios=list(dict.fromkeys(request.holdings_portfolios)),
        accounts=accounts,
        untaxed_portfolios=sorted(request.untaxed()),
        holding_figures=with_held_ranks(
            with_composite_scores(
                [ScoredFacts.model_validate(f.model_dump()) for f in held_figures]
            ),
            scored,
        ),
        competitor_figures=rivals,
        additional_context=(request.extra_context or "").strip() or None,
        notice=" ".join(notice for notice in notices if notice) or None,
        missing_data=missing,
        regime=regime,
    )
    return context


def missing_data(
    wanted_news: Sequence[PickCandidate],
    news_planned: int,
    events: Sequence[CandidateEvents],
    failed_filings: Collection[str],
    ciks: Mapping[str, int | None],
    likeliest: Sequence[PickCandidate],
    signals: Mapping[str, object],
    peers_order: Sequence[str],
    peers_planned: int,
    failed_peers: Collection[str],
    finnhub: bool = True,
) -> MissingData | None:
    """What a list wanted but could not gather, each kind likeliest first; ``None`` when
    nothing is missing. News and filings were wanted for ``wanted_news`` (the first
    ``news_planned`` of them asked); signals for every one of ``likeliest``, those in
    ``signals`` found; and Finnhub's competitors for ``peers_order``, the first
    ``peers_planned`` asked, those in ``failed_peers`` refused. Without a Finnhub key
    (``finnhub`` false) no key can give signals or competitors' lists, as the context's
    notice says, so they are not listed stock by stock."""
    with_news = {event.symbol for event in events if event.news_articles is not None}
    failed, refused = set(failed_filings), set(failed_peers)
    missing = MissingData(
        news=[c.symbol for c in wanted_news if c.symbol not in with_news],
        signals=[c.symbol for c in likeliest if c.symbol not in signals] if finnhub else [],
        peers=(
            [
                *(symbol for symbol in peers_order[:peers_planned] if symbol in refused),
                *peers_order[peers_planned:],
            ]
            if finnhub
            else []
        ),
        filings=[
            c.symbol
            for position, c in enumerate(wanted_news)
            if ciks.get(c.symbol) is not None and (position >= news_planned or c.symbol in failed)
        ],
    )
    return missing if missing.symbols() else None


async def fit_picks(
    context: PicksContext,
    request: PicksRequest,
    api_key: SecretStr | None,
    outside: bool = False,
) -> Fitted[PicksContext]:
    """``context`` trimmed, if it must be, so the prompt fits what Claude reads at once:
    counted on ``api_key`` when there is one, else estimated (:func:`fit_to_window`). With
    ``outside``, room is kept for claude.ai's own instructions too.

    The candidates' composite ranks are counted again among the rows that are left, since
    the trim drops the table's last rows whatever their scores: the ranks Claude reads,
    and the list keeps, run from 1 with no gaps. Trimming only shortens the ranks, so the
    prompt still fits.

    First, each article is cut to its opening (:data:`PICKS_ARTICLE_CHARS`), as new lists
    write them up, so a list gathered with longer articles, or read from a publisher's
    page, is given to Claude, kept, and exported alike."""
    context = context.model_copy(
        update={"candidate_events": with_article_openings(context.candidate_events)}
    )
    fitted = await fit_to_window(
        context,
        picks_prompt,
        events="candidate_events",
        tables=("competitor_figures", "candidates"),
        web_search=request.web_search,
        outside=outside,
        api_key=api_key,
    )
    ranked = with_composite_ranks(list(fitted.context.candidates))
    held = with_held_ranks(list(fitted.context.holding_figures), ranked)
    return replace(
        fitted,
        context=fitted.context.model_copy(update={"candidates": ranked, "holding_figures": held}),
    )


def picks_prompt(context: PicksContext) -> str:
    """The whole prompt a list of picks is written from, as it is pasted outside the app,
    which holds all the app sends Claude and the answer's format too."""
    return render_prompt(PICKS_SYSTEM_PROMPT, picks_messages(context), PicksAnswer, True)


def named_competitors(
    candidates: list[PickCandidate],
    held: list[ScreenerFacts],
    companies: Sequence[ScreenedStock],
    symbols: Sequence[str],
    listed: Mapping[str, Sequence[str]] | None = None,
) -> tuple[list[PickCandidate], list[ScreenerFacts], list[ScreenerFacts]]:
    """``candidates`` with the closest competitors of those among ``symbols`` named, and
    ``held`` with every held stock's, and the figures of the competitors in neither table,
    with their sector ranks, for a table of their own. ``listed`` holds Finnhub's lists of
    competitors where a long wait fetched them, which come first."""
    held_symbols_ = {figure.symbol for figure in held}
    candidates, rivals = with_competitors(
        candidates, companies, set(symbols), held_symbols_, listed=listed
    )
    shown = {c.symbol for c in candidates} | {stock.symbol for stock in rivals}
    held, more = with_competitors(held, companies, held_symbols_, shown, listed=listed)
    figures = [screener_facts(stock) for stock in [*rivals, *more]][:MAX_COMPETITOR_FIGURES]
    return candidates, held, with_sector_percentiles(figures, companies)


def _request_key(request: PicksRequest, universe: Universe | None, holdings: str = "") -> str:
    """Fingerprint what the picks were asked for, the screener data they would use, and
    the holdings shown (``holdings``, from :func:`holdings_fingerprint`), so picks are
    reused only while all are unchanged."""
    refreshed = "" if universe is None or universe.refreshed_at is None else universe.refreshed_at
    own = universe is not None and universe.own
    added = ",".join(sorted(request.added_symbols))
    order = "" if request.added_first else "|likeliest-first"
    if request.extra_context:
        order += "|context=" + hashlib.sha256(request.extra_context.encode()).hexdigest()
    if request.holdings_portfolios:
        order += f"|held={sorted(set(request.holdings_portfolios))}:{holdings}"
    if request.rebuild:
        order += f"|rebuild|cash={request.cash_available:.2f}"
        if request.cash_by_portfolio:
            order += "|cash_by=" + _by_portfolio(request.cash_by_portfolio)
    elif request.amount_by_portfolio:
        order += "|amount_by=" + _by_portfolio(request.amount_by_portfolio)
    if request.untaxed_account:
        order += "|untaxed"
    if request.whole_screener:
        order += f"|whole={request.shortlist_size}"
        if request.first_pass is not None:
            order += (
                "|first="
                + hashlib.sha256(request.first_pass.model_dump_json().encode()).hexdigest()
            )
    if request.brief_articles:
        order += "|brief"
    # A choice left unset, as older apps send, keeps the key such a request always had.
    unset = {
        name
        for name, left in (
            ("sizing", request.profile.sizing is None),
            ("skip_small_trades", not request.profile.skip_small_trades),
        )
        if left
    }
    profile = request.profile.model_dump_json(exclude=unset or None)
    text = f"{profile}|{request.web_search}|{refreshed}|{own}|{added}{order}"
    return hashlib.sha256(text.encode()).hexdigest()


def _by_portfolio(dollars: Mapping[int, float]) -> str:
    """Dollars for each portfolio, as text for the reuse key, in portfolio order."""
    return ",".join(f"{number}:{dollars[number]:.2f}" for number in sorted(dollars))


async def holdings_fingerprint(
    session: AsyncSession, user_id: str, portfolios: list[int], untaxed: Collection[int] = ()
) -> str:
    """The shares held in ``portfolios``, each one's account type, and those marked
    ``untaxed`` for this list, as text: picks shown other holdings, a portfolio rebuilt
    after a trade, or one whose sales are taxed differently (its account type changed, or
    it was marked untaxed) are made anew."""
    held: list[str] = []
    types = await account_settings(session, user_id) if portfolios else {}
    for number in sorted(set(portfolios)):
        if number in types and types[number].account_type is not None:
            held.append(f"{number}:type={types[number].account_type}")
        if number in untaxed:
            held.append(f"{number}:untaxed")
        for holding in await get_holdings(session, user_id, number):
            held.append(f"{number}:{holding.symbol}={holding.shares:g}")
    return hashlib.sha256(",".join(held).encode()).hexdigest()[:16] if held else ""


class TooFewPicksError(ValueError):
    """Raised when an answer holds fewer usable picks than a list needs."""


def settle_picks(report: PicksReport, clean: bool = False, most: int = MAX_PICKS) -> PicksReport:
    """Tidy the picks of an answer: tickers upper-cased, a repeated or malformed one
    dropped, at most :data:`~app.models.picks.MAX_PICKS` kept, and the weights scaled to
    sum to 1 (equal when none is given), as whole multiples of 5% when ``clean``.

    Raises:
        TooFewPicksError: If fewer than :data:`~app.models.picks.MIN_PICKS` remain.
    """
    picks: dict[str, Pick] = {}
    for pick in report.picks:
        symbol = pick.symbol.strip().upper()
        if re.fullmatch(SYMBOL_PATTERN, symbol) and symbol not in picks:
            picks[symbol] = pick.model_copy(update={"symbol": symbol})
        if len(picks) == most:
            break
    if len(picks) < MIN_PICKS:
        raise TooFewPicksError(
            f"The answer holds {len(picks)} usable picks; a list needs at least {MIN_PICKS}."
        )
    total = sum(pick.weight for pick in picks.values())
    weights = [pick.weight / total if total > 0 else 1 / len(picks) for pick in picks.values()]
    if clean and len(weights) <= CLEAN_STEP:
        weights = clean_weights(weights)
    settled = [
        pick.model_copy(update={"weight": weight})
        for pick, weight in zip(picks.values(), weights, strict=True)
    ]
    return report.model_copy(update={"picks": settled})


def moved_order(order: PickOrder | None, ratio: float) -> PickOrder | None:
    """``order`` with every price in it multiplied by ``ratio``: set against a price that
    has since moved, it keeps the same distance from the new one."""
    if order is None or ratio == 1:
        return order

    def scaled(value: float | None) -> float | None:
        return None if value is None else value * ratio

    return order.model_copy(
        update={
            "limit_price": scaled(order.limit_price),
            "stop_price": scaled(order.stop_price),
            "stop_loss": scaled(order.stop_loss),
            "take_profit": scaled(order.take_profit),
            "instead": (
                None
                if order.instead is None
                else order.instead.model_copy(
                    update={"switch_above": scaled(order.instead.switch_above)}
                )
            ),
        }
    )


def with_orders(
    report: PicksReport, context: PicksContext, quotes: Mapping[str, float] | None = None
) -> PicksReport:
    """``report`` with each pick's order settled (:func:`app.stats.picks_orders.settle_order`)
    against the prices Claude saw, from the holding period's first session to its last;
    every pick sold at the period's end when the profile says so; and a handoff kept only
    for a recurring investment that holds past the period. A pick in ``quotes``, latest
    prices taken because the screener's were older, has its order moved to its quote,
    keeping the order's distance from the price Claude saw, and the quote recorded."""
    prices = {c.symbol: c.price for c in context.candidates if c.price}
    moved: list[Pick] = []
    for pick in report.picks:
        quote = (quotes or {}).get(pick.symbol)
        if quote is None or quote <= 0:
            moved.append(pick)
            continue
        seen = prices.get(pick.symbol)
        order = moved_order(pick.order, quote / seen) if seen else pick.order
        prices[pick.symbol] = quote
        moved.append(pick.model_copy(update={"order": order, "quoted_price": quote}))
    report = report.model_copy(update={"picks": moved})
    begins = context.holding_from or holding_window(datetime.now(timezone.utc), 1)[0]
    first = market_day(begins)
    last = (
        market_day(context.holding_until)
        if context.holding_until is not None
        else first + timedelta(weeks=context.horizon_weeks)
    )
    # An alternative may be any priced candidate but a pick, or a holding a rebuild sells.
    held = [h.symbol for h in context.holdings] if context.rebuild else []
    picks = settle_orders(
        report.picks, prices, first, max(first, last), held, context.horizon_weeks
    )
    profile = context.profile
    if profile.sell_at_end:
        picks = [pick.model_copy(update={"sell_at_end": True}) for pick in picks]
    keeps_handoff = profile.recurring and not profile.sell_at_end
    handoff = (report.handoff or "").strip() or None if keeps_handoff else None
    return report.model_copy(update={"picks": picks, "handoff": handoff})


SELL_TOLERANCE: float = 0.005
"""Least trim of a holding's weight, half a percent of the portfolio, worth an order; a
holding that is not among the picks is sold whatever its size."""

SPLIT_UNUSABLE: str = (
    "Claude did not say which account each pick goes in, so this is one combined plan for "
    "all the accounts: choose which account to place each order in, keeping each account's "
    "buys within its own cash and sales."
)
"""Said when a plan for each account cannot be used, and the combined plan is shown."""


def _combined(report: PicksReport, notice: str | None) -> PicksReport:
    """``report`` as one plan for every account: no pick placed in an account, no sell
    naming one."""
    return report.model_copy(
        update={
            "picks": [pick.model_copy(update={"allocations": []}) for pick in report.picks],
            "sells": [sell.model_copy(update={"portfolio": None}) for sell in report.sells],
            "account_notice": notice,
        }
    )


NO_WEIGHT: float = 1e-9
"""The most of all the money that counts as none, for rounding."""


def with_allocations(report: PicksReport, context: PicksContext) -> PicksReport:
    """``report`` with each pick's split between accounts checked, when the plan is made
    for each account: an account it does not know is dropped, each pick's shares scaled to
    its weight, and an account planned for more than its money (its value when
    rebuilding, else its new money) scaled back to fit, the rest left in cash, each pick's
    weight then the sum of its shares. A pick the limits left no money for keeps its
    accounts at 0. Without a plan for each account, or when any other pick is left in no
    account, it is one combined plan, the second time saying so."""
    if not context.per_account:
        return _combined(report, None)
    shares = account_shares(context)
    splits = account_splits(report.picks, shares)
    emptied = [
        {
            a.portfolio: 0.0
            for a in pick.allocations
            if pick.weight <= NO_WEIGHT and a.portfolio in shares
        }
        for pick in report.picks
    ]
    if not any(splits) or not all(s or none for s, none in zip(splits, emptied, strict=True)):
        return _combined(report, SPLIT_UNUSABLE)
    planned = {n: sum(split.get(n, 0.0) for split in splits) for n in shares}
    for number, share in shares.items():
        if planned[number] > share + 1e-6:
            for split in splits:
                if number in split:
                    split[number] *= share / planned[number]
    splits = [
        none or {n: w for n, w in split.items() if w > NO_WEIGHT}
        for split, none in zip(splits, emptied, strict=True)
    ]
    if any(not split for split in splits):
        return _combined(report, SPLIT_UNUSABLE)
    money = (context.portfolio_value if context.rebuild else context.profile.amount) or 0.0
    chosen = [
        {place.portfolio: place.claude_weight for place in pick.allocations}
        for pick in report.picks
    ]
    picks = [
        pick.model_copy(
            update={
                "weight": sum(split.values()),
                "allocations": [
                    PickAllocation(
                        portfolio=number,
                        weight=weight,
                        dollars=round(weight * money, 2) if money else None,
                        claude_weight=own.get(number),
                    )
                    for number, weight in sorted(split.items())
                ],
            }
        )
        for pick, split, own in zip(report.picks, splits, chosen, strict=True)
    ]
    over = [n for n in shares if planned[n] - shares[n] > OVERPLANNED]
    idle = {n: share - min(planned[n], share) for n, share in shares.items()}
    notice = idle_notice(context, over, idle) if over else None
    return report.model_copy(update={"picks": picks, "account_notice": notice})


def _sell_window(context: PicksContext) -> tuple[date, date]:
    """The first and last sessions a rebuild's sells may stay open."""
    begins = context.holding_from or holding_window(datetime.now(timezone.utc), 1)[0]
    first = market_day(begins)
    last = (
        market_day(context.holding_until)
        if context.holding_until is not None
        else first + timedelta(weeks=context.horizon_weeks)
    )
    return first, max(first, last)


def trim_reason(weight: float, chosen: float | None, by_risk: bool) -> str:
    """Why a holding at ``weight`` is trimmed when Claude gave no order for it: PyQxel's
    sizing, where Claude's own weight for it (``chosen``) kept it whole."""
    if chosen is None or weight - chosen > SELL_TOLERANCE:
        return "Trimmed to its weight among the picks."
    if by_risk:
        return (
            "Claude kept this holding whole. PyQxel trims it to size the stocks by risk: "
            "the more a stock's price swings, the less money it gets."
        )
    return (
        "Claude kept this holding whole. PyQxel trims it to keep the list within the limits "
        "for its risk tolerance."
    )


def _sell(
    symbol: str,
    weight: float,
    target: float,
    price: float | None,
    given: PickSell | None,
    window: tuple[date, date],
    quotes: Mapping[str, float] | None,
    portfolio: int | None = None,
    chosen: float | None = None,
    by_risk: bool = True,
) -> PickSell | None:
    """The sell or trim of a holding at ``weight`` (its share of the money now) down to
    ``target``, by Claude's order ``given`` where there is one, else at market. A trim that
    the app's sizing made, or made larger, says so: ``chosen`` is the weight Claude gave
    the pick there, and ``by_risk`` whether stocks are sized by risk; ``None``
    when a trim is too small to be worth an order. A holding that is not among the picks
    is always sold, however small, so no holding is left out of the plan unmentioned."""
    action: Literal["sell", "trim"] = "sell" if target <= 0 else "trim"
    if weight <= 0 or (action == "trim" and weight - target <= SELL_TOLERANCE):
        return None
    sell = given or PickSell(
        symbol=symbol,
        name=symbol,
        action=action,
        target_weight=target,
        reason=(
            trim_reason(weight, chosen, by_risk)
            if action == "trim"
            else (
                "Claude kept this holding, but PyQxel's limits for its risk tolerance leave no "
                "money for it."
                if chosen is not None and chosen > SELL_TOLERANCE
                else "Not among the picks, so it is sold to pay for them."
            )
        ),
        order_type="market",
        time_in_force="day",
    )
    if given and action == "trim" and chosen is not None and chosen - target > SELL_TOLERANCE:
        sell = sell.model_copy(
            update={"reason": f"{sell.reason.rstrip()} PyQxel's sizing makes this trim larger."}
        )
    sell = sell.model_copy(
        update={"action": action, "target_weight": target, "portfolio": portfolio}
    )
    # A sell set against a screener price that has since moved keeps its distance.
    quote = (quotes or {}).get(symbol)
    if quote and quote > 0:
        if price and sell.limit_price is not None:
            sell = sell.model_copy(update={"limit_price": sell.limit_price * quote / price})
        price = quote
    return settle_sell(sell, price, *window)


def with_sells(
    report: PicksReport, context: PicksContext, quotes: Mapping[str, float] | None = None
) -> PicksReport:
    """``report`` with the sells a rebuild needs: every priced holding that is not a
    money-market fund and whose target (its pick's weight, else 0) is below its weight
    now is sold or trimmed, by Claude's order where it gave one for it, else at market;
    whole sales come first, then trims, each largest first. With a plan for each account,
    each account's holdings are measured against the pick's share in that account, and
    sold there (:func:`account_sells`). A list that rebuilds nothing has no sells."""
    if not context.rebuild:
        return report.model_copy(update={"sells": []})
    if context.per_account and any(pick.allocations for pick in report.picks):
        return account_sells(report, context, quotes)
    held = {h.symbol: h for h in context.holdings if not h.money_market and h.value is not None}
    targets = {pick.symbol: pick.weight for pick in report.picks}
    chosen = {pick.symbol: pick.claude_weight for pick in report.picks}
    given: dict[str, PickSell] = {}
    for sell in report.sells:
        symbol = sell.symbol.strip().upper()
        if symbol in held and symbol not in given:
            given[symbol] = sell.model_copy(update={"symbol": symbol, "portfolio": None})
    window = _sell_window(context)
    sells: list[PickSell] = []
    for symbol, holding in held.items():
        settled = _sell(
            symbol,
            holding.weight or 0.0,
            targets.get(symbol, 0.0),
            holding.price,
            given.get(symbol),
            window,
            quotes,
            chosen=chosen.get(symbol),
            by_risk=sizes_by_risk(context.profile),
        )
        if settled is not None:
            sells.append(settled)
    value = {symbol: holding.value or 0.0 for symbol, holding in held.items()}
    sells.sort(key=lambda sell: (sell.action != "sell", -value[sell.symbol]))
    return report.model_copy(update={"sells": sells})


def account_sells(
    report: PicksReport, context: PicksContext, quotes: Mapping[str, float] | None = None
) -> PicksReport:
    """A rebuild's sells for each account: each priced holding in an account, other than
    a money-market fund, whose share of all the money is above its pick's share in that
    account (0 when the pick is not bought there) is sold or trimmed there. Claude's sell
    for it is used where it named that account; one naming an account that does not hold
    the security is moved to the one account that does, and otherwise left for the
    sell made here. Sells are listed by account, whole sales first, each largest first."""
    total = context.portfolio_value or 0.0
    if total <= 0:
        return report.model_copy(update={"sells": []})
    holds: dict[str, list[int]] = {}
    for account in context.accounts:
        for holding in account.holdings:
            if not holding.money_market and holding.value is not None:
                holds.setdefault(holding.symbol, []).append(account.portfolio)
    given: dict[tuple[int, str], PickSell] = {}
    for sell in report.sells:
        symbol = sell.symbol.strip().upper()
        owners = holds.get(symbol, [])
        if sell.portfolio in owners:
            number: int | None = sell.portfolio
        else:
            number = owners[0] if len(owners) == 1 else None
        if number is not None and (number, symbol) not in given:
            given[(number, symbol)] = sell.model_copy(update={"symbol": symbol})
    targets = {
        (allocation.portfolio, pick.symbol): allocation.weight
        for pick in report.picks
        for allocation in pick.allocations
    }
    chosen = {
        (allocation.portfolio, pick.symbol): allocation.claude_weight
        for pick in report.picks
        for allocation in pick.allocations
    }
    window = _sell_window(context)
    sells: list[tuple[int, float, PickSell]] = []
    for account in context.accounts:
        for holding in account.holdings:
            if holding.money_market or holding.value is None:
                continue
            key = (account.portfolio, holding.symbol)
            settled = _sell(
                holding.symbol,
                holding.value / total,
                targets.get(key, 0.0),
                holding.value / holding.shares,
                given.get(key),
                window,
                quotes,
                account.portfolio,
                chosen.get(key),
                sizes_by_risk(context.profile),
            )
            if settled is not None:
                sells.append((account.portfolio, holding.value, settled))
    sells.sort(key=lambda item: (item[0], item[2].action != "sell", -item[1]))
    return report.model_copy(update={"sells": [sell for _, _, sell in sells]})


FUNDING_TOLERANCE: float = 0.001
"""The share of the portfolio a pool of money may fall short of its buys by before a limit
sell is made a market one: a tenth of a percent, for rounding."""


def _new_money(report: PicksReport, context: PicksContext) -> dict[int | None, float]:
    """What a rebuild's buys need in each pool of money, as shares of the whole portfolio:
    each pick's weight less what is already held of it, by account when the plan is made
    for each account (keyed by portfolio number), else all together (keyed ``None``)."""
    total = context.portfolio_value or 0.0
    needed: dict[int | None, float] = {}
    if context.per_account and any(pick.allocations for pick in report.picks):
        held_in = {
            (account.portfolio, h.symbol): (h.value or 0.0) / total
            for account in context.accounts
            for h in account.holdings
            if not h.money_market
        }
        for pick in report.picks:
            for allocation in pick.allocations:
                held = held_in.get((allocation.portfolio, pick.symbol), 0.0)
                needed[allocation.portfolio] = needed.get(allocation.portfolio, 0.0) + max(
                    0.0, allocation.weight - held
                )
        return needed
    weights = {h.symbol: h.weight or 0.0 for h in context.holdings if not h.money_market}
    needed[None] = sum(
        max(0.0, pick.weight - weights.get(pick.symbol, 0.0)) for pick in report.picks
    )
    return needed


def with_funded_buys(report: PicksReport, context: PicksContext) -> PicksReport:
    """A rebuild's sells with every limit sell whose money the buys need made a market sell
    for the first session, so each buy has its money when it is placed at the open: a
    cash account cannot buy with a sale that has not filled. In each pool of money (each
    account, when the plan is made for each), the cash and the market sales go first; if
    they fall short of the buys, the limit sells are made market sells, largest first,
    until they do not. A limit sell left is one whose money no buy needs, so it may wait
    for its price."""
    total = context.portfolio_value or 0.0
    if (
        not context.rebuild
        or total <= 0
        or not any(sell.order_type == "limit" for sell in report.sells)
    ):
        return report
    needed = _new_money(report, context)
    by_account = None not in needed
    cash: dict[int | None, float]
    held: dict[tuple[int | None, str], float]
    if by_account:
        cash = {account.portfolio: (account.cash or 0.0) / total for account in context.accounts}
        held = {
            (account.portfolio, h.symbol): (h.value or 0.0) / total
            for account in context.accounts
            for h in account.holdings
            if not h.money_market
        }
    else:
        cash = {None: (context.cash or 0.0) / total}
        held = {(None, h.symbol): h.weight or 0.0 for h in context.holdings}

    def pool(sell: PickSell) -> int | None:
        return sell.portfolio if by_account else None

    def proceeds(sell: PickSell) -> float:
        return max(0.0, held.get((pool(sell), sell.symbol), 0.0) - sell.target_weight)

    short = {
        key: need
        - cash.get(key, 0.0)
        - sum(proceeds(s) for s in report.sells if pool(s) == key and s.order_type == "market")
        for key, need in needed.items()
    }
    made_market: set[int] = set()
    limits = sorted(
        (i for i, sell in enumerate(report.sells) if sell.order_type == "limit"),
        key=lambda i: -proceeds(report.sells[i]),
    )
    for i in limits:
        key = pool(report.sells[i])
        if short.get(key, 0.0) > FUNDING_TOLERANCE:
            made_market.add(i)
            short[key] -= proceeds(report.sells[i])
    if not made_market:
        return report
    first, _ = _sell_window(context)
    sells = [
        (
            sell.model_copy(
                update={
                    "order_type": "market",
                    "limit_price": None,
                    "time_in_force": "day",
                    "good_for_days": None,
                    "cancel_after": first,
                }
            )
            if i in made_market
            else sell
        )
        for i, sell in enumerate(report.sells)
    ]
    return report.model_copy(update={"sells": sells})


def with_no_order_marks(report: PicksReport, context: PicksContext) -> PicksReport:
    """``report`` with each pick's ``no_order`` kept only where it holds: in a rebuild, on a
    holding whose share of the portfolio the pick does not pass by more than
    :data:`REBUILD_TOLERANCE`, so nothing is bought, as the app's steps and the record
    already treat it. Anywhere else the pick buys, so the mark is cleared."""
    total = context.portfolio_value or 0.0
    held = (
        {
            h.symbol.upper(): h.value / total
            for h in context.holdings
            if not h.money_market and h.value is not None
        }
        if context.rebuild and total > 0
        else {}
    )

    def holds(pick: Pick) -> bool:
        share = held.get(pick.symbol.upper())
        return share is not None and pick.weight - share <= REBUILD_TOLERANCE

    return report.model_copy(
        update={
            "picks": [
                (
                    pick.model_copy(update={"no_order": False})
                    if pick.no_order and not holds(pick)
                    else pick
                )
                for pick in report.picks
            ]
        }
    )


def settle_report(
    report: PicksReport, context: PicksContext, quotes: Mapping[str, float] | None = None
) -> PicksReport:
    """An answer's picks tidied, their stocks sized by risk where the profile asks
    (:func:`app.stats.picks_limits.sized_report`, Claude's own weight kept beside), a
    recurring list's weights held within the limits for
    its profile (:func:`app.stats.picks_limits.limited_report`), a plan for each account
    sized within each one's own money
    (:func:`app.stats.picks_limits.fitted_to_accounts`), their orders settled, and
    a rebuild's sells added, those
    whose money the buys need at market (:func:`with_funded_buys`), moved to ``quotes``
    where given (:func:`with_orders`), and each ``no_order`` mark kept only where nothing
    is bought (:func:`with_no_order_marks`).

    Raises:
        TooFewPicksError: If the answer holds too few usable picks.
    """
    most = MAX_REBUILD_PICKS if context.rebuild else MAX_PICKS
    clean = context.profile.weights == "clean"
    recurring = context.profile.recurring
    by_risk = sizes_by_risk(context.profile)
    # Stocks are sized by risk first, where asked; a recurring list is then held within
    # its limits, and made clean within them; any other list is made clean last.
    picked = settle_picks(report, clean and not recurring and not by_risk, most)
    sized = sized_report(picked, context)
    if by_risk and clean and not recurring and len(sized.picks) <= CLEAN_STEP:
        weights = clean_weights([pick.weight for pick in sized.picks])
        sized = sized.model_copy(
            update={
                "picks": [
                    pick.model_copy(update={"weight": weight})
                    for pick, weight in zip(sized.picks, weights, strict=True)
                ]
            }
        )
    fitted, left = fitted_to_accounts(limited_report(sized, context, clean), picked, context)
    placed = with_allocations(with_orders(fitted, context, quotes), context)
    if left is not None and placed.account_notice is None:
        placed = placed.model_copy(update={"account_notice": left})
    funded = with_funded_buys(with_sells(placed, context, quotes), context)
    return with_no_order_marks(funded, context)


async def latest_quotes(symbols: Collection[str]) -> dict[str, float]:
    """The latest price of each of ``symbols`` on the user's keys, leaving out those that
    cannot be quoted."""
    wanted = list(dict.fromkeys(symbols))
    found = await asyncio.gather(*(fetch_quote(s) for s in wanted), return_exceptions=True)
    return {
        symbol: quote.price
        for symbol, quote in zip(wanted, found, strict=True)
        if not isinstance(quote, BaseException) and quote.price > 0
    }


async def priced_report(report: PicksReport, context: PicksContext) -> PicksReport:
    """:func:`settle_report`, with each pick's (and a rebuild's sells') orders moved to its
    latest quote when the screener's prices are older than the last close, so an order set
    against a price days or weeks old is placed near today's. With fresh prices, or when
    nothing can be quoted, the orders stay as Claude set them.

    Raises:
        TooFewPicksError: If the answer holds too few usable picks.
    """
    settled = settle_report(report, context)
    as_of = context.universe.prices_as_of
    if as_of is None or sessions_since(as_of, datetime.now(timezone.utc)) <= 0:
        return settled
    symbols = [pick.symbol for pick in settled.picks] + [sell.symbol for sell in settled.sells]
    quotes = await latest_quotes(symbols)
    return settle_report(report, context, quotes) if quotes else settled


@dataclass(frozen=True)
class PreparedPicks:
    """What a list of picks needs before Claude is asked, or recent picks to reuse."""

    user_id: str
    request: PicksRequest
    key: str
    context: PicksContext | None = None
    api_key: SecretStr | None = None
    cached: PicksResponse | None = None
    usage: UsageMeter = field(default_factory=UsageMeter)
    """What Claude has used for the list so far: the first pass, when one was made."""


async def prepare_picks(
    user: CurrentUser, request: Annotated[PicksRequest, Body()] = PicksRequest()
) -> PreparedPicks:
    """Reuse recent picks for the same profile and screener data, or gather the candidates
    for new ones. Runs as a dependency, so streamed picks fail with an HTTP status before
    their stream opens."""
    settings = get_settings()
    try:
        async with get_sessionmaker()() as session:
            held = await holdings_fingerprint(
                session, user.id, request.holdings_portfolios, request.untaxed_portfolios
            )
            key = _request_key(request, await _universe(session, user.id), held)
            if not request.refresh and settings.analysis_cache_ttl_seconds > 0:
                cached = await find_recent_picks(
                    session,
                    user.id,
                    key,
                    settings.anthropic_model,
                    settings.picks_effort,
                    datetime.now(timezone.utc)
                    - timedelta(seconds=settings.analysis_cache_ttl_seconds),
                )
                if cached is not None:
                    return PreparedPicks(
                        user_id=user.id,
                        request=request,
                        key=key,
                        cached=cached.model_copy(update={"cached": True}),
                    )
            api_key = anthropic_key()
            await check_ai_limits(user)
        # Gathered with no session held open (:func:`picks_context`).
        with metered(UsageMeter()) as usage:
            context = await picks_context(user.id, request, api_key)
        context = (await fit_picks(context, request, api_key)).context
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    except AnalysisError as exc:  # The first pass over the whole screener failed.
        raise ai_error(exc) from exc
    return PreparedPicks(
        user_id=user.id, request=request, key=key, context=context, api_key=api_key, usage=usage
    )


Prepared = Annotated[PreparedPicks, Depends(prepare_picks)]


async def _recent_picks(prepared: PreparedPicks) -> PicksResponse | None:
    """Picks just stored for the same request, as by one that held the slot before, or
    ``None``; a database failure counts as none."""
    settings = get_settings()
    if prepared.request.refresh or settings.analysis_cache_ttl_seconds <= 0:
        return None
    try:
        async with get_sessionmaker()() as session:
            found = await find_recent_picks(
                session,
                prepared.user_id,
                prepared.key,
                settings.anthropic_model,
                settings.picks_effort,
                datetime.now(timezone.utc) - timedelta(seconds=settings.analysis_cache_ttl_seconds),
            )
    except SQLAlchemyError:
        return None
    return None if found is None else found.model_copy(update={"cached": True})


async def _response(
    user_id: str,
    context: PicksContext,
    report: PicksReport,
    model: str,
    usage: PicksUsage | None = None,
) -> PicksResponse:
    """A finished list with the screener's figures for each pick it holds, and what Claude
    used to make it when the app asked it; the figures are left out when the database
    cannot be read."""
    securities = []
    previous = None
    try:
        async with get_sessionmaker()() as session:
            universe = await _universe(session, user_id)
            if universe is not None:
                found = await universe_stocks(
                    session, universe, [pick.symbol for pick in report.picks]
                )
                securities = [found[p.symbol] for p in report.picks if p.symbol in found]
            previous = await previous_twin(session, user_id, context.horizon_weeks)
    except SQLAlchemyError as exc:
        logger.error("Could not read the picks' figures: %s", exc)
    return PicksResponse(
        report=report,
        securities=securities,
        context=context,
        model=model,
        generated_at=datetime.now(timezone.utc),
        usage=usage,
        twin=_twin(report, context, previous),
        plan_risk=await _plan_risk(report, context),
    )


async def _plan_risk(report: PicksReport, context: PicksContext) -> PlanRisk | None:
    """The settled list's estimated volatility and beta beside its target
    (:func:`app.stats.plan_risk.plan_risk`), from a year of its picks' and SPY's closes;
    ``None`` when they cannot be priced. Advice only: nothing is changed by it."""
    weights: dict[str, float] = {}
    for pick in report.picks:
        weights[pick.symbol] = weights.get(pick.symbol, 0.0) + pick.weight
    try:
        panel = await fetch_close_panel(
            list(dict.fromkeys([*weights, REGIME_INDEX])), "1y", tolerate_failures=True
        )
    except DataFetchError as exc:
        logger.info("No plan risk for the picks: %s", exc)
        return None
    cash_like = [symbol for symbol in weights if is_money_market(symbol)]
    return await asyncio.to_thread(
        plan_risk,
        weights,
        panel.closes,
        REGIME_INDEX,
        context.profile.risk_tolerance,
        cash_like,
    )


def _twin(
    report: PicksReport, context: PicksContext, previous: PicksTwin | None
) -> PicksTwin | None:
    """The list's score-only twin, carrying over the ``previous`` one's stocks that still
    rank high, with how much it traded since; never shown to Claude."""
    twin = twin_of(
        report, context, [h.symbol for h in previous.holdings] if previous is not None else ()
    )
    if twin is None:
        return None
    return twin.model_copy(
        update={
            "turnover": twin_turnover(twin, previous),
            "spread_cost": twin_spread_cost(twin, previous, context),
        }
    )


async def _remember(
    user_id: str, key: str, response: PicksResponse, model: str, effort: str
) -> PicksResponse:
    """Store new picks; if the database fails, return them unsaved rather than lose them."""
    try:
        async with get_sessionmaker()() as session:
            return await save_picks(session, user_id, key, response, model, effort)
    except SQLAlchemyError as exc:
        logger.error("Could not store Claude's Picks: %s", exc)
        return response


async def _after_saving(user_id: str, saved: PicksResponse, request: PicksRequest) -> None:
    """What every list saved (or reused) starts, made in the app or outside it alike: its
    automatic checks, and its portfolios keeping in step with it."""
    await _start_checks(user_id, saved, request)
    await _start_following(user_id, saved, request)


async def _start_following(user_id: str, saved: PicksResponse, request: PicksRequest) -> None:
    """Make the portfolios a rebuild rebuilt follow the list when ``request`` asks and the
    plan can be split among them; otherwise a new list for a portfolio stops it following
    an older one. A failure is logged and the list kept."""
    if saved.id is None or not request.holdings_portfolios:
        return
    try:
        async with get_sessionmaker()() as session:
            if request.rebuild and request.follow_portfolio and followable(saved):
                await start_following(
                    session, user_id, str(saved.id), saved.context.portfolios, final_on(saved)
                )
            else:
                await stop_following(session, user_id, portfolios=request.holdings_portfolios)
    except SQLAlchemyError as exc:
        logger.warning("Portfolios were not set to follow list %s: %s", saved.id, exc)


async def _start_checks(user_id: str, saved: PicksResponse, request: PicksRequest) -> None:
    """Turn automatic checks on for a list just saved (or reused) when ``request`` asks,
    storing the request's market data keys for them when none are stored yet; a failure
    is logged and the list kept, its checks left for the person to switch on."""
    if not request.automatic_checks or saved.id is None:
        return
    try:
        async with get_sessionmaker()() as session:
            await start_for_new_list(
                session, user_id, saved.id, ends_on(saved), market_today(), current_provider_keys()
            )
    except (SQLAlchemyError, CredentialsUnavailableError) as exc:
        logger.warning("Automatic checks were not turned on for list %s: %s", saved.id, exc)


async def _finish(
    prepared: PreparedPicks, context: PicksContext, written: Written[PicksReport]
) -> PicksResponse:
    """Settle, look up, and store newly written picks.

    Raises:
        AnalysisError: If the answer holds too few usable picks.
    """
    try:
        report = await priced_report(written.output, context)
    except TooFewPicksError as exc:
        raise AnalysisError(str(exc)) from exc
    settings = get_settings()
    saved = await _remember(
        prepared.user_id,
        prepared.key,
        await _response(prepared.user_id, context, report, written.model, prepared.usage.summary()),
        settings.anthropic_model,
        settings.picks_effort,
    )
    await _after_saving(prepared.user_id, saved, prepared.request)
    return saved


@router.post("", response_model=PicksResponse, summary="Claude's Picks for a holding period")
async def create_picks(prepared: Prepared) -> PicksResponse:
    """Have Claude pick the securities to buy now and hold for ``profile.horizon``.

    The candidates are the leaders of your screener (your own, when your nightly refresh
    has built one, else the shared one) on market cap, momentum, recent returns, free
    cash flow yield, P/E, growth, return on equity, margins, and low volatility, and its
    most traded ETFs, each at least $5 million traded a day. Claude ranks five to ten of
    them for the holding period, risk tolerance, amount, and notes given, with a weight,
    reasons, risk, and how to buy and when to sell for each. With ``web_search``, Claude
    searches the web first, and every fact it brings back is in
    ``context.web_research`` with its sources. All the data is in ``context``, and the
    screener's figures for each pick in ``securities``.

    It is written with, and billed to, your own Anthropic key (the ``X-Anthropic-Key``
    header), within your AI limits, and stored under your account. Picks for the same
    profile and screener data within ``ANALYSIS_CACHE_TTL_SECONDS`` are returned again
    with ``cached`` set and no charge, unless ``refresh`` is true.

    Returns 403 without a valid Anthropic key, 422 when the screener holds nothing to pick
    from or the model declines, 429 beyond your AI limits, 502 when Claude's answer cannot
    be used, and 503 when you have no screener yet, the database is unavailable, or
    Anthropic rate limits your account.
    """
    if prepared.cached is not None:
        await _after_saving(prepared.user_id, prepared.cached, prepared.request)
        return prepared.cached
    async with request_slot(("picks", prepared.user_id, prepared.key)):
        again = await _recent_picks(prepared)
        if again is not None:
            await _after_saving(prepared.user_id, again, prepared.request)
            return again
        assert prepared.api_key is not None and prepared.context is not None
        context = prepared.context
        try:
            with metered(prepared.usage):
                async with anthropic_client(prepared.api_key) as client:
                    if prepared.request.web_search:
                        async with search_timer():
                            context = await add_web_research(
                                context,
                                picks_research_task(context),
                                client=client,
                                searches=get_settings().picks_web_searches,
                            )
                    async with writing_timer("picks", prepared.request.whole_screener):
                        report, model = await write_picks(context, client=client)
            return await _finish(prepared, context, Written(output=report, model=model))
        except AnalysisError as exc:
            raise ai_error(exc) from exc


@router.post(
    "/stream",
    response_class=EventSourceResponse,
    dependencies=[Depends(one_stream)],
    summary="Stream Claude's Picks as Server-Sent Events",
)
async def stream_picks_events(prepared: Prepared) -> AsyncIterator[ServerSentEvent]:
    """Stream the picks of ``create_picks`` as Claude makes them.

    The same failures return the same statuses before the stream opens. Then it sends
    ``context`` (the :class:`PicksContext`), ``thinking`` and ``report`` fragments,
    ``search`` (a :class:`WebSearchQuery`) for each web search when ``web_search`` is on,
    ``fallback`` when a model declines part-way and another continues, and ``result`` (the
    :class:`PicksResponse`) or ``error``, as the stock analysis stream does. Reused picks
    are sent as ``context`` then ``result`` alone.
    """
    if prepared.cached is not None:
        await _after_saving(prepared.user_id, prepared.cached, prepared.request)
        yield ServerSentEvent(event="context", data=prepared.cached.context)
        yield ServerSentEvent(event="result", data=prepared.cached)
        return
    async with request_slot(("picks", prepared.user_id, prepared.key)):
        again = await _recent_picks(prepared)
        if again is not None:
            await _after_saving(prepared.user_id, again, prepared.request)
            yield ServerSentEvent(event="context", data=again.context)
            yield ServerSentEvent(event="result", data=again)
            return
        assert prepared.api_key is not None and prepared.context is not None
        context = prepared.context
        yield ServerSentEvent(event="context", data=context)
        try:
            with metered(prepared.usage):
                async with anthropic_client(prepared.api_key) as client:
                    if prepared.request.web_search:
                        async with search_timer():
                            async for found in with_web_research(
                                context,
                                picks_research_task(context),
                                client=client,
                                searches=get_settings().picks_web_searches,
                            ):
                                if isinstance(found, AnalysisDelta):
                                    yield ServerSentEvent(event=found.channel, data=found)
                                elif isinstance(found, WebSearchQuery):
                                    yield ServerSentEvent(event="search", data=found)
                                else:
                                    context = found
                    async for item in timed_writing(
                        stream_picks(context, client=client),
                        "picks",
                        prepared.request.whole_screener,
                        lambda item: isinstance(item, Written),
                    ):
                        if isinstance(item, Written):
                            response = await _finish(prepared, context, item)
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


@router.post(
    "/candidates",
    response_model=PicksCandidateList,
    summary="The securities your next picks would weigh",
)
async def read_picks_candidates(
    session: Session, user: CurrentUser, request: Annotated[PicksRequest, Body()] = PicksRequest()
) -> PicksCandidateList:
    """The candidates a list of picks made with ``request`` would be chosen from: the
    screener's leaders on each measure, with the measures each led on, then each ticker in
    ``added_symbols`` the screener holds, and the added tickers it does not hold. It reads
    only the stored screener, so it costs no request and no Anthropic tokens.

    Returns 503 when you have no screener yet or the database is unavailable.
    """
    try:
        universe = await _universe(session, user.id)
        if universe is None or universe.refreshed_at is None:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NO_SCREENER)
        candidates, missing = await gather_candidates(session, universe, request)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    added = set(request.added_symbols)
    return PicksCandidateList(
        candidates=[
            PicksCandidateRow(
                symbol=candidate.symbol,
                name=candidate.name,
                asset_type=candidate.asset_type,
                sector=candidate.sector,
                lenses=candidate.lenses,
                added=candidate.symbol in added,
            )
            for candidate in candidates
        ],
        missing=missing,
        own=universe.own,
    )


@router.get("", response_model=PicksList, summary="Your stored lists of Claude's Picks")
async def read_picks_list(
    session: Session, user: CurrentUser, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> PicksList:
    """Return your stored lists of picks, newest first, each with its tickers but not its
    reasons. Reading them costs nothing. Returns 503 when the database is unavailable."""
    try:
        return await list_picks(session, user.id, limit)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.get("/latest", response_model=PicksResponse, summary="Your latest Claude's Picks")
async def read_latest_picks(session: Session, user: CurrentUser) -> PicksResponse:
    """Return your newest stored picks, whatever they were made for, so they can be shown
    again without a charge. Returns 404 when you have none, and 503 when the database is
    unavailable."""
    try:
        picks = await latest_picks(session, user.id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if picks is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No picks yet.")
    return picks.model_copy(update={"cached": True})


MAX_TRACKED_LISTS: int = 20
"""Most stored lists measured at once, to bound the prices one request asks for."""

Benchmark = Annotated[
    PicksBenchmark,
    Query(
        description="The fund the picks are compared with: SPY for the S&P 500, QQQ for "
        "the Nasdaq-100, DIA for the Dow, IWM for small caps, or VTI for the whole US market."
    ),
]

Scope = Annotated[
    PicksScope,
    Query(
        description="What a rebuild counts: ``portfolio``, everything held before it, kept "
        "or sold, from the last close before the list (a sale up to its fill); ``picks``, "
        "only what Claude said to hold, the holdings sold left out."
    ),
]

OtherScope = Annotated[
    list[UUID] | None,
    Query(
        max_length=MAX_TRACKED_LISTS,
        description="Lists measured in the other scope than ``scope``, each chosen apart.",
    ),
]


IncludeChecks = Annotated[
    bool,
    Query(
        description="Adjust each list by its Claude checks' advice: each sell or trim at the "
        "open after its check, each suggested buy replayed as a list's buys are (its own "
        "row, counted in the total), and money a check held kept as cash. Off by default: "
        "the original plan alone."
    ),
]


async def _claude_checks(
    session: AsyncSession, user_id: str, lists: list[PicksResponse], include: bool
) -> dict[str, list[PicksCheck]] | None:
    """Each list's Claude checks, read fresh from the database, when ``include``; else
    ``None``, to measure the plans alone."""
    if not include:
        return None
    return await claude_checks_of(session, user_id, [p.id for p in lists if p.id is not None])


def _check_buys(checks: dict[str, list[PicksCheck]] | None) -> list[str]:
    """The symbols the checks suggested buying, to be priced with the lists'."""
    return [buy.symbol for found in (checks or {}).values() for c in found for buy in c.buys]


def _measure(
    picks: PicksResponse,
    closes: pd.DataFrame,
    benchmark: PicksBenchmark,
    today: date,
    bars: dict[str, pd.DataFrame],
    cash: pd.Series | None,
    scope: PicksScope,
    checks: dict[str, list[PicksCheck]] | None,
    through_next_open: bool = False,
) -> tuple[PicksPerformance, pd.DataFrame]:
    """The list measured as :func:`measure` does, or adjusted by its Claude checks when
    ``checks`` holds them (:func:`with_checks`)."""
    if checks is None:
        return measure(picks, closes, benchmark, today, bars, cash, scope, through_next_open)
    return with_checks(
        picks,
        closes,
        benchmark,
        today,
        bars,
        checks.get(str(picks.id), []),
        cash,
        scope,
        through_next_open,
    )


def scope_of(picks_id: UUID | None, scope: PicksScope, other: Collection[UUID]) -> PicksScope:
    """The scope one list is measured in: ``scope``, or the other one when the list is
    among ``other``."""
    if picks_id in other:
        return "picks" if scope == "portfolio" else "portfolio"
    return scope


async def _closes(
    lists: list[PicksResponse], benchmark: str, extra: Sequence[str] = ()
) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    """Daily adjusted closes of every pick, alternative, and sale in ``lists``, of
    ``extra`` (a check's candidates and buys), and of the benchmark, back to just before
    the oldest list, leaving out what cannot be priced, and each one's daily bars, which
    the picks' orders are replayed on.

    Raises:
        DataFetchError: If nothing at all can be priced.
    """
    today = market_today()
    oldest = min(start_day(picks.generated_at) for picks in lists)
    # A rebuild's sales are measured too, from the close before the list to the sale.
    symbols = list(
        dict.fromkeys(
            [pick.symbol for picks in lists for pick in picks.report.picks]
            # An alternative is priced too, for a pick that ran away from its order.
            + [
                pick.order.instead.symbol
                for picks in lists
                for pick in picks.report.picks
                if pick.order is not None and pick.order.instead is not None
            ]
            + [sell.symbol.upper() for picks in lists for sell in picks.report.sells]
            + [symbol.upper() for symbol in extra]
            + [benchmark]
        )
    )
    panel = await fetch_close_panel(
        symbols, history_period(oldest, today), "1d", tolerate_failures=True
    )
    return panel.closes, {symbol: daily_bars(frame) for symbol, frame in panel.frames.items()}


def _key(
    benchmark: PicksBenchmark,
    picks_id: UUID | None,
    scope: PicksScope,
    other: Collection[UUID],
    include_checks: bool,
) -> str:
    """The name a list's outcome is kept under, measured as asked."""
    return variant_key(benchmark, scope_of(picks_id, scope, other), include_checks)


async def _frozen(
    session: AsyncSession, user_id: str, keys: Mapping[UUID, str]
) -> dict[UUID, Outcome]:
    """The stored outcomes of the lists in ``keys``, each under its key, that can still be
    read; a list without one is measured afresh."""
    stored = await stored_outcomes(session, user_id, keys)
    found = {picks_id: thawed(value) for picks_id, value in stored.items()}
    return {picks_id: outcome for picks_id, outcome in found.items() if outcome is not None}


@dataclass
class _Measured:
    """Lists measured: each one's outcome, and with twins asked, each one's twin's
    (``None`` for a list without a twin)."""

    outcomes: dict[UUID, Outcome] = field(default_factory=dict)
    twins: dict[UUID, Outcome | None] = field(default_factory=dict)
    trades: dict[UUID, ListTrades | None] = field(default_factory=dict)


TRADES_KEY: str = "trades"
"""The name a list's trades are kept under, for the record's estimated taxes: they do not
depend on the benchmark, the scope, or the checks."""


def twin_key(benchmark: PicksBenchmark) -> str:
    """The name a list's twin's outcome is kept under: its scope and the checks do not
    apply to it."""
    return f"twin|{benchmark}"


async def _keep(
    session: AsyncSession, user_id: str, picks_id: UUID, key: str, value: dict[str, Any]
) -> None:
    """Keep ``value`` as an outcome; a failure is logged, and the list measured again
    next time."""
    try:
        await save_outcome(session, user_id, picks_id, key, value)
    except SQLAlchemyError as exc:
        logger.warning("The outcome of picks %s could not be kept: %s", picks_id, exc)
        await session.rollback()


async def _measured(
    session: AsyncSession,
    user_id: str,
    lists: list[PicksResponse],
    benchmark: PicksBenchmark,
    scope: PicksScope,
    other: Collection[UUID],
    include_checks: bool,
    cash: pd.Series | None,
    twins: bool = False,
    kept: Collection[UUID] = (),
    chain: dict[float, PicksTwin | None] | None = None,
    trades: bool = False,
) -> _Measured:
    """Each of ``lists`` measured as asked (its Claude checks read fresh when
    ``include_checks``), and with ``twins``, its score-only twin measured as market buys
    at the first open; each one whose period is over and whose prices are final kept for
    good as its outcome (:func:`ready_to_freeze`), so it is never measured, or loaded
    whole, for this again, except the lists in ``kept``, whose own outcome is kept
    already. A list without a twin is kept as having none. A list saved before twins
    were kept has its twin built carrying over its routine's previous twin
    (:func:`chained_twins`), from ``chain`` across batches. With ``trades``, each list's
    trades are written down for the estimated taxes (:func:`list_trades`) and kept too.

    Raises:
        DataFetchError: If nothing at all can be priced.
        SQLAlchemyError: If the checks cannot be read.
    """
    checks = await _claude_checks(session, user_id, lists, include_checks)
    found_twins = chained_twins(lists, chain) if twins else {}
    extra = _check_buys(checks) + [
        h.symbol for twin in found_twins.values() if twin is not None for h in twin.holdings
    ]
    closes, bars = await _closes(lists, benchmark, extra)
    today = market_today()
    found = _Measured()
    for picks in lists:
        assert picks.id is not None, "stored picks have an ID"
        list_scope = scope_of(picks.id, scope, other)
        performance, gains = _measure(
            picks, closes, benchmark, today, bars, cash, list_scope, checks
        )
        outcome = Outcome(performance, gains, picks.context.horizon_weeks)
        found.outcomes[picks.id] = outcome
        ready = ready_to_freeze(picks, outcome, closes, cash is not None)
        if picks.id not in kept and ready:
            key = variant_key(benchmark, list_scope, include_checks)
            await _keep(session, user_id, picks.id, key, frozen(outcome))
        if trades:
            # The trades are the plan's own, whatever the checks advised later, so they are
            # the same whichever way the list was first measured.
            plan = (
                performance
                if checks is None
                else _measure(picks, closes, benchmark, today, bars, cash, list_scope, None)[0]
            )
            made = list_trades(picks, plan)
            found.trades[picks.id] = made
            if ready:
                kept_trades = ABSENT if made is None else made.model_dump(mode="json")
                await _keep(session, user_id, picks.id, TRADES_KEY, kept_trades)
        if not twins:
            continue
        twin = found_twins[picks.id]
        if twin is None:
            found.twins[picks.id] = None
            # Nothing at all is kept before the period is over.
            if performance.ended:
                await _keep(session, user_id, picks.id, twin_key(benchmark), ABSENT)
            continue
        as_bought = twin_list(picks, twin)
        twin_performance, twin_gains = measure(
            as_bought, closes, benchmark, today, bars, cash, "picks"
        )
        twin_outcome = Outcome(
            twin_performance.model_copy(
                update={"turnover": twin.turnover, "spread_cost": twin.spread_cost}
            ),
            twin_gains,
            picks.context.horizon_weeks,
        )
        found.twins[picks.id] = twin_outcome
        if ready_to_freeze(as_bought, twin_outcome, closes, cash is not None):
            await _keep(session, user_id, picks.id, twin_key(benchmark), frozen(twin_outcome))
    return found


async def _loaded(session: AsyncSession, user_id: str, ids: Sequence[UUID]) -> list[PicksResponse]:
    """The account's lists in ``ids`` in full, in order, leaving out unknown ones."""
    found = [await get_picks(session, user_id, picks_id) for picks_id in ids]
    return [picks for picks in found if picks is not None]


@router.get(
    "/performance",
    response_model=SavedPicksList,
    summary="Your saved lists of picks, each with how it has done",
)
async def read_saved_picks(
    session: Session,
    user: CurrentUser,
    benchmark: Benchmark = "SPY",
    limit: Annotated[int, Query(ge=1, le=MAX_TRACKED_LISTS)] = MAX_TRACKED_LISTS,
    scope: Scope = "portfolio",
    other_scope: OtherScope = None,
    include_checks: IncludeChecks = False,
) -> SavedPicksList:
    """Return your stored lists of picks, newest first, each with its gain or loss since it
    was made and the benchmark's over the same days.

    Each pick is bought when its order would have filled on the day's prices, at that
    price, and an order that never fills leaves its money in cash; a list from before
    orders were given is measured from the last close before it was made. In a rebuild,
    what was already held, kept or sold, counts from that close too. Each is held in
    Claude's weights without rebalancing, until its holding period ends; after that its
    record stays as it was then, and is kept, so it is read rather than measured again.
    The benchmark's money goes in when the list's does.
    ``scope`` ``picks`` counts only what Claude said to hold, leaving a rebuild's sales out;
    the lists in ``other_scope`` are measured the other way. With ``include_checks``,
    each is adjusted by its Claude checks' advice, as ``/{id}/performance`` does.
    Prices come from your keys, as on the Portfolio page, and from your stored price
    history. When nothing can be priced the lists are still returned,
    without returns, and ``notice`` says why. Returns 503 when the database is unavailable.
    """
    other = set(other_scope or [])
    try:
        summaries = await saved_summaries(session, user.id, limit)
        outcomes = await _frozen(
            session,
            user.id,
            {s.id: _key(benchmark, s.id, scope, other, include_checks) for s, _, _ in summaries},
        )
        lists = await _loaded(
            session, user.id, [s.id for s, _, _ in summaries if s.id not in outcomes]
        )
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    notice = None
    today = market_today()
    if lists:
        # Treasury bills only when a list may be kept for good, whose ratios use them.
        cash = (
            await _bill_returns(min(start_day(p.generated_at) for p in lists))
            if any(today > ends_on(p) for p in lists)
            else None
        )
        try:
            measured = await _measured(
                session, user.id, lists, benchmark, scope, other, include_checks, cash
            )
            outcomes.update(measured.outcomes)
        except SQLAlchemyError as exc:
            raise _database_error(exc) from exc
        except DataFetchError as exc:
            logger.info("Saved picks could not be priced: %s", exc)
            notice = (
                f"The picks could not be priced just now, so their returns are missing: {exc} "
                "A key that prices them, added in Settings, fills them in."
            )
    whole = {picks.id: picks for picks in lists}
    items = []
    for summary, weeks, recurring in summaries:
        found = outcomes.get(summary.id)
        picks = whole.get(summary.id)
        if found is not None:
            last, rebuild = found.performance.ends_on, found.performance.rebuild
        elif picks is not None:
            last, rebuild = ends_on(picks), picks.context.rebuild
        else:
            continue  # deleted meanwhile
        performance = None if found is None else found.performance
        items.append(
            SavedPicks(
                **summary.model_dump(),
                ends_on=last,
                ended=today > last,
                total_return=None if performance is None else performance.total_return,
                benchmark_return=None if performance is None else performance.benchmark_return,
                excess_return=None if performance is None else performance.excess_return,
                rebuild=rebuild,
                scope=scope_of(summary.id, scope, other),
                horizon_weeks=weeks,
                recurring=recurring,
            )
        )
    return SavedPicksList(
        benchmark=benchmark,
        benchmark_name=BENCHMARK_NAMES[benchmark],
        scope=scope,
        items=items,
        notice=notice,
        include_checks=include_checks,
    )


@router.get(
    "/{picks_id}/performance",
    response_model=PicksPerformance,
    summary="How a stored list of picks has done",
)
async def read_picks_performance(
    picks_id: UUID,
    session: Session,
    user: CurrentUser,
    benchmark: Benchmark = "SPY",
    scope: Scope = "portfolio",
    through_next_open: Annotated[
        bool,
        Query(
            description="Also count the move from the holding period's last close to the "
            "next session's open, for everything still held then (a holding the next "
            "rebuild sells is sold at market at that open), and the benchmark's. Echoed in "
            "the answer; until that open has happened, the list is measured to the last "
            "close and ``notice`` says so. Off by default."
        ),
    ] = False,
    include_checks: IncludeChecks = False,
) -> PicksPerformance:
    """Return each pick's gain or loss since the list was made, the list's, and the
    benchmark's, with a point for each trading day, measured as for ``/performance``
    until the holding period ends, or with ``through_next_open`` to the open after it.
    The answer also says what the buy orders gained or cost against market buys at the
    first open, how much money they left in cash and for how long, and how each limit
    went, for the next list's handoff. With ``include_checks``, the plan is adjusted by
    every Claude check's advice, read fresh, with each check's buy as its own row and its
    sales and fills in ``check_marks``. Once the period is over and its prices are final,
    the answer is kept and read back from then on (without ``through_next_open``).
    Without ``include_checks`` or ``through_next_open``, ``twin`` carries what
    ``/{picks_id}/twin`` answers, measured with the list, so the list is loaded and priced
    once; it is null when a kept list's twin has not been kept yet.

    Returns 404 for unknown IDs and other accounts' picks, 403 without a key that prices
    them, 502 when they cannot be priced, and 503 when the database is unavailable.
    """
    with_twin = not through_next_open and not include_checks
    try:
        if not through_next_open:
            kept = await _frozen(
                session, user.id, {picks_id: variant_key(benchmark, scope, include_checks)}
            )
            if picks_id in kept:
                if not with_twin:
                    return kept[picks_id].performance
                return await _with_kept_twin(session, user.id, picks_id, benchmark, kept[picks_id])
        picks = await get_picks(session, user.id, picks_id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if picks is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"No picks with ID {picks_id}."
        )
    cash = await _bill_returns(start_day(picks.generated_at))
    try:
        if not through_next_open:
            measured = await _measured(
                session, user.id, [picks], benchmark, scope, (), include_checks, cash, with_twin
            )
            own = measured.outcomes[picks_id]
            if not with_twin:
                return own.performance
            twin = _twin_versus(own, measured.twins.get(picks_id))
            return own.performance.model_copy(update={"twin": twin})
        checks = await _claude_checks(session, user.id, [picks], include_checks)
        closes, bars = await _closes([picks], benchmark, _check_buys(checks))
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    except DataFetchError as exc:
        raise upstream_error(exc) from exc
    return _measure(
        picks, closes, benchmark, market_today(), bars, cash, scope, checks, through_next_open
    )[0]


@router.get(
    "/{picks_id}/twin",
    response_model=PicksTwinPerformance,
    summary="How a stored list's score-only twin has done",
)
async def read_picks_twin(
    picks_id: UUID,
    session: Session,
    user: CurrentUser,
    benchmark: Benchmark = "SPY",
    scope: Scope = "portfolio",
) -> PicksTwinPerformance:
    """Return the list's score-only twin, measured as the track record measures it
    (bought at market at the first open, held to the period's end, against the same
    benchmark), beside the list's own return in ``scope`` and the difference. Once the
    period is over and its prices are final, both are kept and read back from then on; a
    list saved before twins were kept, first measured in the record, carries over its
    routine's previous twin. Never shown to Claude.

    Returns 404 for unknown IDs and other accounts' picks, 403 without a key that prices
    them, 502 when they cannot be priced, and 503 when the database is unavailable.
    """
    try:
        twins = await stored_outcomes(session, user.id, {picks_id: twin_key(benchmark)})
        own = await _frozen(session, user.id, {picks_id: variant_key(benchmark, scope, False)})
        if picks_id in twins and picks_id in own:
            if is_absent(twins[picks_id]):
                return PicksTwinPerformance()
            if (kept := thawed(twins[picks_id])) is not None:
                return _twin_versus(own[picks_id], kept)
        picks = await get_picks(session, user.id, picks_id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if picks is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"No picks with ID {picks_id}."
        )
    cash = await _bill_returns(start_day(picks.generated_at))
    try:
        measured = await _measured(
            session, user.id, [picks], benchmark, scope, (), False, cash, twins=True
        )
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    except DataFetchError as exc:
        raise upstream_error(exc) from exc
    return _twin_versus(measured.outcomes[picks_id], measured.twins.get(picks_id))


async def _with_kept_twin(
    session: AsyncSession, user_id: str, picks_id: UUID, benchmark: PicksBenchmark, own: Outcome
) -> PicksPerformance:
    """A kept list's performance with its kept twin, as ``/{picks_id}/twin`` reads it,
    without loading the list; ``twin`` stays null while the twin is not kept yet."""
    twins = await stored_outcomes(session, user_id, {picks_id: twin_key(benchmark)})
    if picks_id not in twins:
        return own.performance
    if is_absent(twins[picks_id]):
        twin = PicksTwinPerformance()
    elif (kept := thawed(twins[picks_id])) is not None:
        twin = _twin_versus(own, kept)
    else:
        return own.performance
    return own.performance.model_copy(update={"twin": twin})


def _twin_versus(own: Outcome, twin: Outcome | None) -> PicksTwinPerformance:
    """The twin's measured performance beside the list's own return, and the difference."""
    if twin is None:
        return PicksTwinPerformance()
    mine = own.performance.total_return
    theirs = twin.performance.total_return
    return PicksTwinPerformance(
        performance=twin.performance,
        claude_return=mine,
        versus=None if mine is None or theirs is None else round(mine - theirs, 6),
    )


async def list_scorecard(
    session: AsyncSession, user_id: str, picks: PicksResponse
) -> PicksScorecard:
    """PyQxel's scorecard of the routine ``picks`` belongs to, up to it: the last
    :data:`SCORECARD_LISTS` recurring lists of its holding period whose periods are over,
    each against SPY counting the whole portfolio, read from their kept outcomes and
    trades (measured and kept the first time, as the record does), with the names they
    sold and bought priced four weeks on. The trades' follow-up is left out when those
    cannot be priced.

    Raises:
        DataFetchError: If the lists cannot be priced at all.
        SQLAlchemyError: If the database cannot be read.
    """
    made = dict(
        await record_lists(session, user_id, picks.context.horizon_weeks, recurring_only=True)
    )
    until = made.get(picks.id) if picks.id is not None else None
    until = until or picks.generated_at
    # A list still running counts for nothing yet and is never kept, so it would be loaded
    # whole on every view: leave out those whose period cannot be over (it ends at most a
    # weekend before as many weeks pass).
    weeks = picks.context.horizon_weeks or 0.0
    over_by = datetime.now(timezone.utc) - timedelta(weeks=weeks) + timedelta(days=3)
    ids = sorted(
        (i for i, when in made.items() if when <= until and when <= over_by),
        key=lambda i: (made[i], str(i)),
    )[-SCORECARD_LISTS:]
    if not ids:
        return PicksScorecard()
    lists = await _record_outcomes(
        session, user_id, {i: made[i] for i in ids}, HANDOFF_BENCHMARK, "portfolio", set(), False
    )
    pairs = [
        (outcome.performance, trades)
        for outcome, trades in zip(lists.outcomes, lists.trades, strict=True)
    ]
    symbols = sorted(
        {
            symbol
            for _, trades in pairs
            if trades is not None
            for side in follow_symbols(trades)
            for symbol in side
        }
    )
    starts = [p.start for p, _ in pairs if p.start is not None]
    closes = None
    if symbols and starts:
        try:
            panel = await fetch_close_panel(
                symbols, history_period(min(starts), market_today()), "1d", tolerate_failures=True
            )
            closes = panel.closes
        except DataFetchError as exc:
            logger.info("The scorecard's trades could not be priced: %s", exc)
    return scorecard(pairs, closes)


@router.get(
    "/{picks_id}/scorecard",
    response_model=PicksScorecard,
    summary="PyQxel's scorecard of a routine's recent lists, for the handoff",
)
async def read_picks_scorecard(
    picks_id: UUID, session: Session, user: CurrentUser
) -> PicksScorecard:
    """Return PyQxel's scorecard of the routine the list belongs to, up to that list: its
    last 13 recurring lists of the same holding period whose periods are over, against the
    S&P 500 with a noise band, their planned turnover, how often their picks ended outside
    Claude's upside and downside, and how the names sold did against those bought over the
    next four weeks. The web adds its text to the handoff, as scheduled picks do on the
    server. Never the twin.

    Returns 404 for unknown IDs and other accounts' picks, 403 without a key that prices
    them, 502 when they cannot be priced, and 503 when the database is unavailable.
    """
    try:
        picks = await get_picks(session, user.id, picks_id)
        if picks is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"No picks with ID {picks_id}."
            )
        return await list_scorecard(session, user.id, picks)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    except DataFetchError as exc:
        raise upstream_error(exc) from exc


async def _bill_returns(oldest: date) -> pd.Series | None:
    """Each day's return on 4-week Treasury bills since ``oldest``, from the Treasury with
    no key, for the Sharpe and Sortino ratios; ``None`` when it cannot be had, when cash
    counts as earning nothing (and nothing measured is kept for good)."""
    try:
        return await fetch_bill_returns(oldest)
    except DataFetchError as exc:
        logger.info("Treasury bill rates are unavailable for the picks' ratios: %s", exc)
        return None


@dataclass
class _RecordLists:
    """The lists of a record, oldest first, each measured, with its twin's outcome where
    it has one, and the Treasury bills' daily returns since the oldest."""

    outcomes: list[Outcome]
    twins: list[Outcome | None]
    cash: pd.Series | None
    trades: list[ListTrades | None] = field(default_factory=list)


async def _record_outcomes(
    session: AsyncSession,
    user_id: str,
    made: Mapping[UUID, datetime],
    benchmark: PicksBenchmark,
    scope: PicksScope,
    other: Collection[UUID],
    include_checks: bool,
) -> _RecordLists:
    """The lists in ``made`` (each with when it was made), oldest first, each measured
    as asked, and its score-only twin: their kept outcomes where they have them, else
    the list loaded whole and measured, at most :data:`MAX_TRACKED_LISTS` at a time.

    Raises:
        DataFetchError: If a group of lists cannot be priced at all.
        SQLAlchemyError: If the database cannot be read.
    """
    ids = sorted(made, key=lambda picks_id: (made[picks_id], str(picks_id)))
    if not ids:
        return _RecordLists([], [], None)
    cash = await _bill_returns(min(start_day(when) for when in made.values()))
    outcomes = await _frozen(
        session,
        user_id,
        {picks_id: _key(benchmark, picks_id, scope, other, include_checks) for picks_id in ids},
    )
    twins: dict[UUID, Outcome | None] = {}
    for picks_id, value in (
        await stored_outcomes(session, user_id, {i: twin_key(benchmark) for i in ids})
    ).items():
        if is_absent(value):
            twins[picks_id] = None
        elif (twin := thawed(value)) is not None:
            twins[picks_id] = twin
    trades: dict[UUID, ListTrades | None] = {}
    for picks_id, value in (
        await stored_outcomes(session, user_id, {i: TRADES_KEY for i in ids})
    ).items():
        trades[picks_id] = None if is_absent(value) else ListTrades.model_validate(value)
    rest = [i for i in ids if i not in outcomes or i not in twins or i not in trades]
    chain: dict[float, PicksTwin | None] = {}
    for at in range(0, len(rest), MAX_TRACKED_LISTS):
        lists = await _loaded(session, user_id, rest[at : at + MAX_TRACKED_LISTS])
        if lists:
            measured = await _measured(
                session,
                user_id,
                lists,
                benchmark,
                scope,
                other,
                include_checks,
                cash,
                twins=True,
                kept=set(outcomes),
                chain=chain,
                trades=True,
            )
            outcomes.update({k: v for k, v in measured.outcomes.items() if k not in outcomes})
            twins.update(measured.twins)
            trades.update(measured.trades)
    kept = [picks_id for picks_id in ids if picks_id in outcomes]
    return _RecordLists(
        [outcomes[picks_id] for picks_id in kept],
        [twins.get(picks_id) for picks_id in kept],
        cash,
        [trades.get(picks_id) for picks_id in kept],
    )


def _record_of(
    lists: _RecordLists,
    benchmark: PicksBenchmark,
    scope: PicksScope,
    include_checks: bool,
) -> PicksRecord:
    """The lists as one record (:func:`record`), with their twins beside them
    (:func:`twin_record`)."""
    pairs = [
        ((own.performance, own.gains), (twin.performance, twin.gains))
        for own, twin in zip(lists.outcomes, lists.twins, strict=True)
        if twin is not None
    ]
    turnovers = [twin.performance.turnover for twin in lists.twins if twin is not None]
    found = record(
        [(outcome.performance, outcome.gains) for outcome in lists.outcomes],
        benchmark,
        lists.cash,
        scope,
        [outcome.horizon_weeks or 0.0 for outcome in lists.outcomes],
    )
    taxes = estimated_taxes([made for made in lists.trades if made is not None])
    return found.model_copy(
        update={
            "include_checks": include_checks,
            "twin": twin_record(pairs, benchmark, lists.cash, turnovers),
            "after_tax_return": taxes.after_tax(found.total_return),
            "tax_notice": tax_notice(taxes, include_checks),
        }
    )


async def _with_ai_cost(
    session: AsyncSession, user_id: str, found: PicksRecord, lists: _RecordLists
) -> PicksRecord:
    """``found`` with what Claude cost on the Anthropic key for its lists: all of it for a
    list made in the app; for one made outside it, only the articles read while its prompt
    was gathered, nothing when they too were written up outside it (Claude's own work there
    is paid by a Claude plan, and the answer says so); read from each list's stored usage
    alone."""
    ids = [outcome.performance.id for outcome in lists.outcomes]
    rows = await list_costs(session, user_id, ids)
    costs = []
    for picks_id in ids:
        if picks_id not in rows:
            continue
        model, dollars, value, amount, weeks, rebuild, articles_outside = rows[picks_id]
        outside = model == PASTED_MODEL or model.endswith(OUTSIDE_SUFFIX)
        costs.append(
            ListCost(
                dollars=dollars,
                money=value if rebuild and value else amount,
                horizon_weeks=weeks,
                outside=outside,
                articles_outside=outside and articles_outside,
            )
        )
    return found.model_copy(update={"ai_cost": ai_cost(costs)})


async def _with_alpha(found: PicksRecord, lists: _RecordLists) -> PicksRecord:
    """``found`` with the record's factor-adjusted alpha, once it has about six months of
    trading days: over Ken French's factors where the server uses them, else ones
    estimated from ETFs on your keys, which ``notice`` names. Left out when factor data
    cannot be had."""
    if found.skill is None or found.picks is None or found.picks.trading_days < FACTOR_DAYS:
        return found
    try:
        factors = await fetch_factors(ALPHA_FACTORS)
    except DataFetchError as exc:
        logger.info("No factors for the picks' record: %s", exc)
        return found
    own, _ = record_returns([(o.performance, o.gains) for o in lists.outcomes])
    alpha = await asyncio.to_thread(factor_alpha, own, factors, factor_notice(factors))
    return found.model_copy(update={"skill": found.skill.model_copy(update={"alpha": alpha})})


@router.post(
    "/record",
    response_model=PicksRecord,
    summary="Several stored lists of picks measured as one record",
)
async def read_picks_record(
    session: Session, user: CurrentUser, body: Annotated[PicksRecordRequest, Body()]
) -> PicksRecord:
    """Measure the chosen lists together: how many beat the benchmark, their average
    return beyond it and how much that varied, and the risk of running them side by side
    (each an equal share on the days it is held, so weekly lists chain into one record and
    lists that overlap are blended): drawdown, and with about a month of trading days or
    more, volatility, Sharpe and Sortino ratios over Treasury bills, beta, alpha, and the
    information ratio. Each list is measured as ``/{id}/performance`` measures it, to its
    period's last close (``through_next_open`` must stay false), with what its buy orders
    gained or cost against market buys summed, and each list's beside it. With
    ``include_checks``, each list is adjusted by its Claude checks, as there. A list whose
    period is over is read from its kept outcome.

    Returns 422 with ``through_next_open`` true, 404 when a list is unknown or another
    account's, 403 without a key that prices them, 502 when they cannot be priced, and
    503 when the database is unavailable.
    """
    ids = list(dict.fromkeys(body.ids))
    other = set(body.other_scope)
    try:
        made = await made_at(session, user.id, ids)
        missing = [str(picks_id) for picks_id in ids if picks_id not in made]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"No picks with ID {missing[0]}."
            )
        lists = await _record_outcomes(
            session, user.id, made, body.benchmark, body.scope, other, body.include_checks
        )
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    except DataFetchError as exc:
        raise upstream_error(exc) from exc
    measured = await _with_alpha(
        _record_of(lists, body.benchmark, body.scope, body.include_checks), lists
    )
    try:
        return await _with_ai_cost(session, user.id, measured, lists)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.get(
    "/track-record",
    response_model=PicksRecord,
    summary="Every stored list of one holding period measured as one record, over years",
)
async def read_track_record(
    session: Session,
    user: CurrentUser,
    benchmark: Benchmark = "SPY",
    scope: Scope = "portfolio",
    include_checks: IncludeChecks = False,
    horizon_weeks: Annotated[
        float | None,
        Query(
            gt=0,
            description="Only lists held this many weeks (1 for weekly lists); every list "
            "when left out.",
        ),
    ] = None,
    since: Annotated[
        date | None,
        Query(description="Only lists made on or after this day (New York time)."),
    ] = None,
    recurring_only: Annotated[
        bool,
        Query(
            description="Only lists made as part of a routine (new picks each period), as "
            "a schedule or a weekly rebuild by hand makes them."
        ),
    ] = False,
) -> PicksRecord:
    """Measure every stored list that matches, oldest first, as one record, with no limit
    on how many: the same figures as ``/record`` (which measures up to 20 chosen lists).
    Each list whose holding period is over is read from its kept outcome, measured once
    and kept the first time; only lists still running are measured afresh, so a record
    of years reads little. ``first_made`` says when the oldest list counted was made.
    With no list matching, the record is empty.

    Returns 403 without a key that prices the lists, 502 when they cannot be priced, and
    503 when the database is unavailable.
    """
    start = None if since is None else datetime.combine(since, datetime.min.time(), MARKET_TIME)
    try:
        found = await record_lists(session, user.id, horizon_weeks, start, recurring_only)
        made = dict(found)
        lists = await _record_outcomes(
            session, user.id, made, benchmark, scope, set(), include_checks
        )
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    except DataFetchError as exc:
        raise upstream_error(exc) from exc
    measured = await _with_alpha(_record_of(lists, benchmark, scope, include_checks), lists)
    try:
        measured = await _with_ai_cost(session, user.id, measured, lists)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    return measured.model_copy(update={"first_made": min(made.values()) if made else None})


@router.post(
    "/prompt",
    response_model=PicksPromptExport,
    summary="The picks prompt, to paste into Claude outside the app",
)
async def export_picks_prompt(
    user: CurrentUser,
    request: Annotated[PicksRequest, Body()] = PicksRequest(),
) -> PicksPromptExport:
    """Return exactly what a list of picks would send Claude, as one Markdown document.

    No Anthropic key is needed and nothing counts against your AI limits. The app makes no
    web search: with ``web_search``, the prompt tells Claude to search the web itself and
    name its sources, and without it, to keep to the data given. Paste ``prompt`` into
    Claude, then send its answer to ``/picks/import`` with the ``context`` returned here.
    Fails as ``/picks`` does when there is nothing to pick from. A prompt longer than
    Claude reads at once is trimmed to fit, least likely first, and says what it left out;
    ``prompt_tokens`` gives its size, counted free with Anthropic's token counting when the
    request carries an Anthropic key, else estimated.
    """
    return await make_picks_prompt(user.id, request)


async def make_picks_prompt(user_id: str, request: PicksRequest) -> PicksPromptExport:
    """The prompt for Claude outside the app, for ``request``: the same prompt a list made
    in the app sends, from the same data, gathered within :data:`RUN_LIMIT`. A request
    and a run made in the background both make it here (:func:`picks_prompt` is the
    prompt's text alone). It holds no database session while it gathers, so hours of
    waiting in the background cannot outlast one.

    With ``outside_articles``, the same articles are chosen but none is read on the key:
    the export carries their prompts, one per batch, for Claude outside the app, and its
    prompt holds headlines and summaries until ``/picks/articles/import`` completes it."""
    # What reading the articles costs on the key is kept with the list once it is
    # imported, as a list made in the app keeps it.
    outside = request.outside_articles
    unattended = UNATTENDED.get()
    try:
        with (
            metered(UsageMeter()) as usage,
            articles_left_unread(outside, unattended) as wanted,
        ):
            context = await picks_context(user_id, request)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    articles = await outside_articles(wanted, unattended) if outside else None
    return await _picks_export(
        context,
        request,
        outside_usage() if outside else usage.summary(),
        articles,
    )


def outside_usage(effort: OutsideEffort | None = None) -> PicksUsage:
    """The usage of a prompt whose articles are written up in Claude outside the app:
    nothing on the Anthropic key, and that said, so the record counts it as nothing."""
    return PicksUsage(
        models=[],
        dollars=0.0,
        articles_outside=True,
        articles_effort=effort,
    )


async def _picks_export(
    context: PicksContext,
    request: PicksRequest,
    usage: PicksUsage | None,
    articles: OutsideArticles | None = None,
) -> PicksPromptExport:
    """``context`` fitted to what Claude outside the app reads at once, as the prompt to
    paste, with the data it holds."""
    fitted = await fit_picks(context, request, current_provider_keys().anthropic, outside=True)
    context = fitted.context
    return PicksPromptExport(
        prompt=render_prompt(
            PICKS_SYSTEM_PROMPT, picks_messages(context), PicksAnswer, request.web_search
        ),
        prompt_tokens=fitted.tokens,
        tokens_counted=fitted.counted,
        filename=f"pyqxel-claudes-picks-{context.horizon.replace(', ', '-').replace(' ', '-')}"
        "-prompt.md",
        context=context,
        usage=usage,
        outside_articles=articles,
    )


@router.post(
    "/articles/check",
    response_model=ArticleBatchCount,
    summary="Count the write-ups in Claude's answer to one batch of articles",
)
async def check_article_batch(
    user: CurrentUser, body: Annotated[ArticleBatchCheck, Body()]
) -> ArticleBatchCount:
    """Count what Claude's pasted answer to one article batch gave, before the main prompt
    is built: write-ups for the links the batch listed (``groups``, as the export gave
    them), up to each stock's count, against what it asked, the stocks left short, and how
    many sections named a link it did not list (left out). Nothing is stored or fetched."""
    return batch_count(body.groups, body.response)


@router.post(
    "/articles/import",
    response_model=PicksPromptExport,
    summary="Complete a picks prompt with the articles Claude wrote up outside the app",
)
async def import_article_write_ups(
    user: CurrentUser, session: Session, body: Annotated[PicksArticlesImport, Body()]
) -> PicksPromptExport:
    """Fill a prompt exported with ``outside_articles`` with the write-ups Claude made
    outside the app, and return it ready to paste, as ``/picks/prompt`` returns one.

    Send the answers, one per batch in any order, with the export's ``context`` and
    ``outside_articles.jobs``; or with ``background``, the prompt your latest background
    run made is completed, and kept so. Only links a batch listed are kept, each write-up
    is cut to the length the app keeps and made unable to close its tag, and an article
    with none keeps its headline and summary: a batch left out keeps its stocks' headlines
    only. Nothing is fetched. Only how many articles each publisher's site gave and refused
    is kept, with no account, so sites that nearly always refuse are left out of later
    batches. The prompt's ``usage`` counts nothing on the Anthropic key.

    Returns 404 with ``background`` when no background run made a prompt, 422 when the
    context or the jobs are missing, and 503 when the database is unavailable.
    """
    request, context, jobs = body.request, body.context, body.jobs
    stored_plan: OutsideArticles | None = None
    if body.background:
        try:
            stored = await background_export(session, user.id)
        except SQLAlchemyError as exc:
            raise _database_error(exc) from exc
        if stored is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No prompt was made in the background.",
            )
        request, prompt = stored
        exported = PicksPromptExport.model_validate(prompt)
        context = exported.context
        stored_plan = exported.outside_articles
        jobs = [] if stored_plan is None else stored_plan.jobs
    if context is None or not jobs:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="This prompt's articles were not left for Claude outside the app: get the "
            "prompt again with that choice.",
        )
    # A stored prompt keeps the batches it was shown with, so answers pasted for them still
    # match after a change to how batches are made. Choosing among hundreds of write-ups is
    # pure computation, kept off the event loop.
    plan = stored_plan if stored_plan is not None else articles_from_jobs(jobs)
    completed, articles = await asyncio.to_thread(
        with_write_ups, context, plan, body.answers, body.effort_used
    )
    await record_outcomes(await new_outcomes(plan, body.answers))
    made = await _picks_export(completed, request, outside_usage(body.effort_used), articles)
    if body.background:
        try:
            await keep_background_prompt(session, user.id, made.model_dump(mode="json"))
        except SQLAlchemyError as exc:
            raise _database_error(exc) from exc
    return made


@router.post(
    "/import",
    dependencies=[Depends(one_import)],
    response_model=PicksResponse,
    summary="Save picks Claude made outside the app",
)
async def import_picks(
    session: Session, user: CurrentUser, body: Annotated[PicksImport, Body()]
) -> PicksResponse:
    """Check Claude's answer to an exported prompt and store it as your latest picks.

    They are marked as pasted and never reused in place of new picks. Returns 422 when the
    answer does not match the picks' format or holds too few usable picks, and 503 when
    the database is unavailable.
    """
    try:
        report = await priced_report(parse_response(body.response, PicksReport), body.context)
    except (ExternalResponseError, TooFewPicksError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    response = await _response(
        user.id, body.context, report, pasted_model(report.written_by), body.usage
    )
    try:
        held = await holdings_fingerprint(
            session, user.id, body.request.holdings_portfolios, body.request.untaxed_portfolios
        )
        key = _request_key(body.request, await _universe(session, user.id), held)
        saved = await save_picks(
            session,
            user.id,
            key,
            response,
            PASTED_MODEL,
            outside_effort(body.effort_used, body.response) or PASTED_MODEL,
        )
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    await _after_saving(user.id, saved, body.request)
    return saved


@router.post(
    "/first-pass/estimate",
    response_model=FirstPassEstimate,
    summary="What weighing the whole screener would read and cost",
)
async def estimate_first_pass(
    session: Session, user: CurrentUser, request: Annotated[PicksRequest, Body()] = PicksRequest()
) -> FirstPassEstimate:
    """Say what ``whole_screener`` would do for ``request``, before it is started: how many
    securities the screener holds and could be picked, the parts the first pass reads them
    in, about how many tokens it reads and what that costs on your Anthropic key at the
    model's base prices, about how long it takes, and what its shortlist adds to the main
    pass. Built from the stored screener, so it costs nothing.

    Returns 503 when you have no screener yet or the database is unavailable.
    """
    try:
        universe = await _universe(session, user.id)
        if universe is None or universe.refreshed_at is None:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NO_SCREENER)
        plan = await first_pass_plan(session, user.id, universe, request)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    return await first_pass_estimate(plan, request)


@router.post(
    "/first-pass/prompt",
    response_model=FirstPassPromptExport,
    summary="The whole screener's first-pass prompts, to paste into Claude outside the app",
)
async def export_first_pass_prompts(
    session: Session, user: CurrentUser, request: Annotated[PicksRequest, Body()] = PicksRequest()
) -> FirstPassPromptExport:
    """Return the first pass over the whole screener as one prompt per part, each to paste
    into its own chat with Claude (Sonnet at High effort does well), and the
    answers to send, in order, to ``/picks/first-pass/import``. When every eligible
    security is already among the candidates, ``needed`` is false and there is nothing to
    paste: the main prompt weighs them all. No Anthropic key is needed.

    Returns 503 when you have no screener yet or the database is unavailable.
    """
    try:
        universe = await _universe(session, user.id)
        if universe is None or universe.refreshed_at is None:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NO_SCREENER)
        plan = await first_pass_plan(session, user.id, universe, request)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    return first_pass_prompts(plan)


def first_pass_prompts(plan: FirstPassPlan, name: str = "first-pass") -> FirstPassPromptExport:
    """``plan``'s parts as prompts to paste into Claude outside the app, each file named
    with ``name``."""
    parts = [
        FirstPassPart(
            number=context.part,
            of=context.parts,
            securities=context.part_securities,
            sectors=context.part_sectors,
            quota=context.quota,
            prompt=render_prompt(
                FIRST_PASS_SYSTEM_PROMPT,
                first_pass_messages(context, rows),
                FirstPassAnswer,
                False,
            ),
            filename=f"pyqxel-{name}-part-{context.part}-of-{context.parts}-prompt.md",
        )
        for context, rows in (plan.parts if plan.needed else [])
    ]
    return FirstPassPromptExport(parts=parts, eligible=plan.eligible, needed=plan.needed)


@router.post(
    "/first-pass/import",
    response_model=FirstPassResult,
    summary="Bring back the first pass Claude made outside the app",
)
async def import_first_pass(
    session: Session, user: CurrentUser, body: Annotated[FirstPassImport, Body()]
) -> FirstPassResult:
    """Check Claude's answers to the first-pass prompts, one per part in order, and return
    the shortlist they make, with the effort noted. Send it as ``first_pass`` with
    ``whole_screener`` to ``/picks/prompt`` for the main prompt, and with the main answer
    to ``/picks/import``. Nothing is stored. A ticker an answer names that its part did
    not hold is left out and listed in ``dropped``.

    Returns 422 when an answer does not match the format or the count of answers is not
    the count of parts (the screener changed since the prompts were made: get them again),
    and 503 when you have no screener yet or the database is unavailable.
    """
    try:
        universe = await _universe(session, user.id)
        if universe is None or universe.refreshed_at is None:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NO_SCREENER)
        plan = await first_pass_plan(session, user.id, universe, body.request)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    return pasted_first_pass(plan, body.responses, body.effort_used)


def pasted_first_pass(
    plan: FirstPassPlan, responses: Sequence[str], effort_used: str | None
) -> FirstPassResult:
    """The shortlist Claude's pasted ``responses`` make, one per part of ``plan``.

    Raises:
        HTTPException: 422 when the count of answers is not the count of parts, an answer
            does not match the format, or the answers name nothing from their parts.
    """
    if len(responses) != len(plan.parts):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"The first pass has {len(plan.parts)} parts now, and "
            f"{len(responses)} answers were pasted. Your screener may have changed "
            "since the prompts were made: get them again.",
        )
    answers = []
    for number, response in enumerate(responses, start=1):
        try:
            answers.append(parse_response(response, FirstPassAnswer))
        except ExternalResponseError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Part {number}'s answer: {exc}",
            ) from exc
    named = next((answer.written_by for answer in answers if answer.written_by), None)
    effort = outside_effort(effort_used, responses[-1])
    result = first_pass_result(plan, answers, pasted_model(named), effort, outside=True)
    if not result.shortlist:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The answers named no security from their parts of the screener.",
        )
    return result


@router.get("/{picks_id}", response_model=PicksResponse, summary="A stored list of picks in full")
async def read_picks(picks_id: UUID, session: Session, user: CurrentUser) -> PicksResponse:
    """Return one of your stored lists of picks with the data it was made from.

    Returns 404 for unknown IDs and other accounts' picks, and 503 when the database is
    unavailable.
    """
    try:
        picks = await get_picks(session, user.id, picks_id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if picks is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"No picks with ID {picks_id}."
        )
    return picks.model_copy(update={"cached": True})


@router.delete(
    "/{picks_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a stored list of picks"
)
async def remove_picks(picks_id: UUID, session: Session, user: CurrentUser) -> Response:
    """Delete one of your stored lists of picks.

    Returns 404 for unknown IDs and other accounts' picks, and 503 when the database is
    unavailable.
    """
    try:
        deleted = await delete_picks(session, user.id, picks_id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"No picks with ID {picks_id}."
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


HANDOFF_BENCHMARK: PicksBenchmark = "SPY"
"""The benchmark the previous list is measured against for its order review, which does
not depend on it."""


async def _previous_list(user_id: str, weeks: float) -> PicksResponse | None:
    """``user_id``'s newest stored list held for ``weeks``, among the newest
    ``MAX_TRACKED_LISTS``, or ``None``. Only that list is read whole: the others' periods
    come from :func:`recent_horizons`. With no period to go by (no lists, or one stored
    without it), the lists are read whole and compared, as before.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: When the database cannot be read.
    """

    def matches(horizon: float) -> bool:
        return abs(horizon - weeks) < 0.01

    async with get_sessionmaker()() as session:
        horizons = await recent_horizons(session, user_id, MAX_TRACKED_LISTS)
        found = next(
            (
                picks_id
                for picks_id, horizon in horizons
                if horizon is not None and matches(horizon)
            ),
            None,
        )
        if found is not None:
            return await get_picks(session, user_id, found)
        if horizons and all(horizon is not None for _, horizon in horizons):
            return None
        lists = await recent_picks(session, user_id, MAX_TRACKED_LISTS)
    return next((picks for picks in lists if matches(picks.context.horizon_weeks)), None)


async def with_scheduled_handoff(
    user_id: str, request: PicksRequest, now: datetime | None = None
) -> PicksRequest:
    """``request`` with the previous list's handoff in its additional context, as a person
    adds it in the app with "Use in my next picks": the newest stored list for the same
    holding period, once that period has ended, its note and, for a recurring list, how
    its limit buys went, as its performance replay says (priced on the keys set for the
    task), with its checks and PyQxel's scorecard of the routine (:func:`list_scorecard`).
    The block replaces any older handoff the stored request holds, so each week's
    list hands on to the next. ``request`` comes back unchanged when there is no such list,
    its period is still running, or it left nothing to hand on.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: When the database cannot be read.
    """
    now = now or datetime.now(timezone.utc)
    previous = await _previous_list(user_id, request.profile.horizon.total_weeks)
    if previous is None or not period_over(previous, now):
        return request
    orders: str | None = None
    if previous.context.profile.recurring:
        try:
            closes, bars = await _closes([previous], HANDOFF_BENCHMARK)
            orders = track(previous, closes, HANDOFF_BENCHMARK, market_today(), bars).order_review
        except DataFetchError as exc:
            logger.info("The previous list's limit buys could not be replayed: %s", exc)
    card: PicksScorecard | None = None
    async with get_sessionmaker()() as session:
        checks = await checks_of(session, user_id, previous.id) if previous.id else []
        if previous.context.profile.recurring:
            try:
                card = await list_scorecard(session, user_id, previous)
            except DataFetchError as exc:
                logger.info("The previous list's scorecard could not be measured: %s", exc)
    text = handoff_with_orders(
        previous.report.handoff, orders, checks_text(checks), scorecard_text(card)
    )
    if text is None:
        return request
    gap = gap_note(previous.generated_at, previous.context.horizon_weeks, now)
    block = handoff_block(f"{gap}\n\n{text}" if gap else text, previous.generated_at)
    return request.model_copy(
        update={"extra_context": with_handoff(request.extra_context, block, MAX_EXTRA_CONTEXT)}
    )


def without_first_pass(request: PicksRequest) -> PicksRequest:
    """``request`` as a schedule runs it: without the paid first pass over the whole
    screener, even when the stored request asks for it. The score leaders lens gives the
    table the screener's best-scored stocks at no cost instead; a list asked for by hand,
    in the app, in the background, or outside it, keeps the first pass when it asks."""
    if not request.whole_screener and request.first_pass is None:
        return request
    return request.model_copy(update={"whole_screener": False, "first_pass": None})


async def make_scheduled_picks(
    user_id: str, request: PicksRequest, api_key: SecretStr, handoff: bool = True
) -> PicksResponse:
    """Make and store a list of picks for ``request`` with no browser open, as a schedule
    does, on the keys already set for the task (:func:`use_provider_keys`), with the
    previous list's handoff worked in (:func:`with_scheduled_handoff`) unless ``handoff``
    is false, as for a list asked for in the app, whose request carries its own; return
    them.

    Raises:
        HTTPException: When there is no screener to pick from (as the route would answer).
        AnalysisError: When Claude's answer cannot be used.
        sqlalchemy.exc.SQLAlchemyError: When the database cannot be read.
    """
    if handoff:
        request = await with_scheduled_handoff(user_id, request)
    async with get_sessionmaker()() as session:
        key = _request_key(request, await _universe(session, user_id))
    usage = UsageMeter()
    with metered(usage):
        # Gathered with no session held open (:func:`picks_context`).
        context = await picks_context(user_id, request, api_key)
        context = (await fit_picks(context, request, api_key)).context
        prepared = PreparedPicks(
            user_id=user_id, request=request, key=key, context=context, api_key=api_key, usage=usage
        )
        async with anthropic_client(api_key) as client:
            if request.web_search:
                async with search_timer():
                    context = await add_web_research(
                        context,
                        picks_research_task(context),
                        client=client,
                        searches=get_settings().picks_web_searches,
                    )
            async with writing_timer("picks", request.whole_screener):
                report, model = await write_picks(context, client=client)
    return await _finish(prepared, context, Written(output=report, model=model))
