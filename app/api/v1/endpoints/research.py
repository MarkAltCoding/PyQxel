"""AI research routes: Claude-written investment theses and risk summaries.

Reports are grounded in price statistics, factor exposures, a GARCH volatility forecast,
peer percentiles from the screener and, where available, financial statements and filings
from SEC EDGAR, recent company news, analyst ratings, earnings, insider trading, key
metrics, peers, lobbying, government contracts, and patents from Finnhub, and the market
backdrop: FOMC meetings, major earnings reports, IPOs, holidays, and market headlines.
Each report
can be fetched whole, or streamed as Server-Sent Events while Claude writes it. Reports
are stored, and one for the same options is reused for a while instead of being paid for
again. Stored reports can be listed and read back under ``/analyses``.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
import math
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

import pandas as pd
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import market_today
from app.ai.claude import (
    anthropic_client,
    AINotConfiguredError,
    AIRateLimitError,
    AIRefusalError,
    AnalysisError,
)
from app.ai.stock_report import (
    analysis_content,
    analysis_research_task,
    WrittenReport,
    stream_analysis,
    write_analysis,
)
from app.ai.cache import analysis_slot, cached_analysis, remember_analysis
from app.ai.external import (
    PASTED_MODEL,
    ExternalResponseError,
    parse_response,
    outside_effort,
    pasted_model,
    render_prompt,
)
from app.ai.prompts import SYSTEM_PROMPT
from app.ai.web import add_web_research, with_web_research
from app.api.auth import CurrentUser
from app.api.limits import MAX_OFFSET, one_import, one_stream
from app.core.credentials import current_provider_keys
from app.core.redact import redact
from app.api.v1.endpoints.fundamentals import (
    build_fundamentals,
    financials_failure_notice,
    statement_exchange_rate,
)
from app.api.v1.endpoints.stocks import (
    PERIODS_PER_YEAR,
    Symbol,
    history_coverage,
    upstream_error,
)
from app.data.etf_factors import FACTOR_SOURCE, factor_notice
from app.data.factors import fetch_factors, library_factors
from app.data.funds import fetch_fund_profile
from app.data.alpha_vantage import fetch_financials_filled
from app.data.news import (
    NewsFetchError,
    NewsNotConfiguredError,
    NewsPlanError,
    NewsRateLimitError,
    fetch_company_news,
)
from app.api.v1.endpoints.markets import REPORT_CALENDAR_DAYS
from app.data.alternative import fetch_alternative
from app.data.markets import uncached_earnings_weeks
from app.ai.outside_articles import articles_to_read, outside_articles, reading_section
from app.data.articles import articles_left_unread, with_article_texts
from app.stats.evidence import (
    REPORT_ARTICLE_CHARS,
    focus_note,
    news_focus,
    reading_seconds,
    report_articles,
)
from app.data.finnhub import is_cached
from app.data.keyed_metrics import fetch_company_metrics
from app.data.signals import fetch_signals
from app.data.peers import fetch_fmp_peers
from app.data.fetcher import (
    finnhub_key,
    finnhub_patience,
    finnhub_requests_per_minute,
    recall_finnhub_limit,
    finnhub_sent_this_minute,
    finnhub_symbol,
    DataFetchError,
    FUND_TYPES,
    SourceTurnedOffError,
    ProviderNotConfiguredError,
    ProviderPlanError,
    SymbolNotFoundError,
    fetch_price_history,
    fetch_ticker_info,
)
from app.data.sec_edgar import (
    CompanyNotFoundError,
    company_name,
    EdgarNotConfiguredError,
    FilingFetchError,
    fetch_latest_filings,
)
from app.api.v1.endpoints.peers import PEER_FINNHUB_REQUESTS, build_peer_table
from app.db.analyses import delete_analysis, get_analysis, list_analyses, save_analysis
from app.db.screener import PeerGroup, peer_group, visible_universe
from app.db.session import get_session, get_sessionmaker
from app.db.timings import (
    claude_seconds,
    gather_stage,
    search_timer,
    timed,
    timed_writing,
    timing_factor,
    writing_timer,
)
from app.db.users import User, ai_usage
from app.models.fundamentals import Financials, Fundamentals
from app.models.alternative import AlternativeContext, AlternativeRecords
from app.models.metrics import CompanyMetrics
from app.models.peers import ListedPeer, PeerTable
from app.models.news import CompanyNews, NewsContext
from app.models.signals import MarketSignals, SignalsContext
from app.models.external import AnalysisImport, AnalysisPromptExport
from app.models.picks import WAIT_CHOICES, WaitGroupPlan, WaitPlan, WaitPlans
from app.models.research import (
    ANALYSIS_CONTEXT_VERSION,
    AnalysisContext,
    AnalysisDelta,
    AnalysisKind,
    AnalysisList,
    AnalysisRequest,
    AnalysisResponse,
    AnalysisStreamError,
    AnalysisPeriod,
    Filing,
    InvestmentThesis,
    RiskSummary,
)
from app.models.screener import PeerComparison
from app.models.web import WebSearchQuery
from app.models.stock import SYMBOL_PATTERN, FundProfile, TickerInfo
from app.models.factors import FactorContext, FactorModel
from app.models.volatility import EwmaContext, GarchContext
from app.stats.factors import fit_factor_model
from app.stats.ewma import fit_ewma, summarize_ewma
from app.stats.garch import CONTEXT_HORIZONS, ModelFitError, fit_garch, summarize_garch
from app.stats.indicators import summarize_prices
from app.stats.alternative import alternative_context, summarize_alternative
from app.stats.news import CONTEXT_ARTICLES, news_context
from app.stats.signals import signals_context, summarize_signals
from app.stats.peers import compare_to_peers
from app.stats.valuation import with_filed_figures
from app.stats.volatility import InsufficientDataError

if TYPE_CHECKING:
    from app.api.v1.endpoints.picks import ScreenedSecurity, SecurityFacts

logger = logging.getLogger(__name__)

router = APIRouter()
"""Routes under ``/stocks`` that write analyses."""

ANALYSIS_FACTOR_MODEL: FactorModel = "carhart4"
"""Factor model whose exposures are given to Claude: market, size, value, and momentum."""

GARCH_PERIOD: AnalysisPeriod = "5y"
"""Window the volatility forecast is fit to, whatever the analysis period: GARCH needs
about two years of daily returns and is more precise with more."""

REPORT_FOCUS = news_focus(None)
"""How a stock report's news is chosen: a thesis looks about a year ahead, so the long
hold's window and subjects (:func:`app.stats.evidence.news_focus`)."""

