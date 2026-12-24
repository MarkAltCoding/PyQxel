"""Keeping saved portfolios in step with the lists of Claude's Picks that rebuilt them.

:func:`sync_follows` brings one account's portfolios up to the latest closes, on the keys
set for the task: the browser's when the app asks (``POST /picks/follow/sync``), or, each
trading evening, the market data keys the account already stored for its nightly refresh,
scheduled picks, or automatic checks (:func:`run_due_follows`, on the hourly call). No
keys are stored for it, and it never asks Claude. Each portfolio is written at most once
per trading day, priced from the stored price histories (only the days since are fetched).
"""

import asyncio
import logging
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timezone
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.api.auth import uses_restricted_sources
from app.core.credentials import use_provider_keys
from app.data import usage
from app.data.fetcher import DataFetchError
from app.db.checks import claude_checks_of, stored_keys
from app.db.follow import FollowRow, due_follows, mark_followed, stop_following
from app.db.holdings import replace_holdings
from app.db.picks import get_picks
from app.db.saved_state import load_key_plans
from app.db.session import get_sessionmaker
from app.db.users import get_user
from app.stats.checks import check_day
from app.stats.follow import FOLLOW_BENCHMARK, followable, followed_holdings, symbols_to_price

logger = logging.getLogger(__name__)

USERS_AT_ONCE: int = 4
"""Accounts brought up to date at the same time, each on its own keys."""

FOLLOW_SECONDS: float = 60.0
"""How long the hourly call spends on followed portfolios; the rest wait for the app or
the next evening."""


async def sync_follows(user_id: str, rows: list[FollowRow], day: date) -> list[int]:
    """Set each of ``user_id``'s portfolios in ``rows`` from its list as it stood at
    ``day``'s close; return the portfolios written. A list deleted, or one that can no
    longer be followed, stops its portfolios following it; one whose prices cannot be read
    is left for the next time.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: When the database cannot be read or written.
    """
    from app.api.v1.endpoints.picks import _closes

    by_list: dict[str, list[FollowRow]] = defaultdict(list)
    for row in rows:
        by_list[row.picks_id].append(row)
    written: list[int] = []
    for picks_id, members in by_list.items():
        async with get_sessionmaker()() as session:
            picks = await get_picks(session, user_id, UUID(picks_id))
            checks = (await claude_checks_of(session, user_id, [UUID(picks_id)])).get(picks_id, [])
        if picks is None or not followable(picks):
            async with get_sessionmaker()() as session:
                await stop_following(session, user_id, picks_id=picks_id)
            continue
        try:
            closes, bars = await _closes([picks], FOLLOW_BENCHMARK, symbols_to_price(checks))
        except DataFetchError as exc:
            logger.info("List %s could not be priced to follow: %s", picks_id, exc)
            continue
        found = await asyncio.to_thread(followed_holdings, picks, closes, bars, day, checks)
        if found is None:
            continue
        async with get_sessionmaker()() as session:
            for row in members:
                holdings = found.get(row.portfolio)
                if holdings is None:
                    continue
                await replace_holdings(session, user_id, holdings, row.portfolio)
                await mark_followed(session, user_id, row.portfolio, picks_id, day)
                await session.commit()
                written.append(row.portfolio)
    return written


async def run_due_follows(now: datetime | None = None, seconds: float = FOLLOW_SECONDS) -> int:
    """Bring every followed portfolio whose list has newer closes up to date, for the
    accounts that stored market data keys with a price key, ``USERS_AT_ONCE`` at a time for
    up to ``seconds``; return how many portfolios were written."""
    now = now or datetime.now(timezone.utc)
    day = check_day(now)
    async with get_sessionmaker()() as session:
        due = await due_follows(session, day)
    by_user: dict[str, list[FollowRow]] = defaultdict(list)
    for row in due:
        by_user[row.user_id].append(row)
    slots = asyncio.Semaphore(USERS_AT_ONCE)

    async def run(user_id: str, rows: list[FollowRow]) -> int:
        async with slots:
            async with get_sessionmaker()() as session:
                user = await get_user(session, user_id)
                plans = await load_key_plans(session, user_id)
                stored = await stored_keys(session, user_id)
            if user is None or not stored.status().prices:
                return 0  # The app brings it up to date when next opened.
            use_provider_keys(
                replace(
                    stored.keys,
                    restricted_sources=uses_restricted_sources(user),
                    admin=user.is_admin,
                    user_id=user_id,
                    plans=plans,
                )
            )
            written = await sync_follows(user_id, rows, day)
            await usage.flush()
            return len(written)

    # Each account is its own task, so the keys it sets are its own.
    tasks = [asyncio.create_task(run(user_id, rows)) for user_id, rows in by_user.items()]
    total = 0
    if tasks:
        done, pending = await asyncio.wait(tasks, timeout=seconds)
        for task in pending:
            task.cancel()
        for task in done:
            error = task.exception()
            if error is None:
                total += task.result()
            elif isinstance(error, SQLAlchemyError | DataFetchError):
                logger.warning("Followed portfolios were not brought up to date: %s", error)
            else:
                logger.warning("Following a list failed for an account: %s", error)
    return total
