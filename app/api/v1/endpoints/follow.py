"""Routes that keep saved portfolios in step with the lists of Claude's Picks that rebuilt
them (``/picks/follow``)."""

import logging
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.core.clock import market_day
from app.db.follow import followed, start_following, stop_following
from app.db.picks import get_picks
from app.db.session import get_session
from app.jobs.follow import sync_follows
from app.models.follow import FollowedPortfolio, FollowRequest, FollowStatus
from app.stats.checks import check_day
from app.stats.follow import final_on, followable

logger = logging.getLogger(__name__)

router = APIRouter()

Session = Annotated[AsyncSession, Depends(get_session)]

NOT_FOLLOWABLE: str = (
    "Only a list that rebuilt one portfolio, or several with a plan for each account, can "
    "keep them in step: this one made no rebuild, was made before the portfolios were "
    "recorded, or planned its accounts as one."
)


def _unavailable(exc: Exception) -> HTTPException:
    logger.warning("Followed portfolios could not be read or saved: %s", exc)
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The database is unavailable.")


async def _status(session: AsyncSession, user_id: str, updated: Sequence[int] = ()) -> FollowStatus:
    return FollowStatus(
        portfolios=[
            FollowedPortfolio(
                portfolio=row.portfolio,
                name=row.name,
                picks_id=UUID(row.picks_id),
                made_at=None if row.made_at is None else market_day(row.made_at),
                followed_on=row.followed_on,
                final=row.final,
            )
            for row in await followed(session, user_id)
        ],
        updated=list(updated),
    )


@router.get(
    "/follow",
    response_model=FollowStatus,
    summary="Your portfolios that keep in step with a list of picks",
)
async def read_follows(session: Session, user: CurrentUser) -> FollowStatus:
    """Every saved portfolio whose holdings follow a list of Claude's Picks that rebuilt
    it. Returns 503 when the database is unavailable."""
    try:
        return await _status(session, user.id)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc


@router.post(
    "/follow/sync",
    response_model=FollowStatus,
    summary="Bring followed portfolios up to the latest closes",
)
async def sync_followed(session: Session, user: CurrentUser) -> FollowStatus:
    """Set each followed portfolio's holdings from its list as it stood at the latest
    close whose prices are ready, on the request's market data keys: its fills, exits, and
    Claude checks applied, at most once a trading day (a portfolio already set from that
    close is left as it is). Returns 503 when the database is unavailable."""
    day = check_day(datetime.now(timezone.utc))
    try:
        rows = [row for row in await followed(session, user.id) if row.due(day)]
        updated = await sync_follows(user.id, rows, day) if rows else []
        return await _status(session, user.id, updated)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc


@router.put(
    "/{picks_id}/follow",
    response_model=FollowStatus,
    summary="Keep a list's portfolios in step with it, or stop",
)
async def switch_follow(
    picks_id: UUID,
    session: Session,
    user: CurrentUser,
    request: Annotated[FollowRequest, Body()],
) -> FollowStatus:
    """With ``on``, make the portfolios the list rebuilt follow it (in place of any list
    they followed); call ``/picks/follow/sync`` to write them. Without, stop them
    following it, leaving their holdings as they are. Returns 404 when there is no such
    list, 409 when it cannot be followed (no rebuild, a list from before the portfolios
    were recorded, or several accounts planned as one), and 503 when the database is
    unavailable."""
    try:
        picks = await get_picks(session, user.id, picks_id)
        if picks is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"No picks with ID {picks_id}.")
        if request.on:
            if not followable(picks):
                raise HTTPException(status.HTTP_409_CONFLICT, NOT_FOLLOWABLE)
            await start_following(
                session, user.id, str(picks_id), picks.context.portfolios, final_on(picks)
            )
        else:
            await stop_following(session, user.id, picks_id=str(picks_id))
        return await _status(session, user.id)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc
