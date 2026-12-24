"""Storage of nightly refreshes run in one-minute bursts: where each has got to, the lease
that lets one caller at a time work on it, and the Finnhub metrics its bursts gathered.

A refresh spends almost all of its time waiting on Finnhub's limit a minute. Run in bursts,
it sends one minute's allowance, stores what came back here, and returns, so the server is
paid for the seconds it works rather than the hours it waits
(:func:`app.jobs.nightly.run_burst`). Each burst claims its run with a conditional
``UPDATE`` (:func:`claim_burst`): it succeeds for one caller only, and only once the last
burst started at least :data:`BURST_SPACING` ago, so overlapping callers never send twice
and two bursts never share a minute. A caller that dies holding the lease loses it after
:data:`BURST_LEASE`, and the next burst carries on from what was last saved.

The rows here exist only while a run is in progress: :func:`clear` deletes them when it
finishes, fails, or stops. The run's own record keeps every field released apps read.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, cast
from uuid import uuid4

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tables import RefreshProgressRecord, StagedMetricRecord, as_utc
from app.models.screener import ProviderScreenMetrics

Stage = Literal["snapshot", "stocks", "etfs", "quotes", "finishing"]
"""Where a burst refresh is: taking Tiingo's snapshot (its first burst), asking Finnhub
about stocks, then ETFs, and then finishing in the nightly job, which fetches the price
histories, asks the quotes the snapshot left out (``quotes``), and scores and saves."""

STAGES: tuple[Stage, ...] = ("snapshot", "stocks", "etfs", "quotes", "finishing")
BURST_STAGES: tuple[Stage, ...] = ("snapshot", "stocks", "etfs")
"""The stages the bursts work through; the nightly job does the rest."""
FINISHING_STAGES: tuple[Stage, ...] = ("quotes", "finishing")
"""The stages the nightly job works through, holding the run's lease throughout."""

BURST_SPACING: timedelta = timedelta(seconds=61)
"""The least time between the starts of a run's bursts: a minute, so each sends no more
than one minute's allowance, and a second for clocks that differ."""

BURST_LEASE: timedelta = timedelta(minutes=5)
"""How long a caller holds a run it claimed. A burst takes seconds and gives the lease
back; one that dies holding it lets the next caller resume once it runs out. The nightly
job finishing a run renews it as it goes."""

JOB_STARTING: str = "job-starting"
"""The lease token of a run the service has started the nightly job to finish: only that
job (or a later one) may claim it, so a tick in the minute the job takes to start does not
start another (:func:`claim_for_job`)."""

STALLED_AFTER: timedelta = timedelta(minutes=30)
"""How long a run may go without progress before it is ended as failed."""

PLAN_LIMIT: str = "finnhub_limit"
"""The entry of a run's stored plan that keeps the per-minute limit Finnhub last reported
for the run's key, so a later burst on an instance that has not seen it, and cannot read it
from Redis, still sends a paid plan's minute from its first request."""


@dataclass
class Progress:
    """A run's progress, as read for one burst or for its finishing stage."""

    run_id: str
    user_id: str
    stage: Stage
    remaining: list[str]
    retries: dict[str, int]
    ceiling: int | None
    plan: dict[str, Any] | None
    snapshot: dict[str, float] | None
    snapshot_at: datetime | None
    usage: dict[str, int]
    key_ids: dict[str, str]
    bursts: int
    burst_seconds: float
    started_at: datetime
    lease_token: str | None
    plan_loaded: bool = True
    """Whether ``plan`` was read. A burst reads it only when it needs the listings (as
    when its stocks are done), since the plan is hundreds of kilobytes and every byte
    read crosses the network; :func:`save_burst` then leaves the stored plan as it is."""
    snapshot_loaded: bool = True
    """Whether ``snapshot`` and ``snapshot_at`` were read, or set by the burst; a burst
    after the first never needs them, and :func:`save_burst` keeps the stored ones."""
    cache_commands: int = 0
    """The commands the run has sent the shared cache."""
    stored_limit: int | None = None
    """The plan's :data:`PLAN_LIMIT`, read alone when the plan itself was not."""