results_router = APIRouter()
"""Routes under ``/analyses`` that read stored analyses."""


async def _no_filings() -> list[Filing]:
    """Stand in for the filings fetch when a request opts out of filings."""
    return []


def _filing_notices(symbol: str, result: list[Filing] | BaseException) -> list[str]:
    """Describe filings that could not be read, so the report can say what it lacks."""
    if isinstance(result, EdgarNotConfiguredError):
        return ["SEC filings are not configured, so none were read."]
    if isinstance(result, CompanyNotFoundError):
        return [f"{symbol} has no SEC filings, so none were read."]
    if isinstance(result, FilingFetchError):
        return ["SEC filings could not be fetched, so none were read."]
    if isinstance(result, BaseException):
        raise result
    notices: list[str] = []
    if not result:
        notices.append(f"{symbol} has no 10-K or 10-Q filings on SEC EDGAR.")
    for filing in result:
        if not filing.sections:
            notices.append(
                f"The sections of the {filing.form} filed {filing.filed} could not be "
                "located, so it was not read."
            )
        elif truncated := [section.title for section in filing.sections if section.truncated]:
            notices.append(
                f"In the {filing.form} filed {filing.filed}, {', '.join(truncated)} "
                "exceeded the length limit and were cut short."
            )
    return notices


def _factor_context(
    closes: pd.Series, result: pd.DataFrame | BaseException
) -> tuple[FactorContext | None, str | None]:
    """Estimate factor exposures from the analysis prices, or explain why there are none.

    Exposures add context but are not essential, so a failure becomes a notice rather
    than an error.
    """
    if isinstance(result, SourceTurnedOffError):
        return None, "Factor exposures were left out: this server does not use factor data."
    if isinstance(result, DataFetchError):
        return None, "Factor exposures were left out: the factor data could not be fetched."
    if isinstance(result, BaseException):
        raise result
    try:
        fit = fit_factor_model(closes, result, ANALYSIS_FACTOR_MODEL)
    except InsufficientDataError:
        return None, (
            "Factor exposures were left out: too few days of the window overlap the "
            "published factor data, which runs about a month behind."
        )
    end = pd.Timestamp(result.index[-1]).date()
    context = FactorContext(model=ANALYSIS_FACTOR_MODEL, factor_data_end=end, fit=fit)
    return context, factor_notice(result)


FIVE_FACTOR_MODEL: FactorModel = "ff5"
"""The Stock page's other factor model, given beside Carhart's where it costs nothing."""


async def _five_factor_context(
    closes: pd.Series, carhart: pd.DataFrame | BaseException
) -> FactorContext | None:
    """The Fama-French five-factor exposures, when the Carhart factors came from Ken
    French's library, whose five-factor file is public too; ``None`` otherwise, and when
    it cannot be fetched or fit, since estimating the extra factors from ETF prices would
    spend the user's requests for a second view of the same risks."""
    if isinstance(carhart, BaseException) or FACTOR_SOURCE in carhart.attrs:
        return None
    try:
        table = await library_factors(FIVE_FACTOR_MODEL)
        fit = fit_factor_model(closes, table, FIVE_FACTOR_MODEL)
    except DataFetchError, InsufficientDataError:
        return None
    end = pd.Timestamp(table.index[-1]).date()
    return FactorContext(model=FIVE_FACTOR_MODEL, factor_data_end=end, fit=fit)


def _ewma_context(closes: pd.Series) -> EwmaContext | None:
    """An EWMA estimate of volatility from ``closes``, which needs only a few weeks of
    prices, to stand in for a GARCH fit that failed; ``None`` when even that cannot be
    made."""
    try:
        return summarize_ewma(fit_ewma(closes, PERIODS_PER_YEAR["1d"]))
    except InsufficientDataError:
        return None


async def _garch_forecast(symbol: str) -> GarchContext:
    """Fit GARCH(1,1) to ``symbol``'s daily returns over :data:`GARCH_PERIOD`."""
    frame = await fetch_price_history(symbol, period=GARCH_PERIOD, interval="1d")
    fit = await fit_garch(frame["Close"], PERIODS_PER_YEAR["1d"], horizon=max(CONTEXT_HORIZONS))
    return summarize_garch(fit)


def _garch_context(
    result: GarchContext | BaseException,
) -> tuple[GarchContext | None, str | None]:
    """The volatility forecast, or why there is none.

    The forecast adds context but is not essential, so a failure becomes a notice rather
    than an error.
    """
    left_out = "The GARCH volatility forecast was left out:"
    if isinstance(result, InsufficientDataError):
        return (
            None,
            f"{left_out} it needs about two years of daily returns, which this stock lacks.",
        )
    if isinstance(result, ModelFitError):
        return None, f"{left_out} the model could not be fit to the stock's returns."
    if isinstance(result, DataFetchError):
        return None, f"{left_out} the five-year price history could not be fetched."
    if isinstance(result, BaseException):
        raise result
    return result, None


async def _peer_group(symbol: str) -> PeerGroup | None:
    """``symbol`` and its peers from the user's own screened universe, else the shared one
    when it may be shown; ``None`` when there is neither, or the stock is not in it."""
    async with get_sessionmaker()() as session:
        universe = await visible_universe(session)
        if universe is None:
            return None
        return await peer_group(session, symbol, universe)


