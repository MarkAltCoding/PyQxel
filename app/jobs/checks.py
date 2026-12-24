"""Automatic checks on runs of Claude's Picks, once each trading evening.

The hourly ``/internal/nightly-refresh`` call runs them (:func:`run_due_checks`) once the
day's prices are ready (:func:`app.stats.checks.check_day`), whether or not anyone has a
screener refresh: they read only the run's few holdings, on the market data keys stored
for no-browser work (:func:`app.db.checks.stored_keys`) and keyless SEC EDGAR, with no
Anthropic call, a few dozen requests a run. Nothing is billed.

Each run's check flags an exit (stop-loss or profit target) the prices reached since the
last check, by replaying the run's orders as its performance does, and events for each
holding: earnings within a week, a material SEC filing, and company news. A check is kept,
shown as a notice on the run, and emailed only on an evening something was flagged. Run
it by hand with ``python -m app.jobs.checks``.
"""

import argparse
import asyncio
import html
import logging
import time
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.api.auth import uses_restricted_sources
from app.api.mail import deliver_later
from app.api.v1.endpoints.picks import _closes
from app.core.clock import MARKET_ZONE, market_day
from app.core.config import get_settings
from app.core.credentials import use_provider_keys
from app.core.email import Email, email_sender, site_url
from app.core.redact import install_log_redaction
from app.data import usage
from app.data.alternative import fetch_company_filings
from app.data.fetcher import DataFetchError
from app.data.news import NewsFetchError, fetch_company_news
from app.data.sec_edgar import cik_for, edgar_client
from app.data.signals import fetch_next_earnings_dates
from app.db.checks import (
    StoredKeys,
    drop_unneeded_keys,
    due_settings,
    flagged_keys,
    key_holders,
    mark_emailed,
    save_check,
    stored_keys,
)
from app.db.picks import get_picks
from app.db.saved_state import load_key_plans
from app.db.session import close_database, get_sessionmaker, init_db
from app.db.tables import PicksCheckSettingsRecord, as_utc
from app.db.users import User, get_user
from app.models.checks import CheckFlag, PicksCheck
from app.models.picks import PickPerformance, PicksBenchmark, PicksResponse
from app.stats.checks import (
    EARNINGS_AHEAD_DAYS,
    EVENT_ADVICE,
    SERIOUS_ADVICE,
    check_day,
    earnings_flag,
    exit_flags,
    filing_flags,
    serious_first,
    news_flags,
    summary,
)
from app.stats.picks_performance import first_session, start_day, track

logger = logging.getLogger(__name__)

USERS_AT_ONCE: int = 4
"""Users checked at the same time, each on their own keys."""

CHECKS_SECONDS: float = 120.0
"""How long the hourly call spends on checks; what is left runs at the next call."""

BENCHMARK: PicksBenchmark = "SPY"
"""The benchmark the replay measures against, which the exits do not depend on."""

NO_PRICE_KEY: str = (
    "No key that gives daily prices is stored, so stops and targets could not be checked."
)

EXITS = ("stop_loss", "take_profit")


@dataclass(frozen=True)
class Flagged:
    """A run whose check flagged something this evening."""

    picks: PicksResponse
    check: PicksCheck


async def run_due_checks(now: datetime | None = None, seconds: float = CHECKS_SECONDS) -> int:
    """Check every run with automatic checks on that has not been checked through the
    latest session whose prices are ready, ``USERS_AT_ONCE`` users at a time for up to
    ``seconds``, then delete the keys stored for checks alone that no run needs any more;
    return how many runs were checked."""
    now = now or datetime.now(timezone.utc)
    day = check_day(now)
    async with get_sessionmaker()() as session:
        due = await due_settings(session, day)
    by_user: dict[str, list[PicksCheckSettingsRecord]] = {}
    for record in due:
        by_user.setdefault(record.user_id, []).append(record)
    slots = asyncio.Semaphore(USERS_AT_ONCE)

    async def run(user_id: str, records: list[PicksCheckSettingsRecord]) -> int:
        async with slots:
            return await _check_user(user_id, records, day, now)

    # Each user is its own task, so the keys it sets are its own.
    tasks = [asyncio.create_task(run(user_id, records)) for user_id, records in by_user.items()]
    checked = 0
    if tasks:
        done, pending = await asyncio.wait(tasks, timeout=seconds)
        for task in pending:
            task.cancel()
        for task in done:
            if task.exception() is None:
                checked += task.result()
            else:
                logger.warning("Automatic checks failed for a user: %s", task.exception())
    async with get_sessionmaker()() as session:
        for user_id in await key_holders(session):
            await drop_unneeded_keys(session, user_id, market_day(now))
    return checked


