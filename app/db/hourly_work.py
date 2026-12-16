"""When the hourly call (``POST /internal/nightly-refresh``) next has work, so it can answer
from the cache until then without reading the database, and Neon's compute, billed by the
hour it is awake, can sleep.

The hourly call starts due refreshes and scheduled picks, picks up background picks, runs
the evening's automatic checks, and reports usage and makes automatic top-ups on Stripe.
After each full pass it works out the earliest moment any of that can next be due
(:func:`next_work_at`) and keeps it in the shared cache (:func:`set_quiet_until`); until then
it does nothing (:func:`is_quiet`). The quiet never lasts longer than
:data:`MOST_QUIET`.

Anything written that could bring work sooner, such as a changed refresh or picks
schedule, a background list asked for, automatic checks switched on, or a charge or
billing setting, ends the quiet at once: every commit that touched one of
:data:`WATCHED_TABLES` clears the mark (:func:`_note_changes`). Without a shared cache (no
Redis, or Redis down) the call is never quiet, so nothing waits for want of the mark.
"""

import asyncio
import logging
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ORMExecuteState, Session

from app.core.cache import cache_get, cache_set, cache_shared
from app.db.background_picks import any_background_due
from app.db.billing import (
    _aware,
    due_auto_top_ups,
    pending_auto_top_ups,
    refresh_paid_for,
    unreported_usage,
)
from app.db.checks import due_settings
from app.db.follow import any_following
from app.db.nightly import _runs, next_run_at, schedule_of
from app.db.refresh_progress import STAGES, runs_in
from app.db.scheduled_picks import next_picks_at
from app.db.tables import (
    BackgroundPicksRecord,
    BillingAccountRecord,
    BillingEntryRecord,
    NightlyRefreshRecord,
    PicksCheckSettingsRecord,
    PortfolioRecord,
    ScheduledPicksRecord,
)
from app.models.billing import AUTO_TOP_UP_GAP_HOURS
from app.stats.checks import check_day
from app.stats.schedule import is_trading_day, session_ready

logger = logging.getLogger(__name__)

QUIET_KEY: str = "nightly:hourly-quiet-until"
"""The cache key holding when the hourly call next has work, as an ISO moment; empty once
something that could bring work sooner was written."""

MOST_QUIET: timedelta = timedelta(hours=6)
"""The longest the hourly call stays quiet, so a change the cache did not hear of (as one
the nightly job wrote without Redis) still waits no more than a few hours."""

WATCHED_TABLES: frozenset[str] = frozenset(
    table.__tablename__
    for table in (
        NightlyRefreshRecord,
        ScheduledPicksRecord,
        BackgroundPicksRecord,
        PicksCheckSettingsRecord,
        PortfolioRecord,
        BillingEntryRecord,
        BillingAccountRecord,
    )
)
"""The tables whose changes can bring the hourly call's work sooner."""

CHANGED: str = "pyqxel.hourly-work-changed"
"""Where a session notes, in ``session.info``, that it wrote a watched table."""

_clearing: set["asyncio.Task[None]"] = set()
"""Marks being cleared after commits, kept until done (:func:`settle`)."""


def _watched(tables: Iterable[str]) -> bool:
    return any(name in WATCHED_TABLES for name in tables)


@event.listens_for(Session, "after_flush")
def _flushed(session: Session, context: object) -> None:
    rows = [*session.new, *session.dirty, *session.deleted]
    if _watched(getattr(getattr(row, "__table__", None), "name", "") for row in rows):
        session.info[CHANGED] = True


@event.listens_for(Session, "do_orm_execute")
def _executed(state: ORMExecuteState) -> None:
    # Bulk UPDATE, DELETE, and INSERT statements write without flushing objects.
    if not (state.is_update or state.is_delete or state.is_insert):
        return
    table = getattr(state.statement, "table", None)
    if table is not None and _watched([getattr(table, "name", "")]):
        state.session.info[CHANGED] = True