def _peer_context(
    symbol: str, result: PeerGroup | None | BaseException
) -> tuple[PeerComparison | None, str | None]:
    """Rank the stock's screening metrics among its peers, or say why they are missing.

    Peer percentiles add context but are not essential, so a failure becomes a notice
    rather than an error.
    """
    if isinstance(result, (SQLAlchemyError, OSError)):
        logger.error("Could not read the peers of %s: %s", symbol, result)
        return None, "Peer percentiles were left out: the screener database is unavailable."
    if isinstance(result, BaseException):
        raise result
    if result is None:
        return None, (
            f"Peer percentiles were left out: {symbol} is not in the screened universe of "
            "US-listed stocks."
        )
    return (
        PeerComparison(
            group=result.kind,
            group_name=result.name,
            peers=len(result.peers),
            market_cap_rank=result.market_cap_rank,
            universe_size=result.universe_size,
            prices_as_of=result.prices_as_of,
            fundamentals_period_end=result.stock.fundamentals_period_end,
            metrics=compare_to_peers(result.stock, result.peers),
        ),
        None,
    )


async def _peer_table(
    symbol: str,
    group: PeerGroup | None | BaseException,
    company: CompanyMetrics | BaseException,
    fmp: list[ListedPeer] | BaseException,
) -> PeerTable:
    """The stock beside a few named competitors, from what the report has fetched: the
    screener's peer group, Finnhub's metrics and peers, and FMP's peers. A list that could
    not be fetched is left out (its failure is told by the other notices)."""
    for result in (group, company, fmp):
        if isinstance(result, BaseException) and not isinstance(
            result, DataFetchError | SQLAlchemyError | OSError
        ):
            raise result
    return await build_peer_table(
        symbol.upper(),
        group if isinstance(group, PeerGroup) else None,
        company if isinstance(company, CompanyMetrics) else None,
        fmp if isinstance(fmp, list) else None,
    )


def _news_context(
    symbol: str, result: CompanyNews | BaseException, name: str | None = None
) -> tuple[NewsContext | None, str | None]:
    """The recent news, or why there is none; ``name`` is the company's, which tells
    articles about it from those that only mention it.

    News adds context but is not essential, so a failure becomes a notice rather than an
    error.
    """
    left_out = "Company news was left out:"
    if isinstance(result, NewsNotConfiguredError):
        return None, f"{left_out} no usable Finnhub key is stored for this account."
    if isinstance(result, NewsPlanError):
        return None, f"{left_out} the account's Finnhub plan does not cover {symbol}."
    if isinstance(result, NewsRateLimitError):
        return None, f"{left_out} Finnhub rate limited the account's key."
    if isinstance(result, NewsFetchError):
        return None, f"{left_out} Finnhub could not be reached."
    if isinstance(result, BaseException):
        raise result
    notice = None
    if result.stale:
        notice = (
            f"Finnhub could not be reached, so the news is as of "
            f"{result.fetched_at:%Y-%m-%d %H:%M} UTC."
        )
    return news_context(result, datetime.now(timezone.utc), [name], REPORT_FOCUS), notice


def _signals_context(
    result: MarketSignals | BaseException,
) -> tuple[SignalsContext | None, str | None]:
    """Analyst ratings, earnings, and insider trades, or why they are missing.

    They add context but are not essential, so a failure becomes a notice rather than an
    error.
    """
    left_out = "Analyst ratings, earnings results and dates, and insider trades were left out:"
    if isinstance(result, ProviderNotConfiguredError):
        return None, f"{left_out} no usable Finnhub key is stored for this account."
    if isinstance(result, BaseException):
        raise result
    notice = None if result.notice is None else f"From Finnhub: {result.notice}"
    return signals_context(summarize_signals(result)), notice


def _metrics_context(
    symbol: str, result: CompanyMetrics | BaseException
) -> tuple[CompanyMetrics | None, str | None]:
    """Key metrics (with Finnhub's peers), or why they are missing.

    They add context but are not essential, so a failure becomes a notice rather than an
    error. Without any key that gives them, the signals' notice already says so.
    """
    left_out = "Key metrics and peers were left out:"
    if isinstance(result, ProviderNotConfiguredError):
        return None, None
    if isinstance(result, ProviderPlanError):
        return None, f"{left_out} the account's keys' plans do not cover {symbol}."
    if isinstance(result, SymbolNotFoundError):
        return None, f"{left_out} no key has them for {symbol}."
    if isinstance(result, DataFetchError):
        return None, f"{left_out} the providers could not supply them."
    if isinstance(result, BaseException):
        raise result
    return result, None


def _alternative_context(
    result: AlternativeRecords | BaseException,
) -> tuple[AlternativeContext | None, str | None]:
    """Lobbying, government contracts, patents, and filings, or why they are missing.

    They add context but are not essential, so a failure becomes a notice rather than an
    error. Without a Finnhub key, the signals' notice already says so.
    """
    if isinstance(result, ProviderNotConfiguredError):
        return None, None
    if isinstance(result, BaseException):
        raise result
    data = summarize_alternative(result, datetime.now(timezone.utc))
    notice = None if data.notice is None else f"From Finnhub: {data.notice}"
    return alternative_context(data, result), notice


async def _security_facts(symbol: str, screened: "ScreenedSecurity") -> "SecurityFacts":
    """What portfolio reviews and Claude's Picks are given of ``symbol`` beyond its news
    and signals, which the report fetches more of itself: its screener figures and sector
    ranks, its sector's medians, its recent SEC filings, and the market backdrop of a
    quarter, with deal, currency, and crypto headlines
    (:func:`app.api.v1.endpoints.picks.security_facts`)."""
    # Imported here: the picks routes import this module's AI helpers.
    from app.api.v1.endpoints.picks import security_facts

    return await security_facts(symbol, screened, REPORT_CALENDAR_DAYS)


def _market_context(
    result: "SecurityFacts | BaseException",
) -> tuple["SecurityFacts | None", str | None]:
    """What the picks are given of the security and the market, or why it is missing.

    FOMC dates come for every account, so the backdrop is missing only when Finnhub
    rejects the key or something unexpected fails, which becomes a notice.
    """
    if isinstance(result, DataFetchError):
        return None, "The market backdrop (FOMC dates, earnings, IPOs, headlines) was left out."
    if isinstance(result, BaseException):
        raise result
    notice = " ".join(result.notices) or None
    if result.backdrop is None and notice is None:
        notice = "The market backdrop (FOMC dates, earnings, IPOs, headlines) was left out."
    return result, notice


