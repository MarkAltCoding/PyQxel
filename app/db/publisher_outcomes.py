"""Which publishers' sites Claude outside the app can read, learned from the answers
pasted back.

Each completed article step adds, for every publisher's host its answers named, the
articles written up and those not read because the site blocked the fetch, a paywall
stood in the way, or the page was missing
(:data:`~app.models.outside_articles.SITE_REASONS`). An article refused
for too many requests says nothing of the site, and one never reached or left unread for
another reason says nothing either way, so neither is counted. Counts are kept by month
and summed over :data:`WINDOW_MONTHS`, so a site that starts working again is tried again
once its old failures age out.

A host with at least :data:`MIN_TRIES` counted over the window, :data:`FAILING_SHARE` of
them failures, is left out of new batches like the sites known never to work, its places
going to backups (:func:`failing_hosts`). Only host names and counts are stored: nothing
about who pasted an answer, or which articles.
"""

import json
import logging
from collections.abc import Mapping
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.core.cache import cache_get, cache_set
from app.core.clock import market_today
from app.db.session import get_sessionmaker
from app.db.tables import PublisherOutcomeRecord

logger = logging.getLogger(__name__)

WINDOW_MONTHS: int = 4
"""Months of counts weighed, this one included."""

MIN_TRIES: int = 20
"""Fewest articles, read or failed, before a host may be judged."""

FAILING_SHARE: float = 0.9
"""Share of a host's counted articles that must have failed for it to be left out."""

CACHE_KEY: str = "publishers:failing"
CACHE_SECONDS: float = 60 * 60
"""How long the hosts left out are reused before the counts are read again: one small read
an hour at most, whatever the number of batches made."""


def month_of(day: date) -> date:
    """The first day of ``day``'s month, which names its counts."""
    return day.replace(day=1)


def _window_start(today: date) -> date:
    month = month_of(today)
    total = month.year * 12 + month.month - 1 - (WINDOW_MONTHS - 1)
    return date(total // 12, total % 12 + 1, 1)


def _upsert(dialect: str, rows: list[dict[str, Any]]) -> Any:
    """An insert of ``rows`` that adds to a host's counts already there for the month."""
    from sqlalchemy.dialects import postgresql, sqlite

    insert = postgresql.insert if dialect == "postgresql" else sqlite.insert
    statement: Any = insert(PublisherOutcomeRecord).values(rows)
    table = PublisherOutcomeRecord
    return statement.on_conflict_do_update(
        index_elements=["host", "month"],
        set_={
            "read": table.read + statement.excluded.read,
            "failed": table.failed + statement.excluded.failed,
        },
    )


async def record_outcomes(counts: Mapping[str, tuple[int, int]], today: date | None = None) -> None:
    """Add ``counts`` (host -> articles read, articles failed) to this month's. A failure to
    store them is logged and never stops what the person is doing."""
    rows = [
        {
            "host": host[:253],
            "month": month_of(today or market_today()),
            "read": read,
            "failed": failed,
        }
        for host, (read, failed) in sorted(counts.items())
        if host and (read or failed)
    ]
    if not rows:
        return
    try:
        async with get_sessionmaker()() as session:
            await session.execute(_upsert(session.get_bind().dialect.name, rows))
            await session.commit()
    except SQLAlchemyError as exc:
        logger.warning("Publishers' outcomes could not be stored: %s", exc)


async def failing_hosts(today: date | None = None) -> frozenset[str]:
    """The publishers' hosts left out of new batches: those whose counts over
    :data:`WINDOW_MONTHS` reach :data:`MIN_TRIES`, :data:`FAILING_SHARE` of them failures.
    Reused for :data:`CACHE_SECONDS`; none while the database cannot be read."""
    cached = await cache_get(CACHE_KEY)
    if cached is not None:
        try:
            return frozenset(json.loads(cached))
        except ValueError:
            pass
    table = PublisherOutcomeRecord
    read, failed = func.sum(table.read), func.sum(table.failed)
    query = (
        select(table.host, read, failed)
        .where(table.month >= _window_start(today or market_today()))
        .group_by(table.host)
        .having(read + failed >= MIN_TRIES)
    )
    try:
        async with get_sessionmaker()() as session:
            rows = (await session.execute(query)).all()
    except SQLAlchemyError as exc:
        logger.warning("Publishers' outcomes could not be read: %s", exc)
        return frozenset()
    hosts = frozenset(
        host for host, reads, fails in rows if fails >= FAILING_SHARE * (reads + fails)
    )
    await cache_set(CACHE_KEY, json.dumps(sorted(hosts)), CACHE_SECONDS)
    return hosts
