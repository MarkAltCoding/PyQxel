"""Each user's prepaid credit, automatic top-ups, usage subscription, and their history.

PyQxel charges users what their nightly refreshes cost it to compute, at cost: the
server's and the nightly job's time on Cloud Run, the time the refresh keeps the
database's compute awake (:func:`database_run_micros`, once the database is paid for), and
the commands it sends the shared cache (:func:`cache_cost_micros`, once that is). A
refresh's cost is paid from the user's prepaid credit first; what credit does not cover is
billed through their usage subscription, if they have one, by reporting it to Stripe's
meter (:func:`app.billing.stripe_api.report_usage`).

Without a subscription, no run may cost more than the credit left. A refresh, or a run of
scheduled picks, starts only when the credit covers what such a run is expected to cost
(:func:`expected_run_micros`, the most the user's recent runs cost), and a run that still
reaches the credit is stopped there by the job; the credit is never taken below zero by
usage (:func:`charge_usage`), so there is no debt to leave behind by closing the account.

Automatic top-ups replaced usage subscriptions for new payers: when a user's credit falls
below the amount they chose, or below what their next run is expected to cost, the
service buys more on the card they saved (:func:`due_auto_top_ups`,
:func:`app.billing.stripe_api.auto_top_up`). Subscriptions started before still work.

Amounts are kept in millionths of a dollar ("micros"), since one night's refresh can cost
a fraction of a cent.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.billing import AUTO_TOP_UP_GAP_HOURS, DEFAULT_TOP_UP_BELOW_CENTS
from app.db.tables import (
    BillingAccountRecord,
    BillingEntryRecord,
    UserRecord,
    UserScreenerRunRecord,
)

MICROS_PER_DOLLAR: int = 1_000_000
MICROS_PER_CENT: int = 10_000

TOP_UP = "top_up"
USAGE = "usage"
FEE = "fee"
REFUND = "refund"
DISPUTE = "dispute"

PAYING_STATUSES: frozenset[str] = frozenset({"active", "trialing"})
"""Subscription statuses whose usage Stripe will bill, so refreshes may run on them."""


@dataclass(frozen=True)
class Charge:
    """How one refresh's cost was paid."""

    from_credit: int
    """Micros taken from prepaid credit (or run up past it, with no subscription)."""
    to_subscription: int
    """Micros billed through the subscription."""


def has_subscription(account: BillingAccountRecord | None) -> bool:
    """Whether ``account`` has a subscription Stripe is billing."""
    return (
        account is not None
        and account.subscription_id is not None
        and account.subscription_status in PAYING_STATUSES
    )


FIRST_RUN_SECONDS: float = 30 * 60
"""What a user's first refresh is expected to take, before any has been timed: the
longest a refresh of every US stock and ETF on a free Finnhub plan usually takes."""

FIRST_RUN_DATABASE_SECONDS: float = 3 * 3600
"""How long a user's first refresh is expected to keep the database awake, from its start
to its end: about three hours for every US stock and ETF at a free Finnhub plan's pace."""

PICKS_RUN_SECONDS: float = 15 * 60
"""What a run of scheduled picks is expected to take, at most, waiting out a free plan's
per-minute limits."""

FIRST_RUN_CACHE_COMMANDS: int = 1_000
"""The commands a user's first refresh is expected to send the shared cache: about three for
each burst, and a refresh of every US stock and ETF takes up to about 240."""

RECENT_RUNS: int = 5
"""Recent refreshes whose costs set what the next is expected to cost."""


def run_cost_micros(seconds: float) -> int:
    """What ``seconds`` of the job's CPU and memory cost on Cloud Run, in millionths of a
    dollar. A refresh pays for its share of the job's time, as
    :class:`app.jobs.nightly.JobClock` counts it."""
    settings = get_settings()
    per_second = (
        settings.nightly_job_cpus * settings.job_cpu_second_usd
        + settings.nightly_job_memory_gib * settings.job_gib_second_usd
    )
    return round(seconds * per_second * MICROS_PER_DOLLAR)