async def _fundamentals(
    symbol: str, result: Financials | BaseException, info: TickerInfo | None
) -> tuple[Fundamentals | None, list[str]]:
    """Value the company from its financials, or explain why there are none.

    Fundamentals add context but are not essential, so a failure becomes a notice rather
    than an error.
    """
    if isinstance(result, FilingFetchError):
        return None, [financials_failure_notice(symbol, result)]
    if isinstance(result, BaseException):
        raise result
    return build_fundamentals(result, info, await statement_exchange_rate(result, info))


def ai_error(exc: AnalysisError) -> HTTPException:
    """Translate an AI failure into an HTTP error.

    A rejected Anthropic key is the user's to fix, so it is a 403; Anthropic's rate
    limits on the user's account are 503s (with ``Retry-After`` when known), refusals are
    422s, and other upstream failures are 502s. The detail is scrubbed of keys here, since
    the streams send it as an event rather than raising it through the app's handler.
    """
    text = redact(str(exc))
    if isinstance(exc, AIRateLimitError):
        headers = None if exc.retry_after is None else {"Retry-After": str(exc.retry_after)}
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=text, headers=headers
        )
    if isinstance(exc, AINotConfiguredError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{text} Update your Anthropic API key in Settings.",
        )
    if isinstance(exc, AIRefusalError):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=text)
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=text)


@dataclass(frozen=True)
class PreparedAnalysis:
    """Everything gathered for an analysis before Claude is asked to write it."""

    symbol: str
    user_id: str
    request: AnalysisRequest
    context: AnalysisContext
    filings: list[Filing]
    api_key: SecretStr | None = None
    """The user's Anthropic key, which the report is billed to."""
    cached: AnalysisResponse | None = None
    """A recent report for the same request, which makes asking Claude unnecessary."""

    def response(
        self,
        report: InvestmentThesis | RiskSummary,
        model: str,
        context: AnalysisContext | None = None,
    ) -> AnalysisResponse:
        """Wrap a finished report with the data it was written from: ``context`` when
        given, which holds the web findings when the web was searched."""
        return AnalysisResponse(
            symbol=self.symbol,
            kind=self.request.kind,
            report=report,
            context=context or self.context,
            model=model,
            generated_at=datetime.now(timezone.utc),
        )


async def check_ai_limits(user: User) -> None:
    """Refuse a new AI request beyond the hourly or daily cap the user set.

    The count is read from the stored analyses, portfolio reviews, and assistant answers,
    so it holds across workers and restarts.
    When it cannot be read the analysis is refused rather than risk going over.
    """
    limits = user.limits
    if limits.ai_requests_per_hour is None and limits.ai_requests_per_day is None:
        return
    try:
        async with get_sessionmaker()() as session:
            usage = await ai_usage(session, user.id)
    except SQLAlchemyError as exc:
        logger.error("Could not count the AI usage of user %s: %s", user.id, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Your AI limits cannot be checked while the database is unavailable.",
        ) from exc
    for cap, used, window, seconds in (
        (limits.ai_requests_per_hour, usage.last_hour, "hour", 3_600),
        (limits.ai_requests_per_day, usage.last_day, "day", 86_400),
    ):
        if cap is not None and used >= cap:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"You have reached your limit of {cap} new AI requests per {window}; "
                "raise it with PUT /api/v1/me/limits or try again later.",
                headers={"Retry-After": str(seconds)},
            )


def anthropic_key() -> SecretStr:
    """The Anthropic key the request carries, which the AI request is billed to."""
    key = current_provider_keys().anthropic
    if key is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI features are billed to your own Anthropic account: add your API key "
            "in Settings, or send it in the X-Anthropic-Key header.",
        )
    return key


async def prepare_analysis(
    symbol: Symbol,
    user: CurrentUser,
    request: Annotated[AnalysisRequest, Body()] = AnalysisRequest(),
) -> PreparedAnalysis:
    """Fetch the snapshot, prices, filings, and financials an analysis is grounded in.

    Runs as a dependency, so a streamed analysis fails with an HTTP status before its
    stream opens: 403 without an Anthropic key, 429 beyond the user's AI limits, 404 for
    unknown symbols, 422 when the window has too few bars, and 502 when the price
    provider fails. A missing snapshot, filings, factor exposures, fundamentals,
    volatility forecast, peer percentiles, news, or signals only adds a notice.

    When the user has a recent report for the same request, nothing is fetched or
    billed and the report is returned with the context it was written from.
    """
    cached = await cached_analysis(user.id, symbol, request)
    if cached is not None:
        return PreparedAnalysis(
            symbol=cached.symbol,
            user_id=user.id,
            request=request,
            context=cached.context,
            filings=[],
            cached=cached,
        )
    api_key = anthropic_key()
    await check_ai_limits(user)
    symbol, context, filings = await gather_analysis_data(symbol, request)
    return PreparedAnalysis(
        symbol=symbol,
        user_id=user.id,
        request=request,
        context=context,
        filings=filings,
        api_key=api_key,
    )


async def gather_analysis_data(
    symbol: str, request: AnalysisRequest
) -> tuple[str, AnalysisContext, list[Filing]]:
    """The normalized symbol, and the context and filings an analysis of it is written
    from; failures as for :func:`prepare_analysis`, except that no Anthropic key or AI
    limit is checked."""
    # Groups run together, since asyncio.gather is typed for at most six awaitables.
    today = market_today()
    # Imported here: the picks routes import this module's AI helpers.
    from app.api.v1.endpoints.picks import screened_security

    screened = await screened_security(symbol.upper())
    _, _, later, has_news = await _report_load(symbol)
    estimate = report_gather_seconds(request.wait_seconds, later, has_news)
    async with timed(gather_stage("report"), estimate):
        return await _gathered_analysis_data(symbol, request, today, screened)


