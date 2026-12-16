"""Routes Google Cloud calls, not people: left out of the API schema, and refused unless
the caller proves it is the expected service account.

``POST /internal/nightly-refresh`` is called by Cloud Scheduler every hour. It starts the
nightly refresh job only when some user's refresh is due, so the job does not start every
hour to find nothing to do (see :mod:`app.core.cloud_run`). On a server that bills, it
first reports to Stripe the refreshes' cost that subscriptions bill
(:func:`app.billing.stripe_api.report_usage`), so the job itself never needs Stripe's key.

The same call then runs the evening's automatic checks on lists of Claude's Picks that are
due (:func:`app.jobs.checks.run_due_checks`), within its deadline; they need no job. Then it
notes when it next has work (:mod:`app.db.hourly_work`), and the calls before that answer
from the cache without reading the database.

With ``NIGHTLY_BURSTS`` on, that hourly call starts the due refreshes in one-minute bursts
instead (:func:`app.jobs.nightly.start_burst_runs`), and starts the job only for scheduled
picks. ``POST /internal/nightly-tick``, called every minute, then sends each refresh's
bursts and starts the job to finish those whose bursts are done
(:func:`app.jobs.nightly.tick`). Each route checks a token made for its own audience.
"""

import logging
from datetime import datetime, timezone
from typing import Annotated

import stripe
from fastapi import APIRouter, Header, HTTPException, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import stripe_api
from app.core.cloud_run import JobStartError, run_job, verify_caller
from app.core.config import get_settings
from app.db import hourly_work, refresh_progress
from app.db.nightly import any_due
from app.db.background_picks import any_background_due
from app.db.scheduled_picks import any_picks_due
from app.db.session import get_sessionmaker
from app.models.nightly import NightlyTickResponse, NightlyTriggerResponse

logger = logging.getLogger(__name__)

NIGHTLY_TRIGGER_AUDIENCE: str = "pyqxel-nightly-trigger"
"""The audience Cloud Scheduler's identity token names (``--oidc-token-audience`` in
``deploy/cloud-run.sh``), so a token made for anything else is refused."""

NIGHTLY_TICK_AUDIENCE: str = "pyqxel-nightly-tick"
"""The audience of the once-a-minute tick's token, its own, so a token made for the hourly
call cannot be used on it, nor the other way around."""

router = APIRouter(prefix="/internal", include_in_schema=False)


@router.post("/nightly-refresh", response_model=NightlyTriggerResponse)
async def start_nightly_refresh(
    authorization: Annotated[str | None, Header()] = None,
) -> NightlyTriggerResponse:
    """Start the nightly refresh job if any user's refresh, or scheduled picks, are due,
    then run the automatic checks on picks that are due.

    Answers 404 when the server has no nightly job configured, 401 unless the call carries
    Cloud Scheduler's identity token, 503 when the database cannot be read, and 502 when
    Cloud Run does not start the job.
    """
    settings = get_settings()
    job = await _check_caller(authorization, NIGHTLY_TRIGGER_AUDIENCE)
    now = datetime.now(timezone.utc)
    if await hourly_work.is_quiet(now):
        # Nothing can be due before a moment still to come: the database is not read, so
        # Neon's compute, billed while awake, can stay asleep.
        return NightlyTriggerResponse(started=False, quiet=True)
    bursts_started = 0
    try:
        async with get_sessionmaker()() as session:
            if stripe_api.billing_enabled():
                await _report_usage(session)
                # Before the due check, so a refresh the top-up pays for runs this hour.
                await _top_up(session)
            if settings.nightly_bursts:
                from app.jobs import nightly

                # The bursts start here, and the minute's tick carries them on; the job is
                # started now only for scheduled picks.
                bursts_started = await nightly.start_burst_runs(now)
                if await refresh_progress.runs_in(session, refresh_progress.STAGES):
                    # In case the cache lost the mark while refreshes were in progress.
                    await nightly.mark_bursts_active()
                due = await any_picks_due(session, now) or await any_background_due(session)
            else:
                due = (
                    await any_due(session, now)
                    or await any_picks_due(session, now)
                    or await any_background_due(session)
                )
    except SQLAlchemyError as exc:
        logger.warning("The nightly check could not read the database: %s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The database cannot be read."
        ) from exc
    failure: HTTPException | None = None
    if due:
        try:
            await _start_job(job)
            logger.info("A nightly refresh or scheduled picks are due, so the job was started.")
        except HTTPException as exc:
            failure = exc
    # After the job has started, so the checks never hold up a refresh or scheduled picks.
    checks = await _run_checks(now)
    await _run_follows(now)
    await _note_next_work(now)
    if failure is not None:
        raise failure
    return NightlyTriggerResponse(started=due, bursts_started=bursts_started, checks=checks)