async def _check_user(
    user_id: str, records: list[PicksCheckSettingsRecord], day: date, now: datetime
) -> int:
    """Check ``user_id``'s due runs on their stored keys, and email what was flagged."""
    async with get_sessionmaker()() as session:
        user = await get_user(session, user_id)
        plans = await load_key_plans(session, user_id)
        stored = await stored_keys(session, user_id)
    if user is None:
        return 0
    use_provider_keys(
        replace(
            stored.keys,
            restricted_sources=uses_restricted_sources(user),
            admin=user.is_admin,
            user_id=user_id,
            plans=plans,
        )
    )
    flagged: list[Flagged] = []
    for record in records:
        try:
            found = await check_run(record, day, now, stored)
        except SQLAlchemyError as exc:
            logger.warning("Run %s could not be checked: %s", record.picks_id, exc)
            continue
        if found is not None:
            flagged.append(found)
    if flagged:
        await _send(user, flagged)
    await usage.flush()
    return len(records)


def _held(picks: PicksResponse, performances: list[PickPerformance] | None) -> list[str]:
    """The symbols the run holds or is still buying: each pick, or the alternative bought in
    its place; every pick when it could not be priced."""
    if performances is None:
        return [pick.symbol for pick in picks.report.picks]
    return list(
        dict.fromkeys(
            pick.switched_to or pick.symbol
            for pick in performances
            if pick.status in ("held", "waiting", "unpriced")
        )
    )


def _funds(picks: PicksResponse) -> set[str]:
    """The run's ETFs and funds, which have no earnings or SEC filings of their own."""
    return {pick.symbol for pick in picks.report.picks if pick.kind == "etf"} | {
        stock.symbol for stock in picks.securities if stock.asset_type == "etf"
    }


async def holding_events(
    symbols: list[str], since_day: date, since: datetime, today: date, last_day: date
) -> tuple[list[CheckFlag], list[str]]:
    """Earnings, SEC filings, and news flags for ``symbols``, and what could not be read."""
    flags: list[CheckFlag] = []
    notes: list[str] = []
    if not symbols:
        return flags, notes
    dates = await fetch_next_earnings_dates(symbols, today, EARNINGS_AHEAD_DAYS)
    for symbol in symbols:
        flag = earnings_flag(symbol, dates.get(symbol), today, last_day)
        if flag is not None:
            flags.append(flag)
    try:
        client = edgar_client()
    except DataFetchError as exc:
        notes.append(f"SEC filings could not be read: {exc}")
    else:
        async with client:
            for symbol in symbols:
                try:
                    filings = await fetch_company_filings(
                        await cik_for(symbol, client), since_day, client
                    )
                except Exception as exc:  # A symbol EDGAR does not list has no filings.
                    logger.info("No SEC filings for %s's check: %s", symbol, exc)
                    continue
                flags.extend(filing_flags(symbol, filings, since_day))
    unread = 0
    for symbol in symbols:
        try:
            news = await fetch_company_news(symbol, days=max(2, (today - since_day).days + 1))
        except NewsFetchError as exc:
            logger.info("No news for %s's check: %s", symbol, exc)
            unread += 1
            continue
        flags.extend(news_flags(symbol, news.articles, since))
    if unread == len(symbols):
        notes.append("Company news could not be read on the keys stored.")
    return flags, notes