async def _gathered_analysis_data(
    symbol: str, request: AnalysisRequest, today: date, screened: ScreenedSecurity
) -> tuple[str, AnalysisContext, list[Filing]]:
    """What :func:`gather_analysis_data` gathers, from ``screened``."""
    with finnhub_patience(request.wait_seconds + 30 if request.wait_seconds else 0):
        (
            (info_result, history_result, filings_result, factors_result, financials_result),
            (garch_result, peers_result, news_result, signals_result, metrics_result),
            (alternative_result, market_result, fmp_peers_result),
        ) = await asyncio.gather(
            asyncio.gather(
                fetch_ticker_info(symbol),
                fetch_price_history(symbol, period=request.period, interval="1d"),
                fetch_latest_filings(symbol) if request.include_filings else _no_filings(),
                fetch_factors(ANALYSIS_FACTOR_MODEL),
                fetch_financials_filled(symbol),
                return_exceptions=True,
            ),
            asyncio.gather(
                _garch_forecast(symbol),
                _peer_group(symbol.upper()),
                fetch_company_news(symbol, days=REPORT_FOCUS.news_days),
                fetch_signals(symbol, today),
                fetch_company_metrics(symbol),
                return_exceptions=True,
            ),
            asyncio.gather(
                fetch_alternative(symbol, today),
                _security_facts(symbol.upper(), screened),
                fetch_fmp_peers(symbol),
                return_exceptions=True,
            ),
        )
        # The peers' own figures come after, since they build on the lists fetched above;
        # a fund has none, and a report that will fail spends nothing on them.
        is_fund = isinstance(info_result, TickerInfo) and info_result.quote_type in FUND_TYPES
        peer_table = (
            None
            if is_fund or isinstance(history_result, BaseException)
            else await _peer_table(symbol, peers_result, metrics_result, fmp_peers_result)
        )
    if isinstance(history_result, DataFetchError):
        raise upstream_error(history_result) from history_result
    if isinstance(history_result, BaseException):
        raise history_result
    symbol = symbol.upper()

    notices: list[str] = []
    market_info: TickerInfo | None = None
    if isinstance(info_result, SymbolNotFoundError):
        raise upstream_error(info_result) from info_result
    if isinstance(info_result, DataFetchError):
        info_result = TickerInfo(symbol=symbol, source="unavailable")
        notices.append("The ticker snapshot could not be fetched; only prices are available.")
    elif isinstance(info_result, BaseException):
        raise info_result
    else:
        market_info = info_result

    filings: list[Filing] = []
    if request.include_filings:
        notices.extend(_filing_notices(symbol, filings_result))
        if not isinstance(filings_result, BaseException):
            filings = [filing for filing in filings_result if filing.sections]

    coverage, coverage_notice = history_coverage(symbol, request.period, "1d", history_result)
    if coverage_notice:
        notices.insert(0, coverage_notice)
    try:
        prices = summarize_prices(history_result["Close"], PERIODS_PER_YEAR["1d"])
    except InsufficientDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    factors, factor_notice = _factor_context(history_result["Close"], factors_result)
    if factor_notice:
        notices.append(factor_notice)
    factors_five = await _five_factor_context(history_result["Close"], factors_result)

    fund: FundProfile | None = None
    if market_info is not None and market_info.quote_type in ("ETF", "MUTUALFUND"):
        try:
            fund = await fetch_fund_profile(symbol)
        except DataFetchError as exc:
            notices.append(f"The fund's holdings and costs could not be fetched: {exc}")
        else:
            notices.extend(fund.notes)
        fundamentals_notices: list[str] = []
        fundamentals = None
    else:
        fundamentals, fundamentals_notices = await _fundamentals(
            symbol, financials_result, market_info
        )
    notices.extend(fundamentals_notices)

    volatility_forecast, garch_notice = _garch_context(garch_result)
    volatility_ewma = (
        None if volatility_forecast is not None else _ewma_context(history_result["Close"])
    )
    if volatility_ewma is not None and garch_notice:
        garch_notice += " An EWMA estimate from the analysis period's prices stands in."
    peers, peer_notice = _peer_context(symbol, peers_result)
    # The name tells the company's articles from passing mentions: the snapshot's, else the
    # one the SEC lists (keyless, read once a day).
    name = market_info.name if market_info is not None and market_info.name else None
    if name is None and isinstance(news_result, CompanyNews) and news_result.articles:
        name = await company_name(symbol)
    news, news_notice = _news_context(symbol, news_result, name)
    if news is not None:
        [read] = await with_article_texts(
            [news.articles],
            report_articles(request.wait_seconds),
            REPORT_ARTICLE_CHARS,
            names=[symbol],
        )
        news = news.model_copy(update={"articles": read})
    signals, signals_notice = _signals_context(signals_result)
    metrics, metrics_notice = _metrics_context(symbol, metrics_result)
    if metrics is not None and not isinstance(financials_result, BaseException):
        filed = with_filed_figures(metrics.metrics, financials_result, today)
        metrics = metrics.model_copy(update={"metrics": filed})
    alternative, alternative_notice = _alternative_context(alternative_result)
    facts, market_notice = _market_context(market_result)
    backdrop = None if facts is None else facts.backdrop
    market = None if backdrop is None else backdrop.market
    # A company's peers, ratings, insider trades, and lobbying never apply to a fund, so
    # their absence is not news for one.
    company_notices = () if fund is not None else (peer_notice, signals_notice, alternative_notice)
    notices.extend(
        notice
        for notice in (
            garch_notice,
            *company_notices,
            news_notice,
            metrics_notice,
            market_notice,
        )
        if notice
    )

    context = AnalysisContext(
        ticker=info_result,
        period=request.period,
        prices=prices,
        coverage=coverage,
        filings=[filing.reference() for filing in filings],
        factors=factors,
        factors_five=factors_five,
        fundamentals=fundamentals,
        volatility_forecast=volatility_forecast,
        volatility_ewma=volatility_ewma,
        fund=fund,
        peers=peers,
        peer_table=peer_table,
        news_focus=focus_note(REPORT_FOCUS) if news is not None else None,
        news=news,
        signals=signals,
        metrics=metrics,
        alternative=alternative,
        market=market,
        screener=None if facts is None else facts.figures,
        sector_medians=[] if facts is None else facts.sectors,
        recent_filings=[] if facts is None else facts.filings,
        deal_headlines=[] if backdrop is None else backdrop.deals,
        forex_headlines=[] if backdrop is None else backdrop.forex,
        crypto_headlines=[] if backdrop is None else backdrop.crypto,
        additional_context=(request.extra_context or "").strip() or None,
        notice=" ".join(notices) or None,
    )
    return symbol, context, filings


