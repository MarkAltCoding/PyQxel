"""Counting the emails PyQxel sends, so it stays under its mail provider's daily limit.

Gmail lets an account send about 500 emails over any 24 hours, and stops it for up to a
day beyond that. Every email is counted here, in the database, so the count is shared by
every server instance and kept through deploys. Emails someone asks for (a sign-in link,
a recovery email, a refund request) stop at :data:`ASKED_PER_DAY`, leaving room below
:data:`ALL_PER_DAY` for the security notices that follow what people do.

When the mail server refuses PyQxel itself (its sign-in, or its limit), email is marked
down for :data:`DOWN_FOR` in ``app_settings``, so every instance answers at once that it
cannot send, instead of saying an email is on its way.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.app_settings import set_setting
from app.db.tables import AppSettingRecord, SentEmailRecord

ASKED_PER_DAY: int = 350
"""Emails someone asks for that may be sent over any 24 hours."""

ALL_PER_DAY: int = 450
"""Emails of every kind that may be sent over any 24 hours, under Gmail's 500."""

WINDOW: timedelta = timedelta(hours=24)
"""How far back the count reaches, as Gmail's does."""

KEPT: timedelta = timedelta(days=2)
"""How long a sent email's row is kept."""

DOWN_FOR: timedelta = timedelta(hours=1)
"""How long email stays off after the mail server refuses PyQxel itself."""

DOWN_UNTIL: str = "email_down_until"
"""The ``app_settings`` row holding when email may be tried again, as ISO 8601."""


async def reserve(session: AsyncSession, kind: str, limit: int) -> bool:
    """Count one email of ``kind``, unless ``limit`` were sent in the last day already.

    The row is written before counting, so two instances at the limit cannot both slip
    under it, and taken back when it is over."""
    now = datetime.now(timezone.utc)
    await session.execute(delete(SentEmailRecord).where(SentEmailRecord.sent_at < now - KEPT))
    record = SentEmailRecord(sent_at=now, kind=kind)
    session.add(record)
    await session.flush()
    sent = await session.scalar(
        select(func.count())
        .select_from(SentEmailRecord)
        .where(SentEmailRecord.sent_at > now - WINDOW)
    )
    if (sent or 0) > limit:
        await session.delete(record)
        await session.commit()
        return False
    await session.commit()
    return True


async def down_until(session: AsyncSession) -> datetime | None:
    """When email may be tried again, while it is marked down; otherwise ``None``."""
    record = await session.get(AppSettingRecord, DOWN_UNTIL)
    if record is None or not isinstance(record.value, str):
        return None
    try:
        until = datetime.fromisoformat(record.value)
    except ValueError:
        return None
    return until if until > datetime.now(timezone.utc) else None


async def mark_down(session: AsyncSession) -> datetime:
    """Stop email for :data:`DOWN_FOR`; returns when it may be tried again."""
    until = datetime.now(timezone.utc) + DOWN_FOR
    await set_setting(session, DOWN_UNTIL, until.isoformat())
    return until