async def _note_next_work(now: datetime) -> None:
    """Keep when the hourly call next has work, so the calls before it read nothing; a
    failure is logged, and the next call does a full pass again."""
    try:
        async with get_sessionmaker()() as session:
            until = await hourly_work.next_work_at(session, now, stripe_api.billing_enabled())
        await hourly_work.set_quiet_until(now, until)
    except SQLAlchemyError as exc:
        logger.warning("When the hourly check next has work could not be read: %s", exc)


@router.post("/nightly-tick", response_model=NightlyTickResponse)
async def nightly_tick(
    authorization: Annotated[str | None, Header()] = None,
) -> NightlyTickResponse:
    """Send one burst of each nightly refresh in progress that is due one, end those that
    made no progress for half an hour, and start the nightly job to finish those whose
    bursts are done. While no refresh is in progress, it answers from the cache alone,
    without reading the database.

    Answers 404 unless the server runs refreshes in bursts with a nightly job configured,
    401 unless the call carries Cloud Scheduler's identity token made for this route, 503
    when the database cannot be read, and 502 when Cloud Run does not start the job.
    """
    if not get_settings().nightly_bursts:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    job = await _check_caller(authorization, NIGHTLY_TICK_AUDIENCE)
    from app.jobs import nightly

    try:
        done = await nightly.tick()
    except SQLAlchemyError as exc:
        logger.warning("The nightly tick could not read the database: %s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The database cannot be read."
        ) from exc
    if done.finishing:
        await _start_job(job)
        logger.info("%d refreshes' bursts are done, so the job was started.", done.finishing)
    return NightlyTickResponse(
        idle=done.idle, bursts=done.bursts, ended=done.ended, job_started=done.finishing > 0
    )


async def _check_caller(authorization: str | None, audience: str) -> str:
    """The nightly job's name, once the call is shown to come from Cloud Scheduler's account
    with a token made for ``audience``.

    Raises:
        HTTPException: 404 when the server has no nightly job configured, 401 when the
            token is missing, not Google's, expired, or made for anyone or anything else.
    """
    settings = get_settings()
    if settings.nightly_job is None or settings.nightly_trigger_caller is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    scheme, _, token = (authorization or "").partition(" ")
    if (
        scheme.lower() != "bearer"
        or not token
        or not await verify_caller(token, audience, settings.nightly_trigger_caller)
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not a recognized caller.")
    return settings.nightly_job


async def _start_job(job: str) -> None:
    """Start the nightly job.

    Raises:
        HTTPException: 502 when Cloud Run does not start it.
    """
    try:
        await run_job(job)
    except JobStartError as exc:
        logger.warning("The nightly refresh job was not started: %s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The job was not started.") from exc


async def _run_checks(now: datetime) -> int:
    """Run the evening's automatic checks on picks that are due; a failure is logged and
    the checks left run at the next call. Return how many runs were checked."""
    from app.jobs.checks import run_due_checks

    try:
        return await run_due_checks(now)
    except Exception as exc:  # Never stops the hourly call's other work.
        logger.warning("Automatic checks on picks did not run: %s", exc)
        return 0


async def _run_follows(now: datetime) -> int:
    """Bring portfolios that follow a list of picks up to the evening's closes, for the
    accounts with market data keys already stored; a failure is logged, and the app or
    the next evening brings them up to date. Return how many were written."""
    from app.jobs.follow import run_due_follows

    try:
        return await run_due_follows(now)
    except Exception as exc:  # Never stops the hourly call's other work.
        logger.warning("Followed portfolios were not brought up to date: %s", exc)
        return 0


async def _top_up(session: AsyncSession) -> None:
    """Make the automatic top-ups due; a failure is logged and tried next hour."""
    try:
        added = await stripe_api.run_auto_top_ups(session)
    except stripe.StripeError as exc:
        logger.warning("Automatic top-ups were not made: %s", exc)
        return
    if added:
        logger.info("Topped up %d accounts' credit automatically.", added)


async def _report_usage(session: AsyncSession) -> None:
    """Report subscriptions' usage to Stripe; a failure is logged and tried next hour."""
    try:
        reported = await stripe_api.report_usage(session)
    except stripe.StripeError as exc:
        logger.warning("Usage was not reported to Stripe: %s", exc)
        return
    if reported:
        logger.info("Reported %d refreshes' usage to Stripe.", reported)