Prepared = Annotated[PreparedAnalysis, Depends(prepare_analysis)]


STOCK_FINNHUB_REQUESTS: int = 14
"""Finnhub requests a stock report spends on the stock itself, before caches: its profile
and quote, news, analysts' ratings, earnings surprises and calendar, insiders' trades and
sentiment, metrics and peers, and lobbying, contracts, patents, and filings. The Stock
page fetches the same, so after it has loaded they are mostly cached."""

REPORT_GATHER_SECONDS: int = 20
"""About how long a report's data takes to gather when nothing waits for Finnhub's next
minute: every fetch runs at once (2 to 7 seconds, measured on free plans in December
2026), then the articles behind the news are read, which takes longer."""

WAIT_PATIENCE_SECONDS: int = 30
"""Seconds a report waits for Finnhub beyond the wait chosen, as :func:`gather_analysis_data`
gives :func:`~app.data.fetcher.finnhub_patience`."""


def minutes_reached(wait: int) -> int:
    """The later minutes of Finnhub's limit a report waiting ``wait`` seconds is sure to
    reach, however far into the current minute it starts."""
    return 0 if wait <= 0 else (wait + WAIT_PATIENCE_SECONDS) // 60


async def report_finnhub_requests(symbol: str, today: date) -> int:
    """About how many Finnhub requests a stock report of ``symbol`` would send now, given
    what is cached: the stock's own and its peers' key metrics (none once the Stock page
    has loaded them), the market backdrop, and the earnings calendar's uncached weeks.

    Measured on a free plan in December 2026: 37 requests for a report with nothing
    cached; after the Stock page (19 requests, peers included), 20 more, the backdrop and
    a quarter's calendar, which is then kept six hours."""
    from app.api.v1.endpoints.markets import backdrop_finnhub_requests  # It imports this.

    weeks = await uncached_earnings_weeks(today, today + timedelta(days=REPORT_CALENDAR_DAYS - 1))
    params = {"symbol": finnhub_symbol(symbol), "metric": "all"}
    loaded = await is_cached("stock/metric", params)
    # Once the Stock page has loaded, only the report's longer window of news is new.
    own = 1 if loaded else STOCK_FINNHUB_REQUESTS + PEER_FINNHUB_REQUESTS
    return own + backdrop_finnhub_requests(0) + weeks


async def _report_load(symbol: str) -> tuple[int | None, int, int, bool]:
    """For a stock report of ``symbol`` now: the Finnhub key's requests a minute (``None``
    without one), the requests the report would send, the later minutes they spill into
    at that pace, and whether any key gives it news."""
    api_key = finnhub_key()
    if api_key is not None:
        await recall_finnhub_limit(api_key)
    per_minute = None if api_key is None else finnhub_requests_per_minute(api_key)
    needed = await report_finnhub_requests(symbol.upper(), market_today())
    later = 0
    if api_key is not None and per_minute is not None:
        room = max(0, per_minute - await finnhub_sent_this_minute(api_key))
        later = 0 if needed <= room else math.ceil((needed - room) / per_minute)
    has_news = api_key is not None or current_provider_keys().alpha_vantage is not None
    return per_minute, needed, later, has_news


def report_gather_seconds(wait: int, later: int, has_news: bool) -> int:
    """The uncorrected estimate of gathering a stock report's data with ``wait``, when its
    requests spill into ``later`` minutes of Finnhub's limit: every fetch at once, the
    minutes waited (the next starting half a minute away on average), and the articles
    read."""
    reached = min(minutes_reached(wait), later)
    waiting = 0 if reached == 0 else 30 + 60 * (reached - 1)
    articles = report_articles(wait) if has_news else 0
    return REPORT_GATHER_SECONDS + waiting + reading_seconds(articles)


@router.get(
    "/{symbol}/analysis/wait-plans",
    response_model=WaitPlans,
    summary="What each wait would gather for a stock report",
)
async def read_analysis_wait_plans(symbol: str, user: CurrentUser) -> WaitPlans:
    """For each wait on offer, what a stock report of ``symbol`` would be given: its news
    (headlines and full articles), its analysts' ratings, earnings, and insiders, its
    peers' figures, the market's and deals' headlines and stories, and the calendar,
    whether all of it fits the time on the Finnhub key's plan, whether it gathers more
    than a shorter wait (``adds``), and about how long gathering takes
    (``estimated_seconds``). The count allows for what is cached and what the key has
    already sent this minute. Nothing is fetched and no request is spent."""
    from app.api.v1.endpoints.markets import (  # The picks routes import this module.
        DEAL_ARTICLES_READ,
        MARKET_ARTICLES_READ,
        PICKS_CRYPTO_HEADLINES,
        PICKS_DEAL_HEADLINES,
        PICKS_FOREX_HEADLINES,
        PICKS_HEADLINES,
    )

    per_minute, needed, later, has_news = await _report_load(symbol)
    factor = await timing_factor(gather_stage("report"))
    choices = []
    complete_before = False
    articles_before = 0
    for wait in WAIT_CHOICES:
        reached = min(minutes_reached(wait), later)
        fits = reached >= later
        # Articles come with the company's news, from Finnhub or Alpha Vantage's feed.
        articles = report_articles(wait) if has_news else 0
        choices.append(
            WaitPlan(
                wait_seconds=wait,
                minutes=1 + reached,
                groups=[
                    WaitGroupPlan(
                        name=symbol.upper(),
                        stocks=1,
                        with_news=1,
                        with_signals=1,
                        articles_each=articles,
                        headlines_each=CONTEXT_ARTICLES,
                    )
                ],
                articles=articles,
                headlines=CONTEXT_ARTICLES,
                market_articles=MARKET_ARTICLES_READ + DEAL_ARTICLES_READ,
                market_headlines=PICKS_HEADLINES
                + PICKS_DEAL_HEADLINES
                + PICKS_FOREX_HEADLINES
                + PICKS_CRYPTO_HEADLINES,
                calendar_days=REPORT_CALENDAR_DAYS if fits else min(REPORT_CALENDAR_DAYS, 28),
                full_calendar_days=REPORT_CALENDAR_DAYS,
                complete=fits,
                more=(
                    None
                    if fits
                    else f"It needs about {needed} Finnhub requests, {1 + later} minutes of "
                    f"your plan's {per_minute} a minute; with less waiting, the parts that do "
                    "not fit (later weeks of the calendar and peers' figures first) are left out."
                ),
                adds=wait == 0 or not complete_before or articles > articles_before,
                estimated_seconds=round(report_gather_seconds(wait, later, has_news) * factor),
            )
        )
        complete_before = complete_before or fits
        articles_before = max(articles_before, articles)
    writing, search = await claude_seconds("report")
    return WaitPlans(
        per_minute=per_minute,
        choices=choices,
        writing_seconds=writing,
        web_search_seconds=search,
    )


