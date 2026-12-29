"""Storage of Claude's Picks."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.version import __version__
from app.db.tables import (
    PicksCheckPromptRecord,
    PicksCheckRecord,
    PicksCheckSettingsRecord,
    PicksRecord,
    PortfolioRecord,
    as_utc,
    stated_effort,
)
from app.models.picks import PicksList, PicksResponse, PicksSummary, PicksTwin


def _response(record: PicksRecord) -> PicksResponse:
    return PicksResponse.model_validate(
        {
            **record.result,
            "id": record.id,
            "effort": stated_effort(record.effort),
            "app_version": record.app_version,
        }
    )


async def save_picks(
    session: AsyncSession,
    user_id: str,
    key: str,
    response: PicksResponse,
    requested_model: str,
    effort: str,
) -> PicksResponse:
    """Store ``response``, made for the request ``key`` of ``user_id``; return it with its
    ID.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: If the database cannot be written.
    """
    saved = response.model_copy(
        update={
            "id": uuid4(),
            "cached": False,
            "effort": stated_effort(effort),
            "app_version": __version__,
        }
    )
    profile = saved.context.profile
    session.add(
        PicksRecord(
            id=str(saved.id),
            user_id=user_id,
            created_at=saved.generated_at,
            request_key=key,
            requested_model=requested_model,
            effort=effort,
            model=saved.model,
            horizon=saved.context.horizon[:80],
            risk_tolerance=profile.risk_tolerance,
            headline=saved.report.headline,
            symbols=[pick.symbol for pick in saved.report.picks],
            app_version=__version__,
            result=saved.model_dump(mode="json", exclude={"id", "app_version"}),
        )
    )
    await session.commit()
    return saved


async def find_recent_picks(
    session: AsyncSession,
    user_id: str,
    key: str,
    requested_model: str,
    effort: str,
    since: datetime,
) -> PicksResponse | None:
    """The account's newest picks since ``since`` for the same request and settings."""
    record = await session.scalar(
        select(PicksRecord)
        .where(
            PicksRecord.user_id == user_id,
            PicksRecord.request_key == key,
            PicksRecord.requested_model == requested_model,
            PicksRecord.effort == effort,
            PicksRecord.created_at >= since,
        )
        .order_by(PicksRecord.created_at.desc())
        .limit(1)
    )
    return None if record is None else _response(record)


async def latest_picks(session: AsyncSession, user_id: str) -> PicksResponse | None:
    """The account's newest picks, whatever they were made for."""
    record = await session.scalar(
        select(PicksRecord)
        .where(PicksRecord.user_id == user_id)
        .order_by(PicksRecord.created_at.desc())
        .limit(1)
    )
    return None if record is None else _response(record)


async def get_picks(session: AsyncSession, user_id: str, picks_id: UUID) -> PicksResponse | None:
    """``user_id``'s stored picks with ``picks_id``, or ``None`` if they have none."""
    record = await session.get(PicksRecord, str(picks_id))
    return None if record is None or record.user_id != user_id else _response(record)


async def list_picks(session: AsyncSession, user_id: str, limit: int = 20) -> PicksList:
    """The account's stored lists of picks, newest first, without their reasons."""
    records = await session.scalars(
        select(PicksRecord)
        .where(PicksRecord.user_id == user_id)
        .order_by(PicksRecord.created_at.desc(), PicksRecord.id)
        .limit(limit)
    )
    return PicksList(
        items=[
            PicksSummary(
                id=UUID(record.id),
                generated_at=as_utc(record.created_at),
                horizon=record.horizon,
                risk_tolerance=record.risk_tolerance,
                model=record.model,
                effort=stated_effort(record.effort),
                headline=record.headline,
                symbols=list(record.symbols),
                app_version=record.app_version,
            )
            for record in records
        ]
    )


async def recent_picks(session: AsyncSession, user_id: str, limit: int = 20) -> list[PicksResponse]:
    """The account's stored lists of picks in full, newest first."""
    records = await session.scalars(
        select(PicksRecord)
        .where(PicksRecord.user_id == user_id)
        .order_by(PicksRecord.created_at.desc(), PicksRecord.id)
        .limit(limit)
    )
    return [_response(record) for record in records]


