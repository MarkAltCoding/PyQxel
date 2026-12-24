"""The nightly refresh run in one-minute bursts: a minute between bursts, one caller at a
time, resuming after a crash, stopping partway for the user or their credit, Finnhub's
limit partway, the finishing stage matching a refresh run whole, and that whole run kept
as the fallback. A fake clock stands for the minutes between bursts."""

import asyncio
import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fakeredis import FakeAsyncRedis
from pydantic import SecretStr
from sqlalchemy import select

from app.core.cache import cache_increment, clear_memory_cache, configure_cache
from app.core.config import get_settings
from app.core.credentials import ProviderKeys
from app.data import fetcher, screener_metrics
from app.data.fetcher import FinnhubRateLimitError
from app.data.screener_metrics import FINNHUB_REFUSED_MINUTES, FinnhubBurst, MetricKind
from app.data.universe import RequestPacer
from app.db import nightly as storage
from app.db import refresh_progress
from app.db.refresh_progress import BURST_LEASE, BURST_SPACING, STALLED_AFTER
from app.db.billing import (
    burst_cost_micros,
    database_cost_micros,
    database_run_micros,
    shared_seconds,
)
from app.db.session import get_sessionmaker
from app.db.tables import (
    BillingAccountRecord,
    RefreshProgressRecord,
    StagedMetricRecord,
    UserScreenerRunRecord,
    UserScreenerStockRecord,
)
from app.db.users import User
from app.jobs import nightly as job
from app.models.nightly import NightlyRefreshSettings
from app.models.schedule import RefreshSchedule
from app.models.screener import ProviderScreenMetrics
from tests.conftest import make_user
from tests.test_nightly_refresh import FINNHUB, _opt_in, encryption, fakes  # noqa: F401

pytestmark = pytest.mark.usefixtures("real_auth", "encryption")

PER_BURST: int = 2
"""Finnhub requests a burst may send in these tests, so five stocks take several bursts."""


class Clock:
    """A fake clock: sleeping moves it on at once."""

    def __init__(self) -> None:
        self.now = datetime.now(timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def advance(self, seconds: float) -> datetime:
        self.now += timedelta(seconds=seconds)
        return self.now


@pytest.fixture
def seen(request: pytest.FixtureRequest) -> dict[str, list[str]]:
    """The stored listings and fake providers of a refresh run whole (``fakes``), and what
    they recorded being asked."""
    found: dict[str, list[str]] = request.getfixturevalue("fakes")
    return found


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    monkeypatch.setattr(job, "_now", found)
    monkeypatch.setattr(job, "_sleep", found.sleep)
    return found


Asked = list[tuple[datetime, MetricKind, list[str]]]


@pytest.fixture
def bursts(monkeypatch: pytest.MonkeyPatch, clock: Clock, seen: dict[str, list[str]]) -> Asked:
    """Finnhub's metrics a burst at a time, from the same fakes a refresh run whole asks,
    :data:`PER_BURST` a minute; return each burst's time, kind, and symbols asked."""
    asked: Asked = []
    monkeypatch.setattr(job, "finnhub_requests_per_minute", lambda key, share: PER_BURST)

    async def burst(
        symbols: Sequence[str], kind: MetricKind, allowance: int, retries: Mapping[str, int]
    ) -> FinnhubBurst:
        take = list(symbols[:allowance])
        asked.append((clock.now, kind, take))
        fetch = getattr(job, "fetch_screen_metrics" if kind == "stock" else "fetch_etf_metrics")
        found = await fetch(take)
        return FinnhubBurst(found=dict(found), done=take, retry=[], throttled=False)

    monkeypatch.setattr(job, "fetch_metrics_burst", burst)
    return asked


def _bursts_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "nightly_bursts", True)


def _start(clock: Clock) -> str:
    """Start the due refresh in bursts; return its run's ID."""
    assert asyncio.run(job.start_burst_runs(clock.now)) == 1
    return _run_ids()[0]


def _run_ids() -> list[str]:
    async def read() -> list[str]:
        async with get_sessionmaker()() as session:
            return list(await session.scalars(select(UserScreenerRunRecord.id)))

    return asyncio.run(read())


def _run(run_id: str) -> UserScreenerRunRecord:
    async def read() -> UserScreenerRunRecord:
        async with get_sessionmaker()() as session:
            found = await session.get(UserScreenerRunRecord, run_id)
            assert found is not None
            return found

    return asyncio.run(read())


def _progress(run_id: str) -> refresh_progress.Progress | None:
    async def read() -> refresh_progress.Progress | None:
        async with get_sessionmaker()() as session:
            return await refresh_progress.load(session, run_id)

    return asyncio.run(read())