@router.post(
    "/{symbol}/analysis",
    response_model=AnalysisResponse,
    summary="AI-written investment thesis or risk summary",
)
async def create_analysis(prepared: Prepared) -> AnalysisResponse:
    """Have Claude write an investment thesis or risk summary for ``symbol``.

    The report is grounded in the ticker snapshot, return, volatility, and drawdown
    statistics computed from daily adjusted closes over ``period``, factor exposures, a
    GARCH(1,1) volatility forecast fit to five years of daily returns, the stock's
    screening metrics ranked among its industry or sector peers, a table of a few named
    competitors' figures (``context.peer_table``, as ``/{symbol}/peers`` gives it), the
    company's financial
    statement figures and valuation multiples, the headlines and summaries of the last
    two weeks of news, analysts' ratings, earnings surprises, the next earnings date,
    insiders' trades and sentiment, key metrics and peers, lobbying, federal contracts,
    patents, and recent SEC filings from Finnhub (with a Finnhub key stored), the market
    backdrop of upcoming FOMC meetings (for every account) and, with a Finnhub key, major
    earnings reports, IPOs, holidays, and market headlines, and, unless
    ``include_filings`` is false, the Risk Factors and MD&A sections of the latest 10-K
    and any later 10-Q from SEC EDGAR. With ``web_search``, Claude searches the web first,
    and every fact it brings back is in ``context.web_research`` with its sources; such a
    report is always written anew. All of it is described in ``context``. When any of
    it cannot be fetched the report is written without it and ``context.notice`` says so.

    The report is written with, and billed to, your own Anthropic key, sent in the
    ``X-Anthropic-Key`` header, within the hourly and daily limits you set (``PUT
    /api/v1/me/limits``). Every report is stored under your account. Your report for the
    same options, model, and effort within ``ANALYSIS_CACHE_TTL_SECONDS`` (24 hours by
    default) is returned again with ``cached`` set and no charge, unless ``refresh`` is
    true. Identical requests that arrive together are written once.

    Returns 403 without a valid Anthropic key, 404 for unknown symbols, 422 when the
    window has too few bars or the model declines, 429 beyond your AI limits, 502 when a
    provider fails, and 503 when Anthropic rate limits your account.
    """
    if prepared.cached is not None:
        return prepared.cached
    async with analysis_slot(prepared.user_id, prepared.symbol, prepared.request):
        cached = await cached_analysis(prepared.user_id, prepared.symbol, prepared.request)
        if cached is not None:
            return cached
        assert prepared.api_key is not None
        context = prepared.context
        try:
            async with anthropic_client(prepared.api_key) as client:
                if prepared.request.web_search:
                    async with search_timer():
                        context = await add_web_research(
                            context,
                            analysis_research_task(context, prepared.request.kind),
                            client=client,
                        )
                async with writing_timer("report"):
                    report, model = await write_analysis(
                        context, prepared.request.kind, prepared.filings, client=client
                    )
        except AnalysisError as exc:
            raise ai_error(exc) from exc
        return await remember_analysis(
            prepared.user_id, prepared.request, prepared.response(report, model, context)
        )