async def recent_horizons(
    session: AsyncSession, user_id: str, limit: int = 20
) -> list[tuple[UUID, float | None]]:
    """The ID and holding period in weeks of the account's newest stored lists, newest
    first, read from each list's context without loading the list itself, which holds its
    whole candidate table and articles. A period is ``None`` where a list does not record
    one."""
    rows = await session.execute(
        select(PicksRecord.id, PicksRecord.result[("context", "horizon_weeks")].as_float())
        .where(PicksRecord.user_id == user_id)
        .order_by(PicksRecord.created_at.desc(), PicksRecord.id)
        .limit(limit)
    )
    return [(UUID(picks_id), weeks) for picks_id, weeks in rows]


async def previous_twin(
    session: AsyncSession, user_id: str, horizon_weeks: float, limit: int = 20
) -> PicksTwin | None:
    """The score-only twin of the account's newest stored list held ``horizon_weeks``,
    among its newest ``limit``, read by JSON paths alone; ``None`` when that list has none
    stored (saved before twins were kept) or no list matches."""
    rows = await session.execute(
        select(
            PicksRecord.result[("context", "horizon_weeks")].as_float(),
            PicksRecord.result["twin"],
        )
        .where(PicksRecord.user_id == user_id)
        .order_by(PicksRecord.created_at.desc(), PicksRecord.id)
        .limit(limit)
    )
    for weeks, twin in rows:
        if weeks is not None and abs(weeks - horizon_weeks) < 1e-6:
            if not isinstance(twin, dict):
                return None
            try:
                return PicksTwin.model_validate(twin)
            except ValidationError:
                return None
    return None


async def stored_outcomes(
    session: AsyncSession, user_id: str, keys: Mapping[UUID, str]
) -> dict[UUID, object]:
    """Each list's stored outcome under its key in ``keys`` (one way of measuring it),
    read by its JSON path alone, never with the list itself; a list without one, or
    another account's, is left out."""
    found: dict[UUID, object] = {}
    by_key: dict[str, list[str]] = {}
    for picks_id, key in keys.items():
        by_key.setdefault(key, []).append(str(picks_id))
    for key, ids in by_key.items():
        rows = await session.execute(
            select(PicksRecord.id, PicksRecord.outcome[key]).where(
                PicksRecord.user_id == user_id, PicksRecord.id.in_(ids)
            )
        )
        for row_id, value in rows:
            if value is not None:
                found[UUID(row_id)] = value
    return found


async def save_outcome(
    session: AsyncSession, user_id: str, picks_id: UUID, key: str, value: dict[str, Any]
) -> None:
    """Keep ``value`` as the list's outcome under ``key``, beside its others: the outcome
    column alone is read and written, never the list.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: If the database cannot be written.
    """
    current = await session.scalar(
        select(PicksRecord.outcome).where(
            PicksRecord.id == str(picks_id), PicksRecord.user_id == user_id
        )
    )
    await session.execute(
        update(PicksRecord)
        .where(PicksRecord.id == str(picks_id), PicksRecord.user_id == user_id)
        .values(outcome={**(current or {}), key: value})
    )
    await session.commit()


async def forget_outcome(session: AsyncSession, picks_id: str) -> None:
    """Drop the list's stored outcome, so it is measured afresh: for a change to what it
    counts, such as a Claude check deleted. The caller commits."""
    await session.execute(
        update(PicksRecord).where(PicksRecord.id == picks_id).values(outcome=None)
    )


async def record_lists(
    session: AsyncSession,
    user_id: str,
    horizon_weeks: float | None = None,
    since: datetime | None = None,
    recurring_only: bool = False,
) -> list[tuple[UUID, datetime]]:
    """The ID and time made of every stored list a long record measures, oldest first:
    those held ``horizon_weeks`` (all when ``None``), made at or after ``since``, and with
    ``recurring_only``, only those made as part of a routine. Read from small columns and
    JSON paths, never the lists themselves."""
    weeks = PicksRecord.result[("context", "horizon_weeks")].as_float()
    recurring = PicksRecord.result[("context", "profile", "recurring")].as_boolean()
    query = select(PicksRecord.id, PicksRecord.created_at, weeks, recurring).where(
        PicksRecord.user_id == user_id
    )
    if since is not None:
        query = query.where(PicksRecord.created_at >= since)
    rows = await session.execute(query.order_by(PicksRecord.created_at, PicksRecord.id))
    return [
        (UUID(picks_id), as_utc(created))
        for picks_id, created, held, routine in rows
        if (horizon_weeks is None or (held is not None and abs(held - horizon_weeks) < 1e-6))
        and (not recurring_only or bool(routine))
    ]