def _progress(record: RefreshProgressRecord) -> Progress:
    return Progress(
        run_id=record.run_id,
        user_id=record.user_id,
        stage=cast(Stage, record.stage),
        remaining=list(record.remaining or []),
        retries=dict(record.retries or {}),
        ceiling=record.ceiling,
        plan=record.plan,
        snapshot=record.snapshot,
        snapshot_at=None if record.snapshot_at is None else as_utc(record.snapshot_at),
        usage=dict(record.usage or {}),
        key_ids=dict(record.key_ids or {}),
        bursts=record.bursts or 0,
        burst_seconds=record.burst_seconds or 0.0,
        cache_commands=record.cache_commands or 0,
        started_at=as_utc(record.started_at),
        lease_token=record.lease_token,
    )


async def create(
    session: AsyncSession, run_id: str, user_id: str, now: datetime, key_ids: Mapping[str, str]
) -> None:
    """Record that run ``run_id`` of ``user_id``'s starts in bursts, at its first stage."""
    session.add(
        RefreshProgressRecord(
            run_id=run_id,
            user_id=user_id,
            stage="snapshot",
            remaining=[],
            key_ids=dict(key_ids),
            bursts=0,
            burst_seconds=0.0,
            started_at=now,
            updated_at=now,
        )
    )
    await session.commit()


async def load(session: AsyncSession, run_id: str) -> Progress | None:
    """Run ``run_id``'s progress, or ``None`` when it is not in progress."""
    record = await session.get(RefreshProgressRecord, run_id, populate_existing=True)
    return None if record is None else _progress(record)


async def load_for_burst(session: AsyncSession, run_id: str) -> Progress | None:
    """Run ``run_id``'s progress as a burst needs it, or ``None`` when it is not in
    progress: everything but its plan and snapshot, which are left unread
    (``plan_loaded`` and ``snapshot_loaded`` false), with the plan's Finnhub limit read
    alone (``stored_limit``). :func:`load_plan` reads the plan when a burst needs it."""
    table = RefreshProgressRecord
    row = (
        await session.execute(
            select(
                table.run_id,
                table.user_id,
                table.stage,
                table.remaining,
                table.retries,
                table.ceiling,
                table.usage,
                table.key_ids,
                table.bursts,
                table.burst_seconds,
                table.started_at,
                table.lease_token,
                table.plan[PLAN_LIMIT].as_integer(),
                table.cache_commands,
            ).where(table.run_id == run_id)
        )
    ).one_or_none()
    if row is None:
        return None
    return Progress(
        run_id=row[0],
        user_id=row[1],
        stage=cast(Stage, row[2]),
        remaining=list(row[3] or []),
        retries=dict(row[4] or {}),
        ceiling=row[5],
        plan=None,
        snapshot=None,
        snapshot_at=None,
        usage=dict(row[6] or {}),
        key_ids=dict(row[7] or {}),
        bursts=row[8] or 0,
        burst_seconds=row[9] or 0.0,
        started_at=as_utc(row[10]),
        lease_token=row[11],
        plan_loaded=False,
        snapshot_loaded=False,
        stored_limit=row[12],
        cache_commands=row[13] or 0,
    )


async def load_plan(session: AsyncSession, run_id: str) -> dict[str, Any] | None:
    """Run ``run_id``'s stored plan, for a burst that read its progress without it."""
    plan: dict[str, Any] | None = await session.scalar(
        select(RefreshProgressRecord.plan).where(RefreshProgressRecord.run_id == run_id)
    )
    return plan


def _lease_free(now: datetime) -> Any:
    return or_(
        RefreshProgressRecord.lease_until.is_(None), RefreshProgressRecord.lease_until <= now
    )


def _burst_due(now: datetime) -> Any:
    return or_(
        RefreshProgressRecord.last_burst_at.is_(None),
        RefreshProgressRecord.last_burst_at <= now - BURST_SPACING,
    )