async def check_run(
    record: PicksCheckSettingsRecord, day: date, now: datetime, stored: StoredKeys
) -> Flagged | None:
    """Check one run through ``day`` (or its own last day) on the keys set for the task,
    store the check when it flagged something, and move the run's marks on; return the
    run and its check when something was flagged.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: When the database cannot be read or written.
    """
    async with get_sessionmaker()() as session:
        picks = await get_picks(session, record.user_id, UUID(record.picks_id))
        seen = await flagged_keys(session, record.picks_id)
    if picks is None:
        return None
    last = min(day, record.ends_on)
    if last < first_session(picks)[0]:
        return None  # Nothing has traded yet.
    started = time.monotonic()
    flags: list[CheckFlag] = []
    notes: list[str] = []
    priced_through = record.priced_through
    performances: list[PickPerformance] | None = None
    if stored.status().prices:
        try:
            closes, bars = await _closes([picks], BENCHMARK)
            measured = track(picks, closes, BENCHMARK, last, bars)
        except DataFetchError as exc:
            notes.append(f"Prices could not be read, so stops and targets were not checked: {exc}")
        else:
            performances = measured.picks
            if measured.as_of is None:
                notes.append("No prices were found yet, so stops and targets were not checked.")
            else:
                flags.extend(exit_flags(measured.picks, record.priced_through, measured.as_of))
                if priced_through is None or measured.as_of > priced_through:
                    priced_through = measured.as_of
    else:
        notes.append(NO_PRICE_KEY)
    funds = _funds(picks)
    companies = [symbol for symbol in _held(picks, performances) if symbol not in funds]
    since_day = record.checked_through or start_day(picks.generated_at)
    since = (
        as_utc(record.last_checked_at) if record.last_checked_at is not None else picks.generated_at
    )
    events, missing = await holding_events(
        companies, since_day, since, market_day(now), record.ends_on
    )
    flags.extend(events)
    notes.extend(missing)
    unique: dict[str, CheckFlag] = {}
    for flag in flags:
        if flag.key not in seen:
            unique.setdefault(flag.key, flag)
    fresh = serious_first(list(unique.values()))
    notice = " ".join(notes) or None
    check = None
    async with get_sessionmaker()() as session:
        if fresh:
            has_events = any(flag.kind not in EXITS for flag in fresh)
            check = await save_check(
                session,
                record.user_id,
                record.picks_id,
                last,
                "automatic",
                fresh,
                summary=summary(fresh) + (f" {EVENT_ADVICE}" if has_events else ""),
                notice=notice,
            )
        stored_record = await session.get(PicksCheckSettingsRecord, record.picks_id)
        if stored_record is not None:
            stored_record.checked_through = last
            stored_record.priced_through = priced_through
            stored_record.last_checked_at = now
            stored_record.last_notice = notice
            await session.commit()
    logger.info(
        "Checked run %s through %s in %.1f s: %d flags.",
        record.picks_id,
        last,
        time.monotonic() - started,
        len(fresh),
    )
    return None if check is None else Flagged(picks, check)


def _email_line(flag: CheckFlag) -> str:
    """One flag as a line of the email; a serious filing names its items and asks for a
    Claude check."""
    line = f"- {flag.symbol}: {flag.title}"
    if not flag.serious:
        return line
    return f"{line}{f' ({flag.detail})' if flag.detail else ''}. {SERIOUS_ADVICE}"


def flags_email(user: User, flagged: list[Flagged]) -> Email | None:
    """The evening's email of what was flagged on ``user``'s runs, or ``None`` when this
    server cannot send email."""
    settings = get_settings()
    site = site_url(settings)
    if site is None:
        return None
    parts: list[str] = []
    for item in flagged:
        made = item.picks.generated_at.astimezone(MARKET_ZONE)
        lines = [f"Your picks of {made:%b} {made.day}, to hold for {item.picks.context.horizon}:"]
        lines += [_email_line(flag) for flag in item.check.flags]
        lines.append(f"{site}/picks?list={item.picks.id}#checks")
        parts.append("\n".join(lines))
    events = any(flag.kind not in EXITS for item in flagged for flag in item.check.flags)
    text = "\n\n".join(
        [
            "PyQxel’s automatic check found something in your Claude’s Picks this evening.",
            *parts,
            *([EVENT_ADVICE] if events else []),
            "PyQxel never trades for you; checks only advise. To stop these emails, turn "
            "off automatic checks on the list.",
        ]
    )
    page = "".join(
        f"<p>{html.escape(part).replace(chr(10), '<br>')}</p>" for part in text.split("\n\n")
    )
    count = sum(len(item.check.flags) for item in flagged)
    return Email(
        to=user.email,
        subject=f"PyQxel: {count} {'thing' if count == 1 else 'things'} to look at in your picks",
        text=text,
        html=page,
    )


async def _send(user: User, flagged: list[Flagged]) -> None:
    """Email ``user`` what was flagged, within the day's email limits
    (:func:`~app.api.mail.deliver_later`), and record that it was sent."""
    sender = email_sender(get_settings())
    email = flags_email(user, flagged)
    if sender is None or email is None:
        return
    await deliver_later(sender, email, "picks_check")
    async with get_sessionmaker()() as session:
        await mark_emailed(session, [str(item.check.id) for item in flagged])


async def _main() -> None:
    await init_db()
    try:
        count = await run_due_checks()
    finally:
        await close_database()
    print(f"Checked {count} runs of picks.")


def main(argv: list[str] | None = None) -> None:
    """Command-line entry point: run the automatic checks that are due now."""
    argparse.ArgumentParser(
        description="Run the automatic checks on picks that are due."
    ).parse_args(argv)
    install_log_redaction()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(_main())


if __name__ == "__main__":
    main()
