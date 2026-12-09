"""Checks on a list of Claude's Picks: a run's checks, its automatic-check switch, and the
keys automatic checks run on. The checks themselves run in :mod:`app.jobs.checks`."""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Response, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.core.clock import market_today
from app.core.credentials import current_provider_keys
from app.core.security import CredentialsUnavailableError, encryption_available
from app.db.checks import (
    RunEndedError,
    active_runs,
    checks_of,
    mark_seen,
    set_automatic,
    settings_of,
    store_keys,
    stored_keys,
)
from app.db.picks import get_picks
from app.db.session import get_session
from app.models.checks import (
    AutomaticChecksSettings,
    AutomaticChecksStatus,
    PicksChecks,
)
from app.stats.picks_performance import ends_on

logger = logging.getLogger(__name__)

router = APIRouter()

Session = Annotated[AsyncSession, Depends(get_session)]


def _unavailable(exc: Exception) -> HTTPException:
    logger.warning("Checks could not be read or saved: %s", exc)
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The database is unavailable.")


def _no_list(picks_id: UUID) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"No picks with ID {picks_id}.")


@router.get(
    "/checks/keys",
    response_model=AutomaticChecksStatus,
    summary="The keys automatic checks on picks run on",
)
async def read_check_keys(session: Session, user: CurrentUser) -> AutomaticChecksStatus:
    """Say whether automatic checks have market data keys to run on (the nightly refresh's,
    scheduled picks', or ones stored for checks alone), whether this server can store
    keys, and how many lists have automatic checks on. Returns 503 when the database is
    unavailable."""
    try:
        keys = await stored_keys(session, user.id, decrypt=False)
        runs = await active_runs(session, user.id, market_today())
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc
    return AutomaticChecksStatus(available=encryption_available(), keys=keys.status(), runs=runs)


async def _checks(session: Session, user_id: str, picks_id: UUID) -> PicksChecks:
    """The run's checks and setting.

    Raises:
        HTTPException: 404 for unknown IDs and other accounts' picks.
        SQLAlchemyError: When the database cannot be read.
    """
    picks = await get_picks(session, user_id, picks_id)
    if picks is None:
        raise _no_list(picks_id)
    setting = await settings_of(session, user_id, picks_id)
    last = ends_on(picks)
    keys = await stored_keys(session, user_id, decrypt=False)
    return PicksChecks(
        picks_id=picks_id,
        automatic=setting is not None and setting.automatic,
        running=market_today() <= last,
        ends_on=last,
        checked_through=None if setting is None else setting.checked_through,
        last_checked_at=None if setting is None else setting.last_checked_at,
        last_notice=None if setting is None else setting.last_notice,
        available=encryption_available(),
        keys=keys.status(),
        checks=await checks_of(session, user_id, picks_id),
    )


@router.get(
    "/{picks_id}/checks",
    response_model=PicksChecks,
    summary="A stored list's checks and its automatic-check setting",
)
async def read_checks(picks_id: UUID, session: Session, user: CurrentUser) -> PicksChecks:
    """Return the list's checks, newest first (automatic ones only from evenings something
    was flagged), whether automatic checks are on, through which day they have read, and
    the keys they run on. Returns 404 for unknown IDs and other accounts' picks, and 503
    when the database is unavailable."""
    try:
        return await _checks(session, user.id, picks_id)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc


@router.put(
    "/{picks_id}/checks/automatic",
    response_model=PicksChecks,
    summary="Turn a list's automatic checks on or off",
)
async def switch_automatic_checks(
    picks_id: UUID,
    session: Session,
    user: CurrentUser,
    body: Annotated[AutomaticChecksSettings, Body()],
) -> PicksChecks:
    """Turn the list's automatic checks on or off while its holding period is running.
    Each trading evening they flag, with no AI, a stop-loss or profit target the day's
    prices reached and earnings, SEC filings, and news for its holdings, in the app and
    by email. They run on the market data keys already stored for the nightly refresh or
    scheduled picks; with none, and ``store_keys``, the request's market data keys are
    stored, encrypted (never the Anthropic key), and deleted once no list has checks on.
    With no keys at all, they read only keyless SEC filings. Turning the last one off
    deletes keys stored for checks alone.

    Returns 404 for unknown IDs and other accounts' picks, 409 when turning them on after
    the holding period ended, and 503 when the database is unavailable or keys must be
    stored and this server cannot store them.
    """
    try:
        picks = await get_picks(session, user.id, picks_id)
        if picks is None:
            raise _no_list(picks_id)
        today = market_today()
        if body.enabled and body.store_keys:
            stored = await stored_keys(session, user.id, decrypt=False)
            if not stored.providers:
                await store_keys(session, user.id, current_provider_keys())
        await set_automatic(session, user.id, picks_id, ends_on(picks), body.enabled, today)
        return await _checks(session, user.id, picks_id)
    except RunEndedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except CredentialsUnavailableError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "This server cannot store keys, so checks can read only SEC filings. Turn them on "
            "without storing keys.",
        ) from exc
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc


@router.post(
    "/{picks_id}/checks/{check_id}/seen",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Dismiss a check's notice on the list",
)
async def dismiss_check(
    picks_id: UUID, check_id: UUID, session: Session, user: CurrentUser
) -> Response:
    """Mark the check as seen, so its notice no longer shows on the list; it stays in the
    list's checks. Returns 404 for unknown checks and other accounts', and 503 when the
    database is unavailable."""
    try:
        found = await mark_seen(session, user.id, picks_id, check_id)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No check with ID {check_id}.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
