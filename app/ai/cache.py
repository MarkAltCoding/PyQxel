"""Reuse of finished AI analyses, which are slow and billed per request.

Every report is stored in the results database. A later request by the same user for
the same symbol and options, under the same configured model and effort, and from the
same version of context data (:data:`~app.models.research.ANALYSIS_CONTEXT_VERSION`),
gets the stored report back for ``ANALYSIS_CACHE_TTL_SECONDS`` instead of a new, billed
one. Reports are never reused across users: each pays for, and sees, only their own.
Within one process, identical requests that arrive together are written once: the later
ones wait in :func:`analysis_slot` and then reuse the first one's report.

A database failure never blocks an analysis: lookups then miss and reports go unsaved.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.db.analyses import find_recent_analysis, save_analysis
from app.db.session import get_sessionmaker
from app.models.research import ANALYSIS_CONTEXT_VERSION, AnalysisRequest, AnalysisResponse

logger = logging.getLogger(__name__)

_slots: dict[tuple[object, ...], tuple[asyncio.Lock, int]] = {}
"""Lock and number of holders or waiters for each request being written."""


WITH_CONTEXT: str = " +context"
"""Added to the requested model a report with additional context is stored under."""


def _slot_key(user_id: str, symbol: str, request: AnalysisRequest) -> tuple[object, ...]:
    """Identify the requests that would get the same report under the current settings."""
    settings = get_settings()
    return (
        user_id,
        symbol.upper(),
        request.kind,
        request.period,
        request.include_filings,
        request.web_search,
        settings.anthropic_model,
        settings.anthropic_effort,
        request.extra_context or "",
    )


async def cached_analysis(
    user_id: str, symbol: str, request: AnalysisRequest
) -> AnalysisResponse | None:
    """Return ``user_id``'s recent report for the same request, or ``None`` if there is none.

    Requests with ``refresh`` set or that search the web, whose point is what is new,
    requests with additional context, which is the person's own each time, and settings
    with a zero TTL, never reuse a report.
    """
    settings = get_settings()
    if (
        request.refresh
        or request.web_search
        or request.extra_context
        or settings.analysis_cache_ttl_seconds == 0
    ):
        return None
    since = datetime.now(timezone.utc) - timedelta(seconds=settings.analysis_cache_ttl_seconds)
    try:
        async with get_sessionmaker()() as session:
            found = await find_recent_analysis(
                session,
                user_id,
                symbol,
                request,
                settings.anthropic_model,
                settings.anthropic_effort,
                ANALYSIS_CONTEXT_VERSION,
                since,
            )
    except SQLAlchemyError as exc:
        logger.error("Could not look up a stored %s analysis: %s", symbol, exc)
        return None
    except ValueError:
        logger.warning("Ignoring an unreadable stored analysis for %s.", symbol)
        return None
    return None if found is None else found.model_copy(update={"cached": True})


async def remember_analysis(
    user_id: str, request: AnalysisRequest, response: AnalysisResponse
) -> AnalysisResponse:
    """Store a response newly written for ``user_id``; return it with its ID, or unchanged
    if unsaved."""
    settings = get_settings()
    try:
        async with get_sessionmaker()() as session:
            return await save_analysis(
                session,
                user_id,
                request,
                response,
                # A report written with the person's additional context is stored apart,
                # so a request without it never reuses it.
                settings.anthropic_model + (WITH_CONTEXT if request.extra_context else ""),
                settings.anthropic_effort,
                ANALYSIS_CONTEXT_VERSION,
            )
    except SQLAlchemyError as exc:
        logger.error("Could not store the %s analysis: %s", response.symbol, exc)
        return response


@asynccontextmanager
async def analysis_slot(user_id: str, symbol: str, request: AnalysisRequest) -> AsyncIterator[None]:
    """Hold the right to write the report for this request, waiting for any writer before.

    Callers should look for a cached report again once inside, since the writer they
    waited for has usually just stored one.
    """
    async with request_slot(_slot_key(user_id, symbol, request)):
        yield


@asynccontextmanager
async def request_slot(key: tuple[object, ...]) -> AsyncIterator[None]:
    """Hold the right to answer the AI request ``key`` names, waiting for any request
    before with the same key: the same list of picks or review sent twice, from a second
    tab or again after a dropped connection, is written once, and the second takes the
    stored result. Callers look for it again once inside."""
    lock, users = _slots.get(key, (asyncio.Lock(), 0))
    _slots[key] = (lock, users + 1)
    try:
        async with lock:
            yield
    finally:
        lock, users = _slots[key]
        if users == 1:
            del _slots[key]
        else:
            _slots[key] = (lock, users - 1)