@event.listens_for(Session, "after_commit")
def _note_changes(session: Session) -> None:
    """Once a commit wrote a watched table, clear the quiet mark, so the next hourly call
    looks for the work it may have brought."""
    if not session.info.pop(CHANGED, False):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_clear())
    _clearing.add(task)
    task.add_done_callback(_clearing.discard)


@event.listens_for(Session, "after_rollback")
def _rolled_back(session: Session) -> None:
    session.info.pop(CHANGED, None)


async def _clear() -> None:
    await cache_set(QUIET_KEY, "", MOST_QUIET.total_seconds())


async def settle() -> None:
    """Wait for the marks being cleared after earlier commits, so a mark set next is not
    cleared by one of them."""
    while _clearing:
        await asyncio.gather(*list(_clearing), return_exceptions=True)


async def is_quiet(now: datetime) -> bool:
    """Whether the hourly call has no work before a moment still to come, as the shared
    cache says; never without a shared cache."""
    if not cache_shared():
        return False
    found = await cache_get(QUIET_KEY)
    if not found:
        return False
    try:
        until = datetime.fromisoformat(found)
    except ValueError:
        return False
    return now < until


async def set_quiet_until(now: datetime, until: datetime | None) -> None:
    """Keep ``until`` (at most :data:`MOST_QUIET` from ``now``) as when the hourly call next
    has work, once the clearing of earlier marks has finished; nothing when ``until`` is
    not after ``now``."""
    await settle()
    if until is None or until <= now:
        return
    until = min(until, now + MOST_QUIET)
    await cache_set(QUIET_KEY, until.isoformat(), (until - now).total_seconds())


def _next_check_evening(day: date) -> datetime:
    """When the trading session after ``day`` has its closing prices ready."""
    following = day + timedelta(days=1)
    while not is_trading_day(following):
        following += timedelta(days=1)
    return session_ready(following)


async def next_work_at(session: AsyncSession, now: datetime, billing: bool) -> datetime | None:
    """The earliest moment the hourly call may next have work: ``now`` when some is still
    waiting (a refresh in progress, background picks, automatic checks, or, with
    ``billing``, usage to report or a top-up due or processing), else the soonest of every
    paid-for refresh's and every schedule's next run, the next evening's automatic checks,
    and the next top-up retry. ``None`` when nothing is ever due."""
    if await runs_in(session, STAGES) or await any_background_due(session):
        return now
    day = check_day(now)
    if await due_settings(session, day):
        return now
    moments: list[datetime] = []
    active_checks = await session.scalar(
        select(PicksCheckSettingsRecord.picks_id)
        .where(PicksCheckSettingsRecord.automatic.is_(True))
        .limit(1)
    )
    if active_checks is not None or await any_following(session):
        moments.append(_next_check_evening(day))
    for record in list(await session.scalars(select(NightlyRefreshRecord))):
        runs = await _runs(session, record.user_id)
        started = _aware(runs[0].started_at) if runs else None
        moment = next_run_at(
            record.refresh_time, record.time_zone, now, started, schedule_of(record)
        )
        if moment is None:
            continue
        # One due now but not paid for waits for credit, whose purchase is a watched write.
        if moment <= now and not await refresh_paid_for(session, record.user_id):
            continue
        moments.append(moment)
    for picks in list(await session.scalars(select(ScheduledPicksRecord))):
        for which in ("weekly", "monthly"):
            found = next_picks_at(which, picks, now)
            if found is not None:
                moments.append(found)
    if billing:
        if (
            await unreported_usage(session)
            or await pending_auto_top_ups(session)
            or await due_auto_top_ups(session, now)
        ):
            return now
        gap = timedelta(hours=AUTO_TOP_UP_GAP_HOURS)
        tried = await session.scalars(
            select(BillingAccountRecord.auto_top_up_at).where(
                BillingAccountRecord.auto_top_up.is_(True),
                BillingAccountRecord.auto_top_up_at.is_not(None),
            )
        )
        retries = (_aware(last) + gap for last in tried if last is not None)
        moments.extend(moment for moment in retries if moment > now)
    return min(moments, default=None)