async def _claim(session: AsyncSession, run_id: str, *conditions: Any, **values: Any) -> str | None:
    """Take run ``run_id``'s lease in one conditional ``UPDATE``, if ``conditions`` hold;
    return the lease's token, or ``None`` when another caller has it or they do not."""
    token = str(uuid4())
    result = await session.execute(
        update(RefreshProgressRecord)
        .where(RefreshProgressRecord.run_id == run_id, *conditions)
        .values(lease_token=token, **values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return token if getattr(result, "rowcount", 0) == 1 else None


async def claim_burst(session: AsyncSession, run_id: str, now: datetime) -> str | None:
    """Claim run ``run_id`` for one burst at ``now``: only while it is in a burst stage, no
    other caller holds it, and its last burst started at least :data:`BURST_SPACING` ago.
    Records ``now`` as the burst's start. Returns the lease's token, or ``None``."""
    return await _claim(
        session,
        run_id,
        RefreshProgressRecord.stage.in_(BURST_STAGES),
        _lease_free(now),
        _burst_due(now),
        lease_until=now + BURST_LEASE,
        last_burst_at=now,
    )


async def claim_finishing(session: AsyncSession, run_id: str, now: datetime) -> str | None:
    """Claim run ``run_id`` for its finishing stage, once its bursts are done and no other
    caller holds it but the job started for it (:data:`JOB_STARTING`). Returns the lease's
    token, or ``None``."""
    return await _claim(
        session,
        run_id,
        RefreshProgressRecord.stage.in_(FINISHING_STAGES),
        or_(_lease_free(now), RefreshProgressRecord.lease_token == JOB_STARTING),
        lease_until=now + BURST_LEASE,
    )


async def claim_for_job(session: AsyncSession, now: datetime) -> int:
    """Mark every run whose bursts are done, and that no caller holds, as waiting for the
    nightly job (:data:`JOB_STARTING`), for :data:`BURST_LEASE`; return how many, so the
    caller starts the job once for them. Should the job not take them on, as when it failed
    to start, the mark runs out and the next caller starts it again."""
    result = await session.execute(
        update(RefreshProgressRecord)
        .where(RefreshProgressRecord.stage.in_(FINISHING_STAGES), _lease_free(now))
        .values(lease_token=JOB_STARTING, lease_until=now + BURST_LEASE)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return int(getattr(result, "rowcount", 0) or 0)


async def claim_stalled(session: AsyncSession, run_id: str, now: datetime) -> str | None:
    """Claim run ``run_id`` to end it, if it has made no progress for
    :data:`STALLED_AFTER` and no caller holds it. Returns the lease's token, or ``None``."""
    return await _claim(
        session,
        run_id,
        _lease_free(now),
        RefreshProgressRecord.updated_at <= now - STALLED_AFTER,
        lease_until=now + BURST_LEASE,
    )


async def renew(
    session: AsyncSession, run_id: str, token: str, now: datetime, stage: Stage | None = None
) -> bool:
    """Extend the lease ``token`` holds on run ``run_id`` and record progress at ``now``,
    moving it to ``stage`` if given; return whether the lease was still held."""
    values: dict[str, Any] = {"lease_until": now + BURST_LEASE, "updated_at": now}
    if stage is not None:
        values["stage"] = stage
    result = await session.execute(
        update(RefreshProgressRecord)
        .where(RefreshProgressRecord.run_id == run_id, RefreshProgressRecord.lease_token == token)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return getattr(result, "rowcount", 0) == 1


async def release(session: AsyncSession, run_id: str, token: str) -> None:
    """Give back the lease ``token`` holds on run ``run_id``, changing nothing else."""
    await session.execute(
        update(RefreshProgressRecord)
        .where(RefreshProgressRecord.run_id == run_id, RefreshProgressRecord.lease_token == token)
        .values(lease_until=None, lease_token=None)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def save_burst(
    session: AsyncSession,
    progress: Progress,
    token: str,
    now: datetime,
    staged: Iterable[tuple[str, str, ProviderScreenMetrics]],
) -> bool:
    """Store what one burst did, ``progress`` as it now stands and the metrics it gathered
    (``staged``: symbol, kind, and metrics), and give back its lease, all in one
    transaction, only if the lease ``token`` is still held; return whether it was.

    A burst whose lease ran out, as when it stalled for minutes, stores nothing, since
    another caller may already have taken the run on from the last save. A plan or
    snapshot the burst did not read is left as stored.
    """
    values: dict[str, Any] = {
        "stage": progress.stage,
        "remaining": progress.remaining,
        "retries": progress.retries or None,
        "ceiling": progress.ceiling,
        "usage": progress.usage or None,
        "bursts": progress.bursts,
        "burst_seconds": progress.burst_seconds,
        "cache_commands": progress.cache_commands,
        "updated_at": now,
        "lease_until": None,
        "lease_token": None,
    }
    if progress.plan_loaded:
        values["plan"] = progress.plan
    if progress.snapshot_loaded:
        values["snapshot"] = progress.snapshot
        values["snapshot_at"] = progress.snapshot_at
    result = await session.execute(
        update(RefreshProgressRecord)
        .where(
            RefreshProgressRecord.run_id == progress.run_id,
            RefreshProgressRecord.lease_token == token,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if getattr(result, "rowcount", 0) != 1:
        await session.rollback()
        return False
    session.add_all(
        StagedMetricRecord(
            run_id=progress.run_id,
            symbol=symbol,
            user_id=progress.user_id,
            kind=kind,
            metrics=metrics.model_dump(mode="json", exclude_none=True),
        )
        for symbol, kind, metrics in staged
    )
    await session.commit()
    return True


async def staged_metrics(
    session: AsyncSession, run_id: str
) -> dict[str, dict[str, ProviderScreenMetrics]]:
    """The metrics run ``run_id``'s bursts gathered, by kind (``stock`` or ``etf``), then
    by symbol."""
    found: dict[str, dict[str, ProviderScreenMetrics]] = {"stock": {}, "etf": {}}
    rows = await session.execute(
        select(StagedMetricRecord.kind, StagedMetricRecord.symbol, StagedMetricRecord.metrics)
        .where(StagedMetricRecord.run_id == run_id)
        .order_by(StagedMetricRecord.symbol)
    )
    for kind, symbol, metrics in rows:
        found.setdefault(kind, {})[symbol] = ProviderScreenMetrics.model_validate(metrics)
    return found


async def clear(session: AsyncSession, run_id: str) -> None:
    """Delete run ``run_id``'s progress and staged metrics, once it has ended."""
    await session.execute(delete(StagedMetricRecord).where(StagedMetricRecord.run_id == run_id))
    await session.execute(
        delete(RefreshProgressRecord).where(RefreshProgressRecord.run_id == run_id)
    )
    await session.commit()


async def runs_in(session: AsyncSession, stages: Iterable[Stage]) -> list[str]:
    """The runs in progress at one of ``stages``, oldest first."""
    return list(
        await session.scalars(
            select(RefreshProgressRecord.run_id)
            .where(RefreshProgressRecord.stage.in_(list(stages)))
            .order_by(RefreshProgressRecord.started_at)
        )
    )


async def stalled_runs(session: AsyncSession, now: datetime) -> list[str]:
    """The runs with no progress for :data:`STALLED_AFTER` that no caller holds."""
    return list(
        await session.scalars(
            select(RefreshProgressRecord.run_id).where(
                RefreshProgressRecord.updated_at <= now - STALLED_AFTER, _lease_free(now)
            )
        )
    )


async def next_burst_at(session: AsyncSession) -> datetime | None:
    """When the next burst of any run may start: the earliest a minute and a second after a
    run's last burst, or ``None`` when no run is in a burst stage. A run whose first burst
    is still to come may start at once (the earliest moment of all)."""
    rows = list(
        await session.execute(
            select(RefreshProgressRecord.last_burst_at, RefreshProgressRecord.started_at).where(
                RefreshProgressRecord.stage.in_(BURST_STAGES)
            )
        )
    )
    moments = [
        as_utc(started) if last is None else as_utc(last) + BURST_SPACING for last, started in rows
    ]
    return min(moments, default=None)
