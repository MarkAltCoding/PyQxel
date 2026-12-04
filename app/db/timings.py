"""How long the stages of recent AI reports took, to correct the times shown before one.

Each in-app report records, for each stage, how long it took beside the estimate made for
it (:func:`record_timing`); no user is recorded. :func:`timing_factor` reads back the
median ratio of the latest runs of a stage, which the wait's menu multiplies its estimates
by, so a stage that runs slower or faster than estimated is shown as it really runs.
Factors are kept in memory for :data:`MEMORY_SECONDS`, and a failure to read or write
the table never stops a report: the estimate is then used as it is.
"""

import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.db.session import get_sessionmaker
from app.db.tables import StageTimingRecord
from app.stats.timing import WEB_SEARCH_SECONDS, ReportKind, correction, writing_seconds

logger = logging.getLogger(__name__)

SAMPLES: int = 30
"""Latest runs of a stage a correction is taken from."""

KEEP_DAYS: int = 90
"""Days a timing is kept."""

MEMORY_SECONDS: float = 600.0
"""How long a factor read from the database is reused in this process."""

_memory: dict[tuple[str, str], tuple[float, float]] = {}
"""(stage, variant) -> (time read, factor)."""


async def record_timing(stage: str, estimated: float, seconds: float, variant: str = "") -> None:
    """Record that ``stage`` took ``seconds`` where ``estimated`` was expected; nothing
    when the estimate is zero, and only a log line when the database cannot be written."""
    if estimated <= 0 or seconds <= 0:
        return
    now = datetime.now(timezone.utc)
    try:
        async with get_sessionmaker()() as session:
            session.add(
                StageTimingRecord(
                    stage=stage[:32],
                    variant=variant[:64],
                    estimated_seconds=float(estimated),
                    seconds=float(seconds),
                    recorded_at=now,
                )
            )
            await session.execute(
                delete(StageTimingRecord).where(
                    StageTimingRecord.recorded_at < now - timedelta(days=KEEP_DAYS)
                )
            )
            await session.commit()
    except (SQLAlchemyError, OSError) as exc:
        logger.warning("The %s stage's time could not be recorded: %s", stage, exc)


@asynccontextmanager
async def timed(stage: str, estimated: float, variant: str = "") -> AsyncIterator[None]:
    """Record how long the block takes as ``stage``, when it finishes without an error."""
    started = time.monotonic()
    yield
    await record_timing(stage, estimated, time.monotonic() - started, variant)


async def timing_factor(stage: str, variant: str = "") -> float:
    """What to scale ``stage``'s estimates by, from its latest runs: 1 until enough are
    known, or when they cannot be read."""
    remembered = _memory.get((stage, variant))
    if remembered is not None and time.monotonic() - remembered[0] < MEMORY_SECONDS:
        return remembered[1]
    try:
        async with get_sessionmaker()() as session:
            rows = await session.execute(
                select(StageTimingRecord.seconds, StageTimingRecord.estimated_seconds)
                .where(StageTimingRecord.stage == stage, StageTimingRecord.variant == variant)
                .order_by(StageTimingRecord.recorded_at.desc())
                .limit(SAMPLES)
            )
            ratios = [seconds / estimated for seconds, estimated in rows if estimated > 0]
    except (SQLAlchemyError, OSError) as exc:
        logger.warning("The %s stage's times could not be read: %s", stage, exc)
        return 1.0 if remembered is None else remembered[1]
    factor = correction(ratios)
    _memory[stage, variant] = (time.monotonic(), factor)
    return factor


async def corrected_seconds(stage: str, estimated: float, variant: str = "") -> int:
    """``estimated`` scaled by what recent runs of ``stage`` took."""
    return round(estimated * await timing_factor(stage, variant))


def gather_stage(kind: ReportKind) -> str:
    """The stage name of gathering ``kind``'s data."""
    return f"{kind}_gather"


def writing_stage(kind: ReportKind, whole_screener: bool = False) -> str:
    """The stage name of Claude writing ``kind``, apart when the whole screener is weighed."""
    return f"{kind}_writing{'_whole' if whole_screener else ''}"


WEB_SEARCH_STAGE: str = "web_search"
FIRST_PASS_STAGE: str = "first_pass"


def main_variant() -> str:
    """The main model and effort the app writes with, which set its stages' pace."""
    settings = get_settings()
    return f"{settings.anthropic_model}:{settings.anthropic_effort}"


def first_pass_variant() -> str:
    """The first pass's model and effort."""
    settings = get_settings()
    return f"{settings.first_pass_model}:{settings.first_pass_effort}"


def writing_estimate(kind: ReportKind, whole_screener: bool = False) -> int:
    """The uncorrected estimate of Claude's writing ``kind`` in the app."""
    return writing_seconds(kind, get_settings().anthropic_effort, whole_screener)


async def claude_seconds(kind: ReportKind, whole_screener: bool = False) -> tuple[int, int]:
    """About how long Claude's writing of ``kind`` and the web search take in the app, as
    recent runs took them."""
    variant = main_variant()
    writing = await corrected_seconds(
        writing_stage(kind, whole_screener), writing_estimate(kind, whole_screener), variant
    )
    search = await corrected_seconds(WEB_SEARCH_STAGE, WEB_SEARCH_SECONDS, variant)
    return writing, search


def writing_timer(
    kind: ReportKind, whole_screener: bool = False
) -> AbstractAsyncContextManager[None]:
    """Time Claude's writing of ``kind`` in the app against its estimate."""
    return timed(
        writing_stage(kind, whole_screener), writing_estimate(kind, whole_screener), main_variant()
    )


async def timed_writing[T](
    items: AsyncIterator[T],
    kind: ReportKind,
    whole_screener: bool,
    finished: Callable[[T], bool],
) -> AsyncIterator[T]:
    """Pass ``items`` on (Claude's writing of ``kind``, streamed), recording how long they
    took to reach the first that is ``finished``: the written report, before whatever
    the caller does with it."""
    started = time.monotonic()
    async for item in items:
        if finished(item):
            await record_timing(
                writing_stage(kind, whole_screener),
                writing_estimate(kind, whole_screener),
                time.monotonic() - started,
                main_variant(),
            )
        yield item


def search_timer() -> AbstractAsyncContextManager[None]:
    """Time the web search in the app against its estimate."""
    return timed(WEB_SEARCH_STAGE, WEB_SEARCH_SECONDS, main_variant())


def clear_timing_memory() -> None:
    """Forget the factors kept in memory, for tests."""
    _memory.clear()