def _left_over() -> tuple[int, int]:
    """Progress rows and staged metrics still stored."""

    async def count() -> tuple[int, int]:
        async with get_sessionmaker()() as session:
            progress = len((await session.scalars(select(RefreshProgressRecord))).all())
            staged = len((await session.scalars(select(StagedMetricRecord))).all())
            return progress, staged

    return asyncio.run(count())


def _universe(user: User) -> list[dict[str, Any]]:
    async def read() -> list[dict[str, Any]]:
        async with get_sessionmaker()() as session:
            rows = await session.scalars(
                select(UserScreenerStockRecord)
                .where(UserScreenerStockRecord.user_id == user.id)
                .order_by(UserScreenerStockRecord.symbol)
            )
            return [
                {
                    column.name: getattr(row, column.name)
                    for column in UserScreenerStockRecord.__table__.columns
                    if column.name not in ("id", "user_id")
                }
                for row in rows
            ]

    return asyncio.run(read())


def _burst(run_id: str, at: datetime) -> bool:
    return asyncio.run(job.run_burst(run_id, at))


def _until_done(run_id: str, clock: Clock) -> None:
    """Send the run's bursts a minute apart until its Finnhub stages are done."""
    for _ in range(50):
        progress = _progress(run_id)
        if progress is None or progress.stage not in refresh_progress.BURST_STAGES:
            return
        _burst(run_id, clock.advance(61))
    raise AssertionError("The bursts never finished.")


def _backdate_runs() -> None:
    """Move every run a day back, so the user's refresh is due again today."""

    async def move() -> None:
        async with get_sessionmaker()() as session:
            for run in await session.scalars(select(UserScreenerRunRecord)):
                run.started_at = run.started_at - timedelta(days=1)
            await session.commit()

    asyncio.run(move())


def _run_whole(user: User) -> None:
    """Refresh ``user``'s universe whole, as before, so a later run in bursts has one to
    keep, and make their refresh due again."""
    assert asyncio.run(job.refresh_due_users()) == 1
    _backdate_runs()


# The finishing stage, and the fallback.