def burst_cost_micros(seconds: float) -> int:
    """What ``seconds`` of a nightly refresh's one-minute bursts cost on Cloud Run, in
    millionths of a dollar: the service's CPU and memory at its request-billed rates. A
    burst pays for its share of the time the bursts sent together took, as
    :class:`app.jobs.nightly.JobClock` counts it."""
    settings = get_settings()
    per_second = (
        settings.nightly_service_cpus * settings.service_cpu_second_usd
        + settings.nightly_service_memory_gib * settings.service_gib_second_usd
    )
    return round(seconds * per_second * MICROS_PER_DOLLAR)


def database_cost_micros(seconds: float) -> int:
    """What ``seconds`` of the database's compute cost, in millionths of a dollar, at the
    host's rate per compute-unit-hour (0 while its free plan covers it)."""
    settings = get_settings()
    hours = seconds / 3600
    return round(
        hours * settings.database_compute_units * settings.database_cu_hour_usd * MICROS_PER_DOLLAR
    )


def cache_cost_micros(commands: int) -> int:
    """What ``commands`` sent to the shared cache, as :func:`app.core.cache.track_commands`
    counts them, cost, in millionths of a dollar, at the host's rate (0 while its free plan
    covers them)."""
    rate = get_settings().cache_100k_commands_usd
    return round(commands / 100_000 * rate * MICROS_PER_DOLLAR)


def shared_seconds(
    own: tuple[datetime, datetime], others: Iterable[tuple[datetime, datetime]]
) -> float:
    """The seconds of ``own`` (a start and an end), each second divided by how many spans,
    ``own`` and those of ``others`` that overlap it, cover it: what a refresh pays of the
    time the database was awake for it and for the refreshes beside it."""
    start, end = own
    if end <= start:
        return 0.0
    events: list[tuple[datetime, int]] = []
    for other_start, other_end in others:
        if other_end > start and other_start < end:
            events.append((max(other_start, start), 1))
            events.append((min(other_end, end), -1))
    events.sort()
    shared = 0.0
    covering = 1
    moment = start
    for when, change in events:
        shared += (when - moment).total_seconds() / covering
        covering += change
        moment = when
    return shared + (end - moment).total_seconds() / covering


async def database_run_micros(
    session: AsyncSession, run_id: str, started: datetime, ended: datetime
) -> int:
    """What refresh ``run_id``, from ``started`` to ``ended``, owes for the database's
    compute: the time from its start to :attr:`Settings.database_suspend_seconds` after its
    end, when the database falls asleep unless something else reads it, shared with the
    other refreshes awake at the same time (:func:`shared_seconds`); one still running is
    counted as running until ``ended``. 0 while the database's rate is 0."""
    settings = get_settings()
    if settings.database_cu_hour_usd <= 0:
        return 0
    tail = timedelta(seconds=settings.database_suspend_seconds)
    started, ended = _aware(started), _aware(ended)
    rows = await session.execute(
        select(UserScreenerRunRecord.started_at, UserScreenerRunRecord.finished_at).where(
            UserScreenerRunRecord.id != run_id,
            UserScreenerRunRecord.started_at < ended + tail,
            UserScreenerRunRecord.started_at > started - timedelta(days=2),
        )
    )
    others = [
        (_aware(other_start), (ended if other_end is None else _aware(other_end)) + tail)
        for other_start, other_end in rows
    ]
    return database_cost_micros(shared_seconds((started, ended + tail), others))


def can_refresh(account: BillingAccountRecord | None, expected_micros: int = 1) -> bool:
    """Whether a run expected to cost ``expected_micros`` may start for ``account``: it has
    a subscription that bills usage, or credit that covers the run."""
    return account is not None and (
        has_subscription(account) or account.credit_micros >= max(expected_micros, 1)
    )


async def expected_run_micros(session: AsyncSession, user_id: str) -> int:
    """What ``user_id``'s next refresh is expected to cost: the most any of their last
    :data:`RECENT_RUNS` refreshes cost, or :data:`FIRST_RUN_SECONDS` of the job before one
    has been timed."""
    costs = [
        cost
        for cost in await session.scalars(
            select(UserScreenerRunRecord.cost_micros)
            .where(
                UserScreenerRunRecord.user_id == user_id,
                UserScreenerRunRecord.cost_micros.is_not(None),
            )
            .order_by(UserScreenerRunRecord.started_at.desc())
            .limit(RECENT_RUNS)
        )
        if cost is not None
    ]
    if costs:
        return max(costs)
    return (
        run_cost_micros(FIRST_RUN_SECONDS)
        + database_cost_micros(FIRST_RUN_DATABASE_SECONDS)
        + cache_cost_micros(FIRST_RUN_CACHE_COMMANDS)
    )