async def saved_summaries(
    session: AsyncSession, user_id: str, limit: int = 20
) -> list[tuple[PicksSummary, float | None, bool]]:
    """The account's newest stored lists, newest first, from their small columns alone,
    each with its holding period in weeks (``None`` where it records none) and whether it
    was made as part of a routine (``recurring``)."""
    rows = await session.execute(
        select(
            PicksRecord.id,
            PicksRecord.created_at,
            PicksRecord.horizon,
            PicksRecord.risk_tolerance,
            PicksRecord.model,
            PicksRecord.effort,
            PicksRecord.headline,
            PicksRecord.symbols,
            PicksRecord.app_version,
            PicksRecord.result[("context", "horizon_weeks")].as_float(),
            PicksRecord.result[("context", "profile", "recurring")].as_boolean(),
        )
        .where(PicksRecord.user_id == user_id)
        .order_by(PicksRecord.created_at.desc(), PicksRecord.id)
        .limit(limit)
    )
    return [
        (
            PicksSummary(
                id=UUID(row[0]),
                generated_at=as_utc(row[1]),
                horizon=row[2],
                risk_tolerance=row[3],
                model=row[4],
                effort=stated_effort(row[5]),
                headline=row[6],
                symbols=list(row[7]),
                app_version=row[8],
            ),
            row[9],
            bool(row[10]),
        )
        for row in rows
    ]


async def made_at(session: AsyncSession, user_id: str, ids: Sequence[UUID]) -> dict[UUID, datetime]:
    """When each of the account's lists in ``ids`` was made; others are left out."""
    rows = await session.execute(
        select(PicksRecord.id, PicksRecord.created_at).where(
            PicksRecord.user_id == user_id, PicksRecord.id.in_([str(i) for i in ids])
        )
    )
    return {UUID(picks_id): as_utc(created) for picks_id, created in rows}


async def list_costs(
    session: AsyncSession, user_id: str, ids: Sequence[UUID]
) -> dict[UUID, tuple[str, float | None, float | None, float | None, float | None, bool, bool]]:
    """For each of the account's lists in ``ids``: the model recorded, what Claude cost
    (``usage.dollars``, ``None`` when not kept), its portfolio value, the amount asked,
    its holding period in weeks, whether it rebuilt a portfolio, and whether its prompt's
    articles were written up outside the app (``usage.articles_outside``), read by JSON
    paths alone."""
    rows = await session.execute(
        select(
            PicksRecord.id,
            PicksRecord.model,
            PicksRecord.result[("usage", "dollars")].as_float(),
            PicksRecord.result[("context", "portfolio_value")].as_float(),
            PicksRecord.result[("context", "profile", "amount")].as_float(),
            PicksRecord.result[("context", "horizon_weeks")].as_float(),
            PicksRecord.result[("context", "rebuild")].as_boolean(),
            PicksRecord.result[("usage", "articles_outside")].as_boolean(),
        ).where(PicksRecord.user_id == user_id, PicksRecord.id.in_([str(i) for i in ids]))
    )
    return {
        UUID(row[0]): (row[1], row[2], row[3], row[4], row[5], bool(row[6]), bool(row[7]))
        for row in rows
    }


async def delete_picks(session: AsyncSession, user_id: str, picks_id: UUID) -> bool:
    """Delete ``user_id``'s stored picks with ``picks_id``, and their checks; return whether
    they existed."""
    record = await session.get(PicksRecord, str(picks_id))
    if record is None or record.user_id != user_id:
        return False
    # Explicitly, since SQLite does not enforce the foreign keys' cascades.
    for table in (PicksCheckRecord, PicksCheckPromptRecord, PicksCheckSettingsRecord):
        await session.execute(delete(table).where(table.picks_id == record.id))
    # Portfolios that followed it keep their holdings and stop following.
    await session.execute(
        update(PortfolioRecord)
        .where(PortfolioRecord.user_id == user_id, PortfolioRecord.follows_picks_id == record.id)
        .values(follows_picks_id=None, followed_on=None, follow_final_on=None)
    )
    await session.delete(record)
    await session.commit()
    return True