def test_a_refresh_in_bursts_builds_what_one_run_whole_does(
    user: User,
    seen: dict[str, list[str]],
    bursts: Asked,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = asyncio.run(make_user("other@example.com"))
    _opt_in(other, custom=["SPY", "NOTREAL"])
    metrics = getattr(job, "fetch_screen_metrics")
    whole_stocks: list[str] = []

    async def recorded(symbols: Iterable[str]) -> dict[str, ProviderScreenMetrics]:
        asked = list(symbols)
        whole_stocks.extend(asked)
        return dict(await metrics(asked))

    monkeypatch.setattr(job, "fetch_screen_metrics", recorded)
    assert asyncio.run(job.refresh_due_users()) == 1
    monkeypatch.setattr(job, "fetch_screen_metrics", metrics)
    whole_run = _run(_run_ids()[0])
    whole_asked = list(seen["etf_metrics"]), list(seen["histories"]), list(seen["quotes"])
    for name in ("etf_metrics", "histories", "quotes"):
        seen[name].clear()

    _opt_in(user, custom=["SPY", "NOTREAL"])
    _bursts_on(monkeypatch)
    assert asyncio.run(job.refresh_due_users()) == 1

    burst_run = _run(next(run_id for run_id in _run_ids() if run_id != whole_run.id))
    assert _universe(user) == _universe(other)
    assert (burst_run.status, burst_run.stocks, burst_run.priced, burst_run.prices_as_of) == (
        whole_run.status,
        whole_run.stocks,
        whole_run.priced,
        whole_run.prices_as_of,
    )
    assert burst_run.notes == whole_run.notes and burst_run.choice == whole_run.choice
    assert burst_run.cost_micros is not None
    # The same requests, in the same order: the stocks, then the ETFs, then the same
    # histories and quotes.
    assert (seen["etf_metrics"], seen["histories"], seen["quotes"]) == whole_asked
    stocks = [symbol for _, kind, symbols in bursts if kind == "stock" for symbol in symbols]
    assert stocks == whole_stocks == ["BIG", "DUAL", "MID", "NOPE", "TINY"]
    # No burst sends more than its minute's allowance, and each starts a minute and a
    # second after the last.
    assert all(len(symbols) <= PER_BURST for _, _, symbols in bursts)
    starts = sorted({moment for moment, _, _ in bursts})
    assert all(later - earlier >= BURST_SPACING for earlier, later in zip(starts, starts[1:]))
    assert _left_over() == (0, 0)


def test_the_fallback_runs_the_refresh_whole_in_the_job(
    user: User, seen: dict[str, list[str]], bursts: Asked
) -> None:
    _opt_in(user)
    assert not get_settings().nightly_bursts

    assert asyncio.run(job.refresh_due_users()) == 1

    assert bursts == [] and _left_over() == (0, 0)
    assert _run(_run_ids()[0]).status == "succeeded"


def test_the_job_finishes_only_refreshes_whose_bursts_are_done(
    user: User, seen: dict[str, list[str]], bursts: Asked, clock: Clock
) -> None:
    _opt_in(user)
    run_id = _start(clock)
    _burst(run_id, clock.now)

    assert asyncio.run(job.finish_ready_runs(clock.now)) == 0
    assert _run(run_id).status == "running"

    _until_done(run_id, clock)
    progress = _progress(run_id)
    assert progress is not None and progress.stage == "finishing"
    # The bursts are done: no further burst is sent.
    assert not _burst(run_id, clock.advance(61))
    assert asyncio.run(job.finish_ready_runs(clock.now)) == 1
    assert _run(run_id).status == "succeeded" and _left_over() == (0, 0)


# Spacing and the lease.


def test_bursts_are_a_minute_apart_and_one_caller_sends_each(
    user: User, seen: dict[str, list[str]], bursts: Asked, clock: Clock
) -> None:
    _opt_in(user)
    run_id = _start(clock)
    start = clock.now

    assert _burst(run_id, start)
    # Less than 61 seconds after the last burst started, nothing is sent.
    assert not _burst(run_id, clock.advance(60))
    assert len(bursts) == 1

    async def two_callers(at: datetime) -> list[bool]:
        return list(await asyncio.gather(job.run_burst(run_id, at), job.run_burst(run_id, at)))

    assert sorted(asyncio.run(two_callers(clock.advance(1)))) == [False, True]
    assert len(bursts) == 2

    # A caller holding the lease keeps every other out until it runs out.
    held_at = clock.advance(200)

    async def hold() -> str | None:
        async with get_sessionmaker()() as session:
            return await refresh_progress.claim_burst(session, run_id, held_at)

    assert asyncio.run(hold()) is not None
    assert not _burst(run_id, clock.advance(61))
    clock.now = held_at + BURST_LEASE
    assert _burst(run_id, clock.now)
    # One burst may ask about its last stocks and then its first ETFs, within its minute.
    assert len({moment for moment, _, _ in bursts}) == 3
    assert (
        sum(len(symbols) for moment, _, symbols in bursts if moment == bursts[-1][0]) <= PER_BURST
    )


def test_a_crash_partway_resumes_from_the_last_burst_saved(
    user: User,
    seen: dict[str, list[str]],
    bursts: Asked,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _opt_in(user)
    run_id = _start(clock)
    assert _burst(run_id, clock.now)
    asked_before = [symbol for _, _, symbols in bursts for symbol in symbols]
    working = getattr(job, "fetch_metrics_burst")

    async def crash(*args: Any) -> FinnhubBurst:
        await working(*args)
        raise asyncio.CancelledError  # The instance shut down partway through the burst.

    monkeypatch.setattr(job, "fetch_metrics_burst", crash)
    crashed_at = clock.advance(61)
    with pytest.raises(asyncio.CancelledError):
        _burst(run_id, crashed_at)
    lost = bursts[-1][2]
    monkeypatch.setattr(job, "fetch_metrics_burst", working)

    # Nothing it found was saved, and its lease holds others off until it runs out.
    progress = _progress(run_id)
    assert progress is not None and progress.remaining[: len(lost)] == lost
    assert not _burst(run_id, crashed_at + timedelta(seconds=61))
    clock.now = crashed_at + BURST_LEASE
    assert _burst(run_id, clock.now)
    assert bursts[-1][2] == lost

    _until_done(run_id, clock)
    asyncio.run(job.finish_ready_runs(clock.now))
    asked = [symbol for _, kind, symbols in bursts if kind == "stock" for symbol in symbols]
    # The crashed burst's stocks were asked again, and none was lost.
    assert asked_before == ["BIG", "DUAL"] and lost == ["MID", "NOPE"]
    assert asked == ["BIG", "DUAL", "MID", "NOPE", "MID", "NOPE", "TINY"]
    assert _run(run_id).status == "succeeded"
    assert {row["symbol"] for row in _universe(user)} == {"BIG", "DUAL", "MID", "SPY"}


# Stopping partway.


def test_turning_the_refresh_off_partway_stops_it_and_keeps_the_universe(
    user: User, seen: dict[str, list[str]], bursts: Asked, clock: Clock
) -> None:
    _opt_in(user)
    _run_whole(user)
    before = _universe(user)
    run_id = _start_ids(clock)[0]
    assert _burst(run_id, clock.now)
    sent = len(bursts)

    async def turn_off() -> None:
        async with get_sessionmaker()() as session:
            await storage.disable(session, user.id)

    asyncio.run(turn_off())
    assert _burst(run_id, clock.advance(61))

    assert len(bursts) == sent  # Nothing more was sent.
    run = _run(run_id)
    assert run.status == "stopped" and "turned the nightly refresh off" in (run.error or "")
    assert _universe(user) == before and _left_over() == (0, 0)


def test_a_key_changed_partway_stops_the_refresh_before_it_is_used_again(
    user: User, seen: dict[str, list[str]], bursts: Asked, clock: Clock
) -> None:
    _opt_in(user)
    run_id = _start(clock)
    assert _burst(run_id, clock.now)

    async def change_key() -> None:
        async with get_sessionmaker()() as session:
            await storage.enable(
                session,
                user.id,
                NightlyRefreshSettings(
                    refresh_time="00:00",
                    time_zone="UTC",
                    schedule=RefreshSchedule(frequency="nightly"),
                ),
                ProviderKeys(finnhub=SecretStr("another-finnhub-key-0000")),
            )

    asyncio.run(change_key())
    sent = len(bursts)
    assert _burst(run_id, clock.advance(61))

    assert len(bursts) == sent
    run = _run(run_id)
    assert run.status == "stopped" and "Finnhub key was unticked or changed" in (run.error or "")
    assert set(seen["finnhub_keys"]) == {FINNHUB}


def test_a_refresh_stops_partway_when_its_cost_reaches_the_credit(
    user: User,
    seen: dict[str, list[str]],
    bursts: Asked,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _opt_in(user)

    async def budget(session: object, user_id: str) -> int:
        return 1

    monkeypatch.setattr(job, "run_budget", budget)
    # Any time at all on the server costs more than the credit left.
    monkeypatch.setattr(job, "burst_cost_micros", lambda seconds: 1_000 if seconds else 0)
    run_id = _start(clock)

    assert _burst(run_id, clock.now)
    sent = len(bursts)
    assert _burst(run_id, clock.advance(61))

    assert len(bursts) == sent == 1
    run = _run(run_id)
    assert (run.status, run.error, run.cost_micros) == ("stopped", job.OUT_OF_CREDIT, 1_000)
    assert _left_over() == (0, 0)


def _start_ids(clock: Clock) -> list[str]:
    """Start the due refresh in bursts; return the runs not yet finished."""
    asyncio.run(job.start_burst_runs(clock.now))
    return [run_id for run_id in _run_ids() if _run(run_id).status == "running"]


# Finnhub's limit partway.


def test_finnhubs_limit_partway_puts_the_symbol_back_and_slows_later_bursts(
    user: User,
    seen: dict[str, list[str]],
    bursts: Asked,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _opt_in(user)
    monkeypatch.setattr(job, "finnhub_requests_per_minute", lambda key, share: 100)
    calls: list[list[str]] = []

    async def limited(
        symbols: Sequence[str], kind: MetricKind, allowance: int, retries: Mapping[str, int]
    ) -> FinnhubBurst:
        take = list(symbols[:allowance])
        calls.append(take)
        found = await getattr(job, "fetch_screen_metrics")(take[:1])
        if len(calls) == 1:
            # The first is answered, the second refused at the limit, the rest not sent.
            return FinnhubBurst(found=dict(found), done=take[:1], retry=take[1:2], throttled=True)
        return FinnhubBurst(
            found=dict(await getattr(job, "fetch_screen_metrics")(take)),
            done=take,
            retry=[],
            throttled=False,
        )

    monkeypatch.setattr(job, "fetch_metrics_burst", limited)
    run_id = _start(clock)
    assert _burst(run_id, clock.now)

    progress = _progress(run_id)
    assert progress is not None
    assert progress.remaining == ["DUAL", "MID", "NOPE", "TINY"]
    assert progress.retries == {"DUAL": 1}
    assert progress.ceiling == screener_metrics.throttled_ceiling(100) == 70
    assert _burst(run_id, clock.advance(61))
    assert calls[1][0] == "DUAL"


def test_a_burst_sends_no_more_than_its_allowance_and_stops_at_finnhubs_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[str] = []
    paces: list[int] = []

    class Pacer(RequestPacer):
        def __init__(self, per_minute: int) -> None:
            paces.append(per_minute)
            super().__init__(per_minute)

        async def wait(self) -> None:
            return None

    async def fake_get(path: str, params: dict[str, str], api_key: str, client: object) -> Any:
        symbol = params["symbol"]
        sent.append(symbol)
        if symbol in ("B", "E"):
            raise FinnhubRateLimitError("At the limit.", retry_after=30)
        return {"metric": {"marketCapitalization": 1000.0}}

    monkeypatch.setattr(screener_metrics, "RequestPacer", Pacer)
    monkeypatch.setattr(screener_metrics, "finnhub_key", lambda: "a-finnhub-key")
    monkeypatch.setattr(screener_metrics, "finnhub_get", fake_get)
    monkeypatch.setattr(screener_metrics, "FINNHUB_WORKERS", 1)

    first = asyncio.run(screener_metrics.fetch_metrics_burst(["A", "C", "D"], "stock", 2, {}))
    assert sent == ["A", "C"] and first.done == ["A", "C"] and not first.throttled
    assert paces == [screener_metrics.FINNHUB_BURST_PER_SECOND * 60]
    assert screener_metrics.FINNHUB_BURST_PER_SECOND < 30

    sent.clear()
    limited = asyncio.run(screener_metrics.fetch_metrics_burst(["A", "B", "C"], "stock", 5, {}))
    assert sent == ["A", "B"] and limited.throttled
    assert (limited.done, limited.retry, list(limited.found)) == (["A"], ["B"], ["A"])

    # Refused at the limit in a few minutes before, a symbol is still asked again next
    # minute: the limit resets each minute, so it is waited out rather than left out.
    waited = asyncio.run(screener_metrics.fetch_metrics_burst(["E"], "etf", 5, {"E": 3}))
    assert waited.done == [] and waited.retry == ["E"]
    # Only after Finnhub refused every minute's first request for half an hour is it left out.
    given_up = asyncio.run(
        screener_metrics.fetch_metrics_burst(["E"], "etf", 5, {"E": FINNHUB_REFUSED_MINUTES - 1})
    )
    assert given_up.done == ["E"] and given_up.retry == []


def test_bursts_finnhub_only_refuses_are_progress_so_the_stall_check_waits_them_out(
    user: User,
    seen: dict[str, list[str]],
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finnhub refuses every request for half an hour. Each refused burst is saved as
    progress, so the stall check never ends the run: after
    :data:`FINNHUB_REFUSED_MINUTES` refused bursts the stock is left out, and the run goes
    on with the rest once Finnhub answers again."""
    _opt_in(user)
    monkeypatch.setattr(job, "finnhub_requests_per_minute", lambda key, share: PER_BURST)

    class Pacer(RequestPacer):
        async def wait(self) -> None:
            return None

    caps = {"BIG": 5e9, "DUAL": 2e9, "MID": 1e9, "TINY": 1e6}
    asked: list[tuple[datetime, str]] = []
    run_id = _start(clock)
    refused_until = clock.now + timedelta(seconds=61 * FINNHUB_REFUSED_MINUTES)

    async def fake_get(path: str, params: dict[str, str], api_key: str, client: object) -> Any:
        symbol = params["symbol"]
        asked.append((clock.now, symbol))
        if clock.now < refused_until:
            raise FinnhubRateLimitError("Finnhub answered 429.", refused=True)
        if symbol in caps:
            return {"metric": {"marketCapitalization": caps[symbol] / 1e6, "beta": 1.0}}
        return {"metric": {"3MonthAverageTradingVolume": 5.0, "52WeekHigh": 100.0}}

    monkeypatch.setattr(screener_metrics, "RequestPacer", Pacer)
    monkeypatch.setattr(screener_metrics, "finnhub_get", fake_get)
    monkeypatch.setattr(screener_metrics, "FINNHUB_WORKERS", 1)

    first = None
    for minute in range(FINNHUB_REFUSED_MINUTES):
        at = clock.now if minute == 0 else clock.advance(61)
        assert _burst(run_id, at)
        progress = _progress(run_id)
        assert progress is not None
        if minute == 0:
            first = progress.remaining[0]
        # Saved just now, and still not stalled a moment before the next burst is due.
        assert asyncio.run(job.end_stalled_runs(clock.now + timedelta(seconds=60))) == 0
        assert _run(run_id).status == "running"
    assert first is not None
    # Each burst asked the refused stock first, once, and nothing after it.
    assert [symbol for _, symbol in asked] == [first] * FINNHUB_REFUSED_MINUTES
    progress = _progress(run_id)
    assert progress is not None
    assert first not in progress.remaining, "left out after half an hour of refusals"
    assert progress.stage in refresh_progress.BURST_STAGES and progress.remaining

    # Finnhub answers again, and the run goes on with the rest.
    _until_done(run_id, clock)
    assert first not in _staged_symbols(run_id)
    assert {"DUAL", "MID"} <= set(_staged_symbols(run_id))
    assert _run(run_id).status == "running" and _progress(run_id) is not None


def test_a_burst_on_a_cold_instance_sends_a_paid_plans_minute_from_the_first_request(
    user: User,
    seen: dict[str, list[str]],
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A paid plan's limit, which Finnhub reports only in its answers' headers, sizes the
    first burst an instance sends: shared through Redis by the instance that saw it, or,
    without Redis, kept in the run's own progress."""
    _opt_in(user)
    allowances: list[int] = []

    async def burst(
        symbols: Sequence[str], kind: MetricKind, allowance: int, retries: Mapping[str, int]
    ) -> FinnhubBurst:
        # One symbol a burst, so the run has more for the next.
        take = list(symbols[:1]) if not allowances else []
        allowances.append(allowance)
        fetch = getattr(job, "fetch_screen_metrics" if kind == "stock" else "fetch_etf_metrics")
        return FinnhubBurst(found=dict(await fetch(take)), done=take, retry=[], throttled=False)

    monkeypatch.setattr(job, "fetch_metrics_burst", burst)
    configure_cache(None, memory=True)  # The memory tier stands for Redis, shared.
    # Another instance had an answer on the key, whose header said 300 a minute.
    asyncio.run(fetcher._share_finnhub_limit(FINNHUB, {"x-ratelimit-limit": "300"}))
    fetcher._finnhub_plans.clear()
    run_id = _start(clock)
    assert _burst(run_id, clock.now)
    paid = math.floor(300 * screener_metrics.FINNHUB_NIGHTLY_SHARE)
    assert allowances[0] == paid
    progress = _progress(run_id)
    assert progress is not None and progress.plan is not None
    assert progress.plan[refresh_progress.PLAN_LIMIT] == 300

    # A fresh instance with no Redis to ask still has it, from the run's progress.
    fetcher._finnhub_plans.clear()
    clear_memory_cache()
    allowances.clear()
    assert _burst(run_id, clock.advance(61))
    assert allowances[0] == paid


def test_finnhubs_limit_is_shared_with_instances_that_have_not_seen_an_answer() -> None:
    configure_cache(None, memory=True)  # The memory tier stands for Redis, shared.
    assert fetcher.finnhub_requests_per_minute(FINNHUB) == fetcher.FINNHUB_REQUESTS_PER_MINUTE
    asyncio.run(fetcher._share_finnhub_limit(FINNHUB, {"x-ratelimit-limit": "900"}))
    fetcher._finnhub_plans.clear()
    assert fetcher.finnhub_minute_limit(FINNHUB) is None
    assert asyncio.run(fetcher.recall_finnhub_limit(FINNHUB)) == 900
    assert fetcher.finnhub_requests_per_minute(FINNHUB) == math.floor(900 * 0.92)
    # A plan changed back to the free one is shared the same way.
    asyncio.run(fetcher._share_finnhub_limit(FINNHUB, {"x-ratelimit-limit": "60"}))
    fetcher._finnhub_plans.clear()
    assert asyncio.run(fetcher.recall_finnhub_limit(FINNHUB)) == 60


# A run that stalls.


def test_a_run_without_progress_for_half_an_hour_is_failed_and_the_universe_kept(
    user: User, seen: dict[str, list[str]], bursts: Asked, clock: Clock
) -> None:
    _opt_in(user)
    _run_whole(user)
    before = _universe(user)
    run_id = _start_ids(clock)[0]
    assert _burst(run_id, clock.now)
    saved_at = clock.now

    assert asyncio.run(job.end_stalled_runs(saved_at + STALLED_AFTER / 2)) == 0
    assert asyncio.run(job.end_stalled_runs(saved_at + STALLED_AFTER)) == 1

    run = _run(run_id)
    assert run.status == "failed" and run.error == job.STALLED
    assert _universe(user) == before and _left_over() == (0, 0)
    # A refresh is due again, and starts over.
    _backdate_runs()
    assert asyncio.run(job.start_burst_runs(clock.now)) == 1


def _staged_symbols(run_id: str) -> list[str]:
    async def read() -> list[str]:
        async with get_sessionmaker()() as session:
            return sorted(
                await session.scalars(
                    select(StagedMetricRecord.symbol).where(StagedMetricRecord.run_id == run_id)
                )
            )

    return asyncio.run(read())


def test_each_burst_stages_what_it_found_until_the_run_finishes(
    user: User, seen: dict[str, list[str]], bursts: Asked, clock: Clock
) -> None:
    _opt_in(user)
    run_id = _start(clock)
    assert _burst(run_id, clock.now)
    # The first burst asked about BIG and DUAL; both had metrics.
    assert _staged_symbols(run_id) == ["BIG", "DUAL"]
    _until_done(run_id, clock)
    assert _staged_symbols(run_id) == ["BIG", "DUAL", "MID", "SPY", "THIN", "TINY"]


def test_bursts_read_the_plan_only_to_choose_the_etfs_and_keep_it_stored(
    user: User,
    seen: dict[str, list[str]],
    bursts: Asked,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The plan and snapshot are hundreds of kilobytes, read across the network: a burst
    between the first and the ETFs leaves them unread, and stored as they were."""
    _opt_in(user)
    reads: list[str] = []
    load_plan = refresh_progress.load_plan

    async def counted(session: Any, run_id: str) -> dict[str, Any] | None:
        reads.append(run_id)
        return await load_plan(session, run_id)

    async def snapshot(*args: Any) -> dict[str, float]:
        return {"BIG": 10.0}

    monkeypatch.setattr(refresh_progress, "load_plan", counted)
    monkeypatch.setattr(job, "_price_snapshot", snapshot)
    run_id = _start(clock)
    assert _burst(run_id, clock.now)
    first = _progress(run_id)
    assert first is not None and first.plan and first.snapshot_at is not None
    assert first.stage == "stocks" and first.remaining
    assert _burst(run_id, clock.advance(61))
    after = _progress(run_id)
    assert after is not None and reads == []
    assert (after.plan, after.snapshot, after.snapshot_at) == (
        first.plan,
        first.snapshot,
        first.snapshot_at,
    )
    _until_done(run_id, clock)
    # Read once, when the stocks were done, to choose the ETFs.
    assert len(reads) == 1


# Billing.


def test_bursts_are_billed_at_the_services_request_rates() -> None:
    settings = get_settings()
    # A minute of the service's 1 vCPU and 2 GiB: 60 × (0.000024 + 2 × 0.0000025) dollars.
    assert (settings.nightly_service_cpus, settings.nightly_service_memory_gib) == (1.0, 2.0)
    assert burst_cost_micros(60) == 1_740
    # A whole free-plan run's bursts, about 172 of 3 seconds, cost about 1.5 cents.
    assert 14_000 < burst_cost_micros(172 * 3) < 16_000


def _billing_account(user: User, credit: int) -> None:
    async def add() -> None:
        now = datetime.now(timezone.utc)
        async with get_sessionmaker()() as session:
            session.add(
                BillingAccountRecord(
                    user_id=user.id,
                    stripe_customer_id=f"cus_{user.id}",
                    credit_micros=credit,
                    subscription_cancels=False,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.commit()

    asyncio.run(add())


def _credit(user: User) -> int:
    async def read() -> int:
        async with get_sessionmaker()() as session:
            account = await session.get(BillingAccountRecord, user.id)
            assert account is not None
            return account.credit_micros

    return asyncio.run(read())


@pytest.mark.parametrize("owner", [False, True])
def test_a_refresh_costs_its_bursts_and_its_share_of_the_finishing_job(
    owner: bool,
    user: User,
    seen: dict[str, list[str]],
    bursts: Asked,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "nightly_billed", True)
    if owner:
        monkeypatch.setattr(get_settings(), "admin_email", user.email)
    _billing_account(user, 1_000_000)
    _opt_in(user)
    seconds: list[float] = []

    def bursts_cost(total: float) -> int:
        seconds.append(total)
        return 1_000

    monkeypatch.setattr(job, "burst_cost_micros", bursts_cost)
    monkeypatch.setattr(job, "run_cost_micros", lambda share: 7)
    _bursts_on(monkeypatch)

    assert asyncio.run(job.refresh_due_users()) == 1

    run = _run(_run_ids()[0])
    assert run.status == "succeeded" and run.cost_micros == 1_007
    assert seconds[-1] > 0  # The bursts' time, at the service's rates.
    # The owner, who pays the cloud bill, is never charged.
    assert _credit(user) == (1_000_000 if owner else 1_000_000 - 1_007)


@pytest.mark.parametrize("fails", [False, True])
def test_a_refresh_pays_for_the_cache_commands_it_sent(
    fails: bool,
    user: User,
    seen: dict[str, list[str]],
    bursts: Asked,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Those of every burst, kept between them, and of its finishing stage, whether the
    refresh succeeds or fails, and none that others sent beside it."""
    monkeypatch.setattr(get_settings(), "nightly_billed", True)
    # A hundredth of a cent a command.
    monkeypatch.setattr(get_settings(), "cache_100k_commands_usd", 10.0)
    _billing_account(user, 1_000_000)
    _opt_in(user)
    burst = getattr(job, "fetch_metrics_burst")
    histories = getattr(job, "fetch_histories")

    async def counting_burst(*args: Any) -> FinnhubBurst:
        await cache_increment("a-burst", 60)
        await cache_increment("a-burst", 60)
        found: FinnhubBurst = await burst(*args)
        return found

    async def counting_histories(*args: Any, **options: Any) -> Any:
        for _ in range(4):
            await cache_increment("histories", 60)
        if fails:
            raise RuntimeError("The finishing stage failed.")
        return await histories(*args, **options)

    monkeypatch.setattr(job, "fetch_metrics_burst", counting_burst)
    monkeypatch.setattr(job, "fetch_histories", counting_histories)
    monkeypatch.setattr(job, "burst_cost_micros", lambda total: 0)
    monkeypatch.setattr(job, "run_cost_micros", lambda share: 0)
    _bursts_on(monkeypatch)
    # Known already, so no burst asks Redis for it.
    fetcher.note_finnhub_limit(FINNHUB, 60)
    configure_cache(FakeAsyncRedis(decode_responses=True))
    try:
        assert asyncio.run(job.refresh_due_users()) == 1
    finally:
        configure_cache(None)
        fetcher.clear_alpha_vantage_memory()

    # Two for each burst call and four for the histories, with an expiry for each counter.
    commands = 2 * len(bursts) + 1 + 4 + 1
    run = _run(_run_ids()[0])
    assert len(bursts) > 1
    assert run.status == ("failed" if fails else "succeeded")
    assert run.cost_micros == commands * 100
    assert _credit(user) == 1_000_000 - commands * 100


def test_a_refresh_pays_its_share_of_the_databases_time(
    user: User,
    seen: dict[str, list[str]],
    bursts: Asked,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "nightly_billed", True)
    _billing_account(user, 1_000_000)
    _opt_in(user)
    asked: list[tuple[str, datetime, datetime]] = []

    async def database(session: Any, run_id: str, started: datetime, ended: datetime) -> int:
        asked.append((run_id, started, ended))
        return 50

    monkeypatch.setattr(job, "burst_cost_micros", lambda total: 1_000)
    monkeypatch.setattr(job, "run_cost_micros", lambda share: 7)
    monkeypatch.setattr(job, "database_run_micros", database)
    _bursts_on(monkeypatch)

    assert asyncio.run(job.refresh_due_users()) == 1

    run = _run(_run_ids()[0])
    assert run.cost_micros == 1_057 and _credit(user) == 1_000_000 - 1_057
    assert [item[0] for item in asked] == [run.id]
    assert asked[0][1] < asked[0][2], "from the run's start to its end"


def test_the_database_is_shared_by_the_refreshes_awake_beside_it(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    # Free while the rate is 0, as on Neon's free plan.
    assert database_cost_micros(3600) == 0
    monkeypatch.setattr(settings, "database_cu_hour_usd", 0.106)
    # An hour at 0.25 compute units of Neon's Launch plan: 2.65 cents.
    assert database_cost_micros(3600) == 26_500
    start = datetime(2026, 12, 14, 22, tzinfo=timezone.utc)
    hour = timedelta(hours=1)
    # Alone for half its hour, shared with one other for the other half.
    assert shared_seconds((start, start + hour), [(start + hour / 2, start + 2 * hour)]) == (
        pytest.approx(1800 + 900)
    )
    assert shared_seconds((start, start + hour), []) == 3600

    async def charged() -> int:
        async with get_sessionmaker()() as session:
            # Another refresh ran beside it for its whole hour and the five minutes after.
            session.add(
                UserScreenerRunRecord(
                    id="other",
                    user_id=user.id,
                    started_at=start,
                    finished_at=start + hour,
                    status="succeeded",
                )
            )
            await session.commit()
            return await database_run_micros(session, "own", start, start + hour)

    assert asyncio.run(charged()) == database_cost_micros((3600 + 300) / 2)
