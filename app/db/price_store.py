"""Each user's stored daily price history, fetched on their own keys and kept for them alone.

A page or backtest asking for a symbol's daily bars is served from here when the stored
bars are fresh and reach back far enough, so it costs no request on the user's plan; when
they are stale, only the days since are fetched. Rows hold a frame as compressed JSON
(serialized by :mod:`app.data.fetcher`); this module only stores and reads them.

The providers' terms, as ``docs/data-sources.md`` records them, allow keeping data for the
key owner's own personal use but not showing it to anyone else, so rows are keyed by user
and read only for that user's requests, and only while they send a key for the provider
that served them. Rows unread for :data:`UNREAD_DAYS` are deleted, and so is everything
when the user deletes the account or chooses to in Settings.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.db.tables import StoredHistoryRecord, as_utc

logger = logging.getLogger(__name__)

UNREAD_DAYS: int = 30
"""Days a stored history is kept without being read."""


@dataclass(frozen=True)
class StoredHistory:
    """A stored history and what is known about it."""

    provider: str
    symbol: str
    requested_from: date
    first_day: date
    last_day: date
    bars: int
    notice: str | None
    fetched_at: datetime
    data: bytes


@dataclass(frozen=True)
class StoreSummary:
    """How much price history is stored for a user."""

    symbols: int
    histories: int
    bytes: int
    oldest_fetch: datetime | None


async def load_histories(
    session: AsyncSession,
    user_id: str,
    symbol: str,
    providers: Sequence[str],
    known: Mapping[str, StoredHistory] | None = None,
) -> dict[str, StoredHistory]:
    """``user_id``'s stored histories of ``symbol`` from each of ``providers``.

    A history in ``known`` (one read earlier) that is still the one stored, fetched at the
    same moment, comes back as it was, without its bars being read again: they are tens of
    kilobytes, and every byte read crosses the network to the database.
    """
    if not providers:
        return {}
    table = StoredHistoryRecord
    rows = await session.execute(
        select(
            table.provider,
            table.requested_from,
            table.first_day,
            table.last_day,
            table.bars,
            table.notice,
            table.fetched_at,
        ).where(table.user_id == user_id, table.symbol == symbol, table.provider.in_(providers))
    )
    found: dict[str, StoredHistory] = {}
    unread: list[str] = []
    for provider, requested_from, first_day, last_day, bars, notice, fetched_at in rows:
        history = StoredHistory(
            provider=provider,
            symbol=symbol,
            requested_from=requested_from,
            first_day=first_day,
            last_day=last_day,
            bars=bars,
            notice=notice,
            fetched_at=as_utc(fetched_at),
            data=b"",
        )
        held = (known or {}).get(provider)
        if held is not None and replace(held, data=b"") == history:
            found[provider] = held
        else:
            found[provider] = history
            unread.append(provider)
    if unread:
        blobs = await session.execute(
            select(table.provider, table.data).where(
                table.user_id == user_id, table.symbol == symbol, table.provider.in_(unread)
            )
        )
        for provider, data in blobs:
            found[provider] = replace(found[provider], data=data)
    return found


async def mark_read(session: AsyncSession, user_id: str, provider: str, symbol: str) -> None:
    """Note that a stored history was just used, so it is not deleted as unread: one
    ``UPDATE``, which reads nothing back."""
    await session.execute(
        update(StoredHistoryRecord)
        .where(
            StoredHistoryRecord.user_id == user_id,
            StoredHistoryRecord.provider == provider,
            StoredHistoryRecord.symbol == symbol,
        )
        .values(read_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def save_history(session: AsyncSession, user_id: str, history: StoredHistory) -> None:
    """Store ``history`` for ``user_id``, replacing the one from the same provider, and
    delete the user's histories left unread for :data:`UNREAD_DAYS`."""
    now = datetime.now(UTC)
    # The bars it replaces are not read: they would only be overwritten.
    record = await session.get(
        StoredHistoryRecord,
        (user_id, history.provider, history.symbol),
        options=[defer(StoredHistoryRecord.data)],
    )
    if record is None:
        record = StoredHistoryRecord(
            user_id=user_id, provider=history.provider, symbol=history.symbol
        )
        session.add(record)
    record.requested_from = history.requested_from
    record.first_day = history.first_day
    record.last_day = history.last_day
    record.bars = history.bars
    record.notice = history.notice
    record.fetched_at = history.fetched_at
    record.read_at = now
    record.data = history.data
    await session.execute(
        delete(StoredHistoryRecord).where(
            StoredHistoryRecord.user_id == user_id,
            StoredHistoryRecord.read_at < now - timedelta(days=UNREAD_DAYS),
        )
    )
    await session.commit()


async def store_summary(session: AsyncSession, user_id: str) -> StoreSummary:
    """How many symbols' histories are stored for ``user_id``, and their size."""
    row = (
        await session.execute(
            select(
                func.count(func.distinct(StoredHistoryRecord.symbol)),
                func.count(),
                func.coalesce(func.sum(func.length(StoredHistoryRecord.data)), 0),
                func.min(StoredHistoryRecord.fetched_at),
            ).where(StoredHistoryRecord.user_id == user_id)
        )
    ).one()
    oldest = row[3]
    return StoreSummary(
        symbols=int(row[0]),
        histories=int(row[1]),
        bytes=int(row[2]),
        oldest_fetch=None if oldest is None else as_utc(oldest),
    )


async def delete_histories(session: AsyncSession, user_id: str) -> int:
    """Delete every history stored for ``user_id``; return how many there were."""
    result = await session.execute(
        delete(StoredHistoryRecord).where(StoredHistoryRecord.user_id == user_id)
    )
    await session.commit()
    return int(getattr(result, "rowcount", 0) or 0)