async def is_billed(session: AsyncSession, user_id: str) -> bool:
    """Whether ``user_id``'s runs are billed: the server bills, and they are not the owner
    (``ADMIN_EMAIL``), who pays the cloud bill itself."""
    settings = get_settings()
    if settings.stripe_secret_key is None and not settings.nightly_billed:
        return False
    user = await session.get(UserRecord, user_id)
    return not (
        user is not None and settings.admin_email is not None and user.email == settings.admin_email
    )


async def refresh_paid_for(
    session: AsyncSession, user_id: str, expected_micros: int | None = None
) -> bool:
    """Whether a run of ``user_id``'s expected to cost ``expected_micros`` (their next
    refresh's, :func:`expected_run_micros`, when not given) may start: always on a server
    that does not bill and for the owner's account, and otherwise with a subscription
    Stripe is billing or credit that covers it."""
    if not await is_billed(session, user_id):
        return True
    if expected_micros is None:
        expected_micros = await expected_run_micros(session, user_id)
    return can_refresh(await get_account(session, user_id), expected_micros)


async def run_budget(session: AsyncSession, user_id: str) -> int | None:
    """The most a run of ``user_id``'s may cost before the job stops it: their credit,
    without a subscription; ``None`` (no limit) with one, or when they are not billed."""
    if not await is_billed(session, user_id):
        return None
    account = await get_account(session, user_id)
    if account is None:
        return 0
    return None if has_subscription(account) else max(account.credit_micros, 0)


async def get_account(session: AsyncSession, user_id: str) -> BillingAccountRecord | None:
    """``user_id``'s billing account, or ``None`` before they first pay."""
    return await session.get(BillingAccountRecord, user_id)


