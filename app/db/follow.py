"""Storage of which saved portfolios keep in step with a list of Claude's Picks: the list
each one follows and the last trading day its holdings were set from, on the
``portfolios`` table. Every read selects only these few columns."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import Select, and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import market_day
from app.db.tables import PicksRecord, PortfolioRecord
from app.models.portfolio import default_portfolio_name


@dataclass(frozen=True)
class FollowRow:
    """One portfolio that follows a list."""

    user_id: str
    portfolio: int
    name: str
    picks_id: str
    made_at: datetime | None
    followed_on: date | None
    final_on: date | None

    @property
    def final(self) -> bool:
        """Whether its holdings were set on or after the list's end-of-period sales."""
        return (
            self.followed_on is not None
            and self.final_on is not None
            and self.followed_on >= self.final_on
        )

    def due(self, day: date) -> bool:
        """Whether the closes of ``day`` (the latest whose prices are ready) are newer
        than what it was set from, the list traded by then, and it is not final."""
        if self.final or (self.followed_on is not None and self.followed_on >= day):
            return False
        return self.made_at is None or market_day(self.made_at) <= day


def _rows_query() -> Select[str, int, str, str | None, datetime, date | None, date | None]:
    return select(
        PortfolioRecord.user_id,
        PortfolioRecord.portfolio,
        PortfolioRecord.name,
        PortfolioRecord.follows_picks_id,
        PicksRecord.created_at,
        PortfolioRecord.followed_on,
        PortfolioRecord.follow_final_on,
    ).outerjoin(PicksRecord, PicksRecord.id == PortfolioRecord.follows_picks_id)


def _row(values: tuple[Any, ...]) -> FollowRow:
    user_id, portfolio, name, picks_id, made_at, followed_on, final_on = values
    return FollowRow(user_id, portfolio, name, picks_id, made_at, followed_on, final_on)


async def followed(session: AsyncSession, user_id: str) -> list[FollowRow]:
    """``user_id``'s portfolios that follow a list, by number."""
    rows = await session.execute(
        _rows_query()
        .where(PortfolioRecord.user_id == user_id, PortfolioRecord.follows_picks_id.is_not(None))
        .order_by(PortfolioRecord.portfolio)
    )
    return [_row(tuple(values)) for values in rows]


async def due_follows(session: AsyncSession, day: date) -> list[FollowRow]:
    """Every account's portfolios whose holdings ``day``'s closes would bring up to date."""
    rows = await session.execute(
        _rows_query().where(
            PortfolioRecord.follows_picks_id.is_not(None),
            or_(
                PortfolioRecord.followed_on.is_(None),
                and_(
                    PortfolioRecord.followed_on < day,
                    or_(
                        PortfolioRecord.follow_final_on.is_(None),
                        PortfolioRecord.followed_on < PortfolioRecord.follow_final_on,
                    ),
                ),
            ),
        )
    )
    return [row for row in (_row(tuple(values)) for values in rows) if row.due(day)]


async def any_following(session: AsyncSession) -> bool:
    """Whether any portfolio still follows a list that is not final."""
    found = await session.scalar(
        select(PortfolioRecord.portfolio)
        .where(
            PortfolioRecord.follows_picks_id.is_not(None),
            or_(
                PortfolioRecord.followed_on.is_(None),
                PortfolioRecord.follow_final_on.is_(None),
                PortfolioRecord.followed_on < PortfolioRecord.follow_final_on,
            ),
        )
        .limit(1)
    )
    return found is not None


async def start_following(
    session: AsyncSession, user_id: str, picks_id: str, portfolios: Collection[int], final: date
) -> None:
    """Make each of ``portfolios`` follow the list ``picks_id``, from its next update."""
    for number in portfolios:
        record = await session.get(PortfolioRecord, (user_id, number))
        if record is None:
            record = PortfolioRecord(
                user_id=user_id, portfolio=number, name=default_portfolio_name(number)
            )
            session.add(record)
        record.follows_picks_id = picks_id
        record.followed_on = None
        record.follow_final_on = final
    await session.commit()


async def stop_following(
    session: AsyncSession,
    user_id: str,
    portfolios: Collection[int] | None = None,
    picks_id: str | None = None,
) -> None:
    """Stop ``user_id``'s ``portfolios`` (or those following ``picks_id``, or every one)
    following a list, leaving their holdings as they are."""
    conditions = [
        PortfolioRecord.user_id == user_id,
        PortfolioRecord.follows_picks_id.is_not(None),
    ]
    if portfolios is not None:
        conditions.append(PortfolioRecord.portfolio.in_(list(portfolios)))
    if picks_id is not None:
        conditions.append(PortfolioRecord.follows_picks_id == picks_id)
    await session.execute(
        update(PortfolioRecord)
        .where(*conditions)
        .values(follows_picks_id=None, followed_on=None, follow_final_on=None)
    )
    await session.commit()


async def mark_followed(
    session: AsyncSession, user_id: str, portfolio: int, picks_id: str, day: date
) -> None:
    """Note that ``portfolio`` was set from ``day``'s closes, while it still follows
    ``picks_id``."""
    await session.execute(
        update(PortfolioRecord)
        .where(
            PortfolioRecord.user_id == user_id,
            PortfolioRecord.portfolio == portfolio,
            PortfolioRecord.follows_picks_id == picks_id,
        )
        .values(followed_on=day)
    )