@router.post(
    "/{symbol}/analysis/stream",
    response_class=EventSourceResponse,
    dependencies=[Depends(one_stream)],
    summary="Stream an AI-written thesis or risk summary as Server-Sent Events",
)
async def stream_analysis_events(prepared: Prepared) -> AsyncIterator[ServerSentEvent]:
    """Stream the analysis of ``create_analysis`` as Claude writes it.

    Data is gathered first, so unknown symbols, short windows, and provider failures
    return the same 404, 422, and 502 statuses as the non-streaming route. Once the
    stream opens, it sends these events, each with a JSON ``data`` payload:

    * ``context``: the :class:`AnalysisContext` the report is written from.
    * ``thinking``: an :class:`AnalysisDelta` summarizing the model's reasoning.
    * ``report``: an :class:`AnalysisDelta` of report JSON; fragments concatenate to it.
    * ``search``: a :class:`WebSearchQuery`, for each web search made when ``web_search``
      is on, before the report is written.
    * ``fallback``: a :class:`ModelFallback`, when a model declines part-way and another
      continues the report.
    * ``result``: the final :class:`AnalysisResponse`, with the validated report.
    * ``error``: an :class:`AnalysisStreamError` giving the status the non-streaming
      route would have returned. Fragments already sent should then be discarded.

    The stream ends after ``result`` or ``error``. Idle periods carry keep-alive comments.
    A reused report, as described for ``create_analysis``, is sent as ``context`` then
    ``result`` alone.
    """
    async with analysis_slot(prepared.user_id, prepared.symbol, prepared.request):
        cached = prepared.cached or await cached_analysis(
            prepared.user_id, prepared.symbol, prepared.request
        )
        if cached is not None:
            yield ServerSentEvent(event="context", data=cached.context)
            yield ServerSentEvent(event="result", data=cached)
            return
        assert prepared.api_key is not None
        context = prepared.context
        yield ServerSentEvent(event="context", data=context)
        try:
            async with anthropic_client(prepared.api_key) as client:
                if prepared.request.web_search:
                    async with search_timer():
                        async for found in with_web_research(
                            context,
                            analysis_research_task(context, prepared.request.kind),
                            client=client,
                        ):
                            if isinstance(found, AnalysisDelta):
                                yield ServerSentEvent(event=found.channel, data=found)
                            elif isinstance(found, WebSearchQuery):
                                yield ServerSentEvent(event="search", data=found)
                            else:
                                context = found
                async for item in timed_writing(
                    stream_analysis(
                        context, prepared.request.kind, prepared.filings, client=client
                    ),
                    "report",
                    False,
                    lambda item: isinstance(item, WrittenReport),
                ):
                    if isinstance(item, WrittenReport):
                        response = await remember_analysis(
                            prepared.user_id,
                            prepared.request,
                            prepared.response(item.report, item.model, context),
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


Session = Annotated[AsyncSession, Depends(get_session)]


def _database_error(exc: SQLAlchemyError) -> HTTPException:
    """Log a database failure and translate it into a 503."""
    logger.error("Analysis database request failed: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="The analysis database is unavailable.",
    )


@results_router.get("", response_model=AnalysisList, summary="List stored analyses")
async def read_analyses(
    session: Session,
    user: CurrentUser,
    symbol: Annotated[
        str | None, Query(pattern=SYMBOL_PATTERN, description="Only this symbol's reports.")
    ] = None,
    kind: Annotated[AnalysisKind | None, Query(description="Only reports of this kind.")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> AnalysisList:
    """Return your stored analyses' headlines, newest first. Reading them costs nothing.

    Returns 503 when the database is unavailable.
    """
    try:
        return await list_analyses(session, user.id, symbol, kind, limit, offset)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@results_router.get(
    "/{analysis_id}", response_model=AnalysisResponse, summary="A stored analysis in full"
)
async def read_analysis(analysis_id: UUID, session: Session, user: CurrentUser) -> AnalysisResponse:
    """Return one of your stored analyses with the data it was written from.

    Returns 404 for unknown IDs and other users' analyses, and 503 when the database is
    unavailable.
    """
    try:
        result = await get_analysis(session, user.id, analysis_id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"No analysis with ID {analysis_id}."
        )
    return result


@results_router.delete(
    "/{analysis_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete a stored analysis",
)
async def remove_analysis(analysis_id: UUID, session: Session, user: CurrentUser) -> Response:
    """Delete one of your stored analyses. It is not reused afterward: asking for the same
    report again writes a new one.

    Returns 404 for unknown IDs and other users' analyses, and 503 when the database is
    unavailable.
    """
    try:
        deleted = await delete_analysis(session, user.id, analysis_id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"No analysis with ID {analysis_id}."
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# Claude outside the app: the prompt to paste there, and the answer brought back.


@router.post(
    "/{symbol}/analysis/prompt",
    response_model=AnalysisPromptExport,
    summary="The analysis prompt, to paste into Claude outside the app",
)
async def export_analysis_prompt(
    symbol: Symbol,
    user: CurrentUser,
    request: Annotated[AnalysisRequest, Body()] = AnalysisRequest(),
) -> AnalysisPromptExport:
    """Return exactly what an analysis would send Claude, as one Markdown document.

    The same data is gathered as for ``/analysis``, filings included, but nothing is sent
    to Claude: no Anthropic key is needed and nothing counts against your AI limits. With
    ``web_search``, the prompt tells Claude to search the web itself and name its sources;
    without it, to keep to the data given. Paste ``prompt`` into Claude, then send its
    answer to ``/analysis/import`` with the ``context`` returned here. Fails as
    ``/analysis`` does when the data cannot be had.

    With ``outside_articles``, no news article is read on the Anthropic key: the prompt
    gives the news as headlines and summaries and lists the articles the app would have
    read, with backups, for Claude outside the app to read in the same chat
    (``articles_to_read`` counts them). Nothing is fetched but a news provider's
    redirecting links, followed to the publisher's address.
    """
    outside = request.outside_articles
    with articles_left_unread(outside) as wanted:
        symbol, context, filings = await gather_analysis_data(symbol, request)
    content = analysis_content(context, request.kind, filings)
    reading, asked = "", 0
    if outside:
        jobs = (await outside_articles(wanted)).jobs
        reading, asked = reading_section(jobs), articles_to_read(jobs)
    if reading:
        if isinstance(content, str):
            content = f"{content}\n\n{reading}"
        else:
            content = [*content, {"type": "text", "text": reading}]
    messages: list[Any] = [{"role": "user", "content": content}]
    schema = InvestmentThesis if request.kind == "thesis" else RiskSummary
    return AnalysisPromptExport(
        prompt=render_prompt(SYSTEM_PROMPT, messages, schema, request.web_search),
        filename=f"pyqxel-{symbol}-{request.kind}-{request.period}-prompt.md",
        context=context,
        articles_to_read=asked,
    )


@router.post(
    "/{symbol}/analysis/import",
    dependencies=[Depends(one_import)],
    response_model=AnalysisResponse,
    summary="Save an analysis Claude wrote outside the app",
)
async def import_analysis(
    symbol: Symbol, user: CurrentUser, body: Annotated[AnalysisImport, Body()]
) -> AnalysisResponse:
    """Check Claude's answer to an exported prompt and store it as an analysis.

    The answer must be the JSON the prompt asked for; it may arrive in a code fence or
    with text around it. It is stored with the context it was written from, marked as
    pasted, and never reused in place of a new analysis. Returns 422 when the answer does
    not match the report's format or the context is of another symbol.
    """
    symbol = symbol.upper()
    if body.context.ticker.symbol.upper() != symbol:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"The context is of {body.context.ticker.symbol}, not {symbol}.",
        )
    schema: type[InvestmentThesis | RiskSummary] = (
        InvestmentThesis if body.request.kind == "thesis" else RiskSummary
    )
    try:
        report = parse_response(body.response, schema)
    except ExternalResponseError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    response = AnalysisResponse(
        symbol=symbol,
        kind=body.request.kind,
        report=report,
        context=body.context,
        model=pasted_model(report.written_by),
        generated_at=datetime.now(timezone.utc),
    )
    try:
        async with get_sessionmaker()() as session:
            return await save_analysis(
                session,
                user.id,
                body.request,
                response,
                requested_model=PASTED_MODEL,
                effort=outside_effort(body.effort_used, body.response) or PASTED_MODEL,
                context_version=ANALYSIS_CONTEXT_VERSION,
            )
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