async def locked_account(session: AsyncSession, user_id: str) -> BillingAccountRecord | None:
    """``user_id``'s billing account as the database holds it now, locked until the
    session commits, for a change to its credit.

    A webhook's top-up and the nightly job's charge can change one account at once,
    each from its own session. Reading the balance again under a lock, rather than
    trusting the copy a session read earlier, makes each change start from the other's
    result instead of overwriting it. SQLite has no row locks; its tests run one at a time.
    """
    return await session.scalar(
        select(BillingAccountRecord)
        .where(BillingAccountRecord.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def account_for_customer(
    session: AsyncSession, customer_id: str
) -> BillingAccountRecord | None:
    """The billing account of Stripe customer ``customer_id``, if it is one of PyQxel's."""
    return await session.scalar(
        select(BillingAccountRecord).where(BillingAccountRecord.stripe_customer_id == customer_id)
    )


async def create_account(
    session: AsyncSession, user_id: str, customer_id: str
) -> BillingAccountRecord:
    """Record ``customer_id`` as ``user_id``'s Stripe customer, with no credit yet."""
    now = datetime.now(timezone.utc)
    account = BillingAccountRecord(
        user_id=user_id,
        stripe_customer_id=customer_id,
        credit_micros=0,
        subscription_cancels=False,
        created_at=now,
        updated_at=now,
    )
    session.add(account)
    await session.commit()
    return account


async def _add_entry(session: AsyncSession, entry: BillingEntryRecord) -> bool:
    """Save ``entry`` with the account change already made in ``session``; return
    ``False``, changing nothing, if an entry from the same Stripe object exists."""
    session.add(entry)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return False
    return True


def _entry(user_id: str, kind: str, **fields: object) -> BillingEntryRecord:
    """A new entry for ``user_id``, made now."""
    return BillingEntryRecord(
        id=str(uuid4()),
        user_id=user_id,
        kind=kind,
        created_at=datetime.now(timezone.utc),
        **{"credit_micros": 0, "subscription_micros": 0, **fields},
    )


async def add_credit(
    session: AsyncSession,
    account: BillingAccountRecord,
    micros: int,
    *,
    stripe_ref: str,
    payment_intent: str | None,
) -> bool:
    """Add a paid top-up of ``micros`` to ``account``'s credit, once per ``stripe_ref``
    (the Checkout Session); return whether it was added now."""
    account = await locked_account(session, account.user_id) or account
    account.credit_micros += micros
    account.updated_at = datetime.now(timezone.utc)
    return await _add_entry(
        session,
        _entry(
            account.user_id,
            TOP_UP,
            credit_micros=micros,
            stripe_ref=stripe_ref,
            payment_intent=payment_intent,
        ),
    )


async def take_back_credit(
    session: AsyncSession,
    payment_intent: str,
    micros: int,
    *,
    kind: str,
    stripe_ref: str,
    in_all: bool = False,
) -> bool:
    """Take ``micros`` of a refunded or disputed top-up back out of its user's credit,
    once per ``stripe_ref``, but never more than the top-up added, since Stripe's fee was
    never credited; return whether it was taken now. A payment that was not a top-up (a
    subscription's invoice) changes no credit, so nothing is taken.

    With ``in_all``, ``micros`` is what every entry of ``kind`` for the payment should come
    to, and only what earlier ones have not taken is. Refunds are counted this way, under
    the account's lock, because one refund is reported twice at about the same time: by the
    command that made it and by Stripe's event."""
    top_up = await session.scalar(
        select(BillingEntryRecord).where(
            BillingEntryRecord.payment_intent == payment_intent,
            BillingEntryRecord.kind == TOP_UP,
        )
    )
    if top_up is None:
        return False
    account = await locked_account(session, top_up.user_id)
    if account is None:
        return False
    earlier = list(
        await session.scalars(
            select(BillingEntryRecord).where(
                BillingEntryRecord.payment_intent == payment_intent,
                BillingEntryRecord.kind.in_((REFUND, DISPUTE)),
            )
        )
    )
    if in_all:
        micros += sum(entry.credit_micros for entry in earlier if entry.kind == kind)
    left = top_up.credit_micros + sum(entry.credit_micros for entry in earlier)
    micros = min(micros, left)
    if micros <= 0:
        await session.commit()  # Lets the account's lock go.
        return False
    account.credit_micros -= micros
    account.updated_at = datetime.now(timezone.utc)
    return await _add_entry(
        session,
        _entry(
            account.user_id,
            kind,
            credit_micros=-micros,
            stripe_ref=stripe_ref,
            payment_intent=payment_intent,
        ),
    )


async def reverse_dispute(session: AsyncSession, dispute_id: str) -> bool:
    """Give back what dispute ``dispute_id`` took, as credit, once the dispute is won;
    return whether it was given now. Stripe's dispute fee is not given back: Stripe keeps
    it whoever wins."""
    taken = await session.scalar(
        select(BillingEntryRecord).where(BillingEntryRecord.stripe_ref == dispute_id)
    )
    if taken is None:
        return False
    account = await locked_account(session, taken.user_id)
    if account is None:
        return False
    micros = -taken.credit_micros + taken.subscription_micros
    account.credit_micros += micros
    account.updated_at = datetime.now(timezone.utc)
    return await _add_entry(
        session,
        _entry(
            account.user_id,
            DISPUTE,
            credit_micros=micros,
            stripe_ref=f"won-{dispute_id}",
            payment_intent=taken.payment_intent,
        ),
    )


async def set_subscription(
    session: AsyncSession,
    account: BillingAccountRecord,
    *,
    subscription_id: str | None,
    status: str | None,
    interval: str | None,
    renews_at: datetime | None,
    cancels: bool,
) -> None:
    """Record the state Stripe reports for ``account``'s subscription; all ``None`` once
    it has ended."""
    account.subscription_id = subscription_id
    account.subscription_status = status
    account.subscription_interval = interval
    account.subscription_renews_at = renews_at
    account.subscription_cancels = cancels
    account.updated_at = datetime.now(timezone.utc)
    await session.commit()


async def close_account(session: AsyncSession, account: BillingAccountRecord, country: str) -> None:
    """Record that ``account`` paid from ``country``, where PyQxel does not take payments,
    so it is not offered another."""
    account.closed_country = country
    account.updated_at = datetime.now(timezone.utc)
    await session.commit()


async def charge_usage(
    session: AsyncSession,
    user_id: str,
    micros: int,
    run_id: str | None,
    *,
    kind: str = USAGE,
    stripe_ref: str | None = None,
) -> Charge | None:
    """Charge ``user_id`` ``micros`` for one refresh, or for the fees on a payment
    (``kind`` :data:`FEE`, once per ``stripe_ref``): from credit first, the rest through
    their subscription. Without a subscription, a run's usage is taken only as far as the
    credit goes, never below zero: the job stops a run at the credit, and the seconds
    between its checks are PyQxel's to pay. A fee or a disputed bill, which Stripe has
    already charged PyQxel, is taken in full. Returns ``None``, charging nothing, when the
    user has no billing account, as the owner's and every user's on a server without
    billing do not,
    or when it was charged already."""
    if micros <= 0:
        return None
    account = await locked_account(session, user_id)
    if account is None:
        return None
    from_credit = min(max(account.credit_micros, 0), micros)
    rest = micros - from_credit
    if has_subscription(account):
        to_subscription = rest
    elif kind != USAGE:
        from_credit, to_subscription = micros, 0
    else:
        to_subscription = 0
    account.credit_micros -= from_credit
    account.updated_at = datetime.now(timezone.utc)
    added = await _add_entry(
        session,
        _entry(
            user_id,
            kind,
            credit_micros=-from_credit,
            subscription_micros=to_subscription,
            run_id=run_id,
            stripe_ref=stripe_ref,
        ),
    )
    return Charge(from_credit=from_credit, to_subscription=to_subscription) if added else None


async def unreported_usage(session: AsyncSession) -> list[tuple[BillingEntryRecord, str]]:
    """Usage and fees billed through subscriptions and not yet reported to Stripe, with
    each one's Stripe customer."""
    rows = await session.execute(
        select(BillingEntryRecord, BillingAccountRecord.stripe_customer_id)
        .join(BillingAccountRecord, BillingAccountRecord.user_id == BillingEntryRecord.user_id)
        .where(
            BillingEntryRecord.kind.in_((USAGE, FEE)),
            BillingEntryRecord.subscription_micros > 0,
            BillingEntryRecord.reported_at.is_(None),
        )
        .order_by(BillingEntryRecord.created_at)
    )
    return [(entry, customer) for entry, customer in rows]


async def mark_reported(session: AsyncSession, entry_id: str, when: datetime) -> None:
    """Record that entry ``entry_id``'s usage reached Stripe's meter at ``when``."""
    entry = await session.get(BillingEntryRecord, entry_id)
    if entry is not None:
        entry.reported_at = when
        await session.commit()


async def recent_entries(
    session: AsyncSession, user_id: str, limit: int = 30
) -> list[BillingEntryRecord]:
    """``user_id``'s latest billing entries, newest first."""
    return list(
        await session.scalars(
            select(BillingEntryRecord)
            .where(BillingEntryRecord.user_id == user_id)
            .order_by(BillingEntryRecord.created_at.desc())
            .limit(limit)
        )
    )


async def usage_since(session: AsyncSession, user_id: str, since: datetime) -> tuple[int, int]:
    """The micros ``user_id``'s refreshes cost since ``since``, and how many there were."""
    entries = list(
        await session.scalars(
            select(BillingEntryRecord).where(
                BillingEntryRecord.user_id == user_id,
                BillingEntryRecord.kind == USAGE,
                BillingEntryRecord.created_at >= since,
            )
        )
    )
    return sum(-e.credit_micros + e.subscription_micros for e in entries), len(entries)


async def refreshes_since(session: AsyncSession, user_id: str, since: datetime) -> int:
    """How many of ``user_id``'s own refreshes finished since ``since``, billed or not: an
    account that is never billed counts its refreshes here."""
    runs = await session.scalars(
        select(UserScreenerRunRecord.id).where(
            UserScreenerRunRecord.user_id == user_id,
            UserScreenerRunRecord.started_at >= since,
            UserScreenerRunRecord.status == "succeeded",
        )
    )
    return len(list(runs))


async def due_auto_top_ups(session: AsyncSession, now: datetime) -> list[BillingAccountRecord]:
    """Accounts whose credit should be topped up now: automatic top-ups are on with a card
    saved, none is still processing or was tried in the last
    :data:`~app.models.billing.AUTO_TOP_UP_GAP_HOURS`, and the credit is below their
    threshold or below what their next refresh is expected to cost. The owner's account,
    which is never billed, is left out."""
    candidates = list(
        await session.scalars(
            select(BillingAccountRecord).where(
                BillingAccountRecord.auto_top_up.is_(True),
                BillingAccountRecord.payment_method_id.is_not(None),
                BillingAccountRecord.auto_top_up_pending.is_(None),
                BillingAccountRecord.closed_country.is_(None),
            )
        )
    )
    return [account for account in candidates if await _top_up_due(session, account, now)]


async def _top_up_due(session: AsyncSession, account: BillingAccountRecord, now: datetime) -> bool:
    """Whether ``account``, as it was read, should be topped up now."""
    if (
        not account.auto_top_up
        or account.payment_method_id is None
        or account.auto_top_up_pending is not None
        or account.closed_country is not None
    ):
        return False
    last = account.auto_top_up_at
    if last is not None and _aware(last) > now - timedelta(hours=AUTO_TOP_UP_GAP_HOURS):
        return False
    if not await is_billed(session, account.user_id):
        return False
    below = max(
        account.auto_top_up_below_micros or 0,
        await expected_run_micros(session, account.user_id),
    )
    return account.credit_micros < below


async def still_due(
    session: AsyncSession, user_id: str, now: datetime
) -> BillingAccountRecord | None:
    """``user_id``'s account, read again, if it should still be topped up. Accounts are
    charged one after another, so by an account's turn its owner may have turned automatic
    top-ups off, removed the card, bought credit, or deleted the account."""
    account = await session.scalar(
        select(BillingAccountRecord)
        .where(BillingAccountRecord.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    if account is None or not await _top_up_due(session, account, now):
        return None
    return account


async def pending_auto_top_ups(session: AsyncSession) -> list[BillingAccountRecord]:
    """Accounts with an automatic top-up still processing at Stripe."""
    return list(
        await session.scalars(
            select(BillingAccountRecord).where(
                BillingAccountRecord.auto_top_up_pending.is_not(None)
            )
        )
    )


def _aware(moment: datetime) -> datetime:
    """``moment`` in UTC, as SQLite returns it without a zone."""
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


async def save_card(
    session: AsyncSession,
    account: BillingAccountRecord,
    payment_method_id: str,
    label: str | None,
    amount_cents: int,
) -> None:
    """Save ``account``'s card for automatic top-ups and turn them on, buying
    ``amount_cents`` whenever the credit falls below the default threshold, or the one the
    user chose before."""
    account.payment_method_id = payment_method_id
    account.card_label = label
    account.auto_top_up = True
    account.auto_top_up_cents = amount_cents
    if account.auto_top_up_below_micros is None:
        account.auto_top_up_below_micros = DEFAULT_TOP_UP_BELOW_CENTS * MICROS_PER_CENT
    account.auto_top_up_error = None
    account.updated_at = datetime.now(timezone.utc)
    await session.commit()


async def set_auto_top_up(
    session: AsyncSession,
    account: BillingAccountRecord,
    *,
    enabled: bool,
    below_cents: int,
    amount_cents: int,
) -> None:
    """Turn ``account``'s automatic top-ups on or off, with their threshold and amount."""
    account.auto_top_up = enabled
    account.auto_top_up_below_micros = below_cents * MICROS_PER_CENT
    account.auto_top_up_cents = amount_cents
    if enabled:
        account.auto_top_up_error = None
    account.updated_at = datetime.now(timezone.utc)
    await session.commit()


async def forget_card(session: AsyncSession, account: BillingAccountRecord) -> None:
    """Forget ``account``'s saved card, which turns automatic top-ups off."""
    account.payment_method_id = None
    account.card_label = None
    account.auto_top_up = False
    account.updated_at = datetime.now(timezone.utc)
    await session.commit()


async def auto_top_up_tried(
    session: AsyncSession,
    account: BillingAccountRecord,
    *,
    pending: str | None = None,
    error: str | None = None,
) -> None:
    """Record an automatic top-up just tried: still ``pending`` at Stripe, failed with
    ``error`` (which turns them off until the user turns them on again), or done."""
    account.auto_top_up_at = datetime.now(timezone.utc)
    account.auto_top_up_pending = pending
    account.auto_top_up_error = error
    if error is not None:
        account.auto_top_up = False
    account.updated_at = account.auto_top_up_at
    await session.commit()
