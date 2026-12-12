"""Cloud Scheduler's hourly call, which starts the nightly refresh job only when a user's
refresh is due, and only for the scheduler's own account; and, for refreshes run in
one-minute bursts, its once-a-minute tick, which sends the bursts and starts the job to
finish them, reading nothing while no refresh is in progress."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from fakeredis import FakeAsyncRedis
from pydantic import SecretStr
from sqlalchemy import select, update

from app.api import internal
from app.core.cache import configure_cache
from app.core.cloud_run import JobStartError, caller_matches
from app.core.config import get_settings
from app.core.credentials import ProviderKeys
from app.core.security import generate_encryption_key
from app.db import hourly_work
from app.db import nightly as storage
from app.db import refresh_progress
from app.db.session import get_sessionmaker
from app.db.tables import NightlyRefreshRecord, RefreshProgressRecord
from app.db.users import User
from app.jobs import nightly
from app.main import app
from app.models.nightly import NightlyRefreshSettings
from app.models.schedule import RefreshSchedule
from tests.conftest import make_user

client = TestClient(app)

JOB = "projects/p/locations/us-central1/jobs/pyqxel-nightly"
CALLER = "pyqxel-scheduler@p.iam.gserviceaccount.com"
URL = "/internal/nightly-refresh"
SIGNED = {"Authorization": "Bearer signed-by-google"}


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A server with a nightly job, whose caller check accepts only the token in
    :data:`SIGNED`, and which records the jobs it starts instead of starting them."""
    monkeypatch.setattr(get_settings(), "nightly_job", JOB)
    monkeypatch.setattr(get_settings(), "nightly_trigger_caller", CALLER)
    runs: list[str] = []

    async def verify(token: str, audience: str, email: str) -> bool:
        return (token, audience, email) == ("signed-by-google", "pyqxel-nightly-trigger", CALLER)

    async def run(name: str) -> None:
        runs.append(name)

    monkeypatch.setattr(internal, "verify_caller", verify)
    monkeypatch.setattr(internal, "run_job", run)
    return runs


def _opt_in(user: User, refresh_time: str) -> None:
    async def add() -> None:
        now = datetime.now(timezone.utc)
        async with get_sessionmaker()() as session:
            session.add(
                NightlyRefreshRecord(
                    user_id=user.id,
                    refresh_time=refresh_time,
                    time_zone="UTC",
                    credentials="unread here",
                    providers=["finnhub"],
                    # Every night: these tests are of the hourly check, not of the days.
                    schedule={"frequency": "nightly"},
                    created_at=now,
                    keys_updated_at=now,
                )
            )
            await session.commit()

    asyncio.run(add())


def _start_run(user: User, when: datetime) -> None:
    async def start() -> None:
        async with get_sessionmaker()() as session:
            await storage.start_run(session, user.id, when)

    asyncio.run(start())


def test_without_a_nightly_job_the_route_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "nightly_job", None)

    assert client.post(URL, headers=SIGNED).status_code == 404


def test_only_the_schedulers_token_is_accepted(started: list[str]) -> None:
    assert client.post(URL).status_code == 401
    assert client.post(URL, headers={"Authorization": "Bearer forged"}).status_code == 401
    assert started == []


def test_the_job_is_not_started_when_no_one_is_due(user: User, started: list[str]) -> None:
    response = client.post(URL, headers=SIGNED)
    assert response.status_code == 200 and response.json()["started"] is False

    # Opted in, but already refreshed since today's time.
    _opt_in(user, "00:00")
    _start_run(user, datetime.now(timezone.utc))
    assert client.post(URL, headers=SIGNED).json()["started"] is False
    assert started == []


def test_the_job_is_started_when_a_refresh_is_due(user: User, started: list[str]) -> None:
    _opt_in(user, "00:00")

    response = client.post(URL, headers=SIGNED)

    assert response.status_code == 200 and response.json()["started"] is True
    assert started == [JOB]


def test_the_hourly_call_runs_the_checks_after_starting_the_job(
    user: User, started: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.jobs import checks

    order: list[str] = []

    async def run(now: datetime) -> int:
        order.append(f"checks after {started}")
        return 2

    monkeypatch.setattr(checks, "run_due_checks", run)
    _opt_in(user, "00:00")

    response = client.post(URL, headers=SIGNED)

    assert response.json()["checks"] == 2 and order == [f"checks after {[JOB]}"]

    async def broken(now: datetime) -> int:
        raise RuntimeError("EDGAR is down")

    monkeypatch.setattr(checks, "run_due_checks", broken)
    response = client.post(URL, headers=SIGNED)
    assert response.status_code == 200 and response.json()["checks"] == 0


def test_the_hourly_call_reads_nothing_until_its_next_work(
    user: User, started: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_cache(FakeAsyncRedis(decode_responses=True))
    _opt_in(user, "00:00")
    _start_run(user, datetime.now(timezone.utc))

    # A full pass, which finds the next refresh at midnight and keeps it.
    first = client.post(URL, headers=SIGNED).json()
    assert first["quiet"] is False and first["started"] is False

    def unread() -> object:
        raise AssertionError("The database was read while nothing could be due.")

    monkeypatch.setattr(internal, "get_sessionmaker", unread)
    second = client.post(URL, headers=SIGNED).json()
    assert second == {"started": False, "bursts_started": 0, "checks": 0, "quiet": True}

    # Changing the refresh, a watched table, ends the quiet at once.
    async def change() -> bool:
        async with get_sessionmaker()() as session:
            await session.execute(
                update(NightlyRefreshRecord)
                .where(NightlyRefreshRecord.user_id == user.id)
                .values(refresh_time="12:00")
            )
            await session.commit()
        await hourly_work.settle()
        return await hourly_work.is_quiet(datetime.now(timezone.utc))

    assert asyncio.run(change()) is False


def test_the_quiet_is_capped_and_needs_a_shared_cache() -> None:
    now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)

    async def quiet_after(until: datetime | None, then: datetime) -> bool:
        await hourly_work.set_quiet_until(now, until)
        return await hourly_work.is_quiet(then)

    # No Redis: never quiet, so nothing waits on a mark no other instance sees.
    assert not asyncio.run(quiet_after(now + timedelta(hours=2), now))
    configure_cache(FakeAsyncRedis(decode_responses=True))
    assert asyncio.run(quiet_after(now + timedelta(hours=2), now + timedelta(hours=1)))
    assert not asyncio.run(quiet_after(now + timedelta(hours=2), now + timedelta(hours=2)))
    # At most six hours, however far off the next work is.
    far = now + timedelta(days=3)
    assert asyncio.run(quiet_after(far, now + timedelta(hours=5, minutes=59)))
    assert not asyncio.run(quiet_after(far, now + hourly_work.MOST_QUIET))


def test_work_waiting_now_keeps_the_hourly_call_awake(user: User) -> None:
    _opt_in(user, "00:00")  # Never run, so due now.
    now = datetime.now(timezone.utc)

    async def next_work() -> datetime | None:
        async with get_sessionmaker()() as session:
            return await hourly_work.next_work_at(session, now, billing=False)

    # A moment already past, so no quiet is kept.
    found = asyncio.run(next_work())
    assert found is not None and found <= now


def test_a_refresh_still_running_is_not_due_until_it_is_taken_to_have_stopped(
    user: User,
) -> None:
    _opt_in(user, "00:00")
    now = datetime(2026, 11, 9, 6, 0, tzinfo=timezone.utc)

    async def due_after_run_started(started_at: datetime) -> bool:
        async with get_sessionmaker()() as session:
            await storage.start_run(session, user.id, started_at)
            return await storage.any_due(session, now)

    # Both runs started yesterday, before today's time. One left running for longer than
    # STALE_AFTER is taken to have stopped, so the refresh is due.
    assert asyncio.run(due_after_run_started(now - storage.STALE_AFTER - timedelta(hours=1)))
    # One still running within it is not.
    assert not asyncio.run(due_after_run_started(now - storage.STALE_AFTER + timedelta(hours=1)))


def test_the_callers_token_must_name_its_account_and_audience_and_be_current() -> None:
    claims = {
        "iss": "https://accounts.google.com",
        "aud": "pyqxel-nightly-trigger",
        "email": CALLER,
        "email_verified": "true",
        "exp": "2000",
    }

    assert caller_matches(claims, "pyqxel-nightly-trigger", CALLER, now=1000)
    assert not caller_matches(claims, "pyqxel-nightly-trigger", CALLER, now=3000)
    assert not caller_matches(claims, "another-audience", CALLER, now=1000)
    assert not caller_matches(claims, "pyqxel-nightly-trigger", "someone@else", now=1000)
    assert not caller_matches(
        claims | {"email_verified": "false"}, "pyqxel-nightly-trigger", CALLER, now=1000
    )
    assert not caller_matches(
        claims | {"iss": "https://evil.example"}, "pyqxel-nightly-trigger", CALLER, now=1000
    )
    assert not caller_matches(claims | {"exp": "soon"}, "pyqxel-nightly-trigger", CALLER, now=1000)


# Refreshes in one-minute bursts: the hourly call starts them, the tick carries them on.

TICK = "/internal/nightly-tick"
TICK_SIGNED = {"Authorization": "Bearer signed-for-the-tick"}


@pytest.fixture
def bursts_on(monkeypatch: pytest.MonkeyPatch, started: list[str]) -> list[str]:
    """A server running refreshes in bursts, whose caller check accepts the hourly call's
    token on the hourly route and the tick's own on the tick, each for its own audience."""
    monkeypatch.setattr(get_settings(), "nightly_bursts", True)
    tokens = {
        ("signed-by-google", internal.NIGHTLY_TRIGGER_AUDIENCE),
        ("signed-for-the-tick", internal.NIGHTLY_TICK_AUDIENCE),
    }

    async def verify(token: str, audience: str, email: str) -> bool:
        return (token, audience) in tokens and email == CALLER

    monkeypatch.setattr(internal, "verify_caller", verify)
    return started


def test_the_tick_is_not_found_unless_refreshes_run_in_bursts(started: list[str]) -> None:
    assert client.post(TICK, headers=TICK_SIGNED).status_code == 404


def test_the_tick_takes_only_the_schedulers_token_made_for_it(bursts_on: list[str]) -> None:
    assert client.post(TICK).status_code == 401
    assert client.post(TICK, headers={"Authorization": "Bearer"}).status_code == 401
    assert client.post(TICK, headers={"Authorization": "Basic signed"}).status_code == 401
    # Each route's token is made for that route alone.
    assert client.post(TICK, headers=SIGNED).status_code == 401
    assert client.post(URL, headers=TICK_SIGNED).status_code == 401
    assert client.post(TICK, headers=TICK_SIGNED).status_code == 200
    assert bursts_on == []


def _opt_in_with_keys(user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        get_settings(), "credentials_encryption_key", SecretStr(generate_encryption_key())
    )

    async def enable() -> None:
        async with get_sessionmaker()() as session:
            await storage.enable(
                session,
                user.id,
                NightlyRefreshSettings(
                    refresh_time="00:00",
                    time_zone="UTC",
                    schedule=RefreshSchedule(frequency="nightly"),
                ),
                ProviderKeys(finnhub=SecretStr("finnhub-key-1234")),
            )

    asyncio.run(enable())


def _progress_rows() -> list[RefreshProgressRecord]:
    async def read() -> list[RefreshProgressRecord]:
        async with get_sessionmaker()() as session:
            return list(await session.scalars(select(RefreshProgressRecord)))

    return asyncio.run(read())


def test_the_hourly_call_starts_due_refreshes_in_bursts_rather_than_the_job(
    user: User, bursts_on: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_cache(FakeAsyncRedis(decode_responses=True))
    _opt_in_with_keys(user, monkeypatch)

    response = client.post(URL, headers=SIGNED)

    assert response.status_code == 200
    assert response.json() == {"started": False, "bursts_started": 1, "checks": 0, "quiet": False}
    assert bursts_on == []  # The job is not started: the tick carries the bursts on.
    assert [row.stage for row in _progress_rows()] == ["snapshot"]
    assert asyncio.run(nightly.bursts_may_be_active())
    # Not started twice.
    assert client.post(URL, headers=SIGNED).json()["bursts_started"] == 0


def test_an_idle_tick_reads_nothing_from_the_database(
    bursts_on: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_cache(FakeAsyncRedis(decode_responses=True))

    async def unread(*args: object) -> object:
        raise AssertionError("The database was read while no refresh was in progress.")

    monkeypatch.setattr(nightly, "end_stalled_runs", unread)
    monkeypatch.setattr(nightly, "run_bursts", unread)

    response = client.post(TICK, headers=TICK_SIGNED)

    assert response.status_code == 200 and response.json()["idle"] is True


def _in_progress(user: User, stage: refresh_progress.Stage) -> str:
    async def add() -> str:
        async with get_sessionmaker()() as session:
            run_id = await storage.start_run(session, user.id, datetime.now(timezone.utc))
            await refresh_progress.create(session, run_id, user.id, datetime.now(timezone.utc), {})
            await session.execute(
                update(RefreshProgressRecord)
                .where(RefreshProgressRecord.run_id == run_id)
                .values(stage=stage)
            )
            await session.commit()
            return run_id

    return asyncio.run(add())


def test_the_tick_sends_bursts_and_starts_the_job_once_for_those_done(
    user: User, bursts_on: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without Redis to say whether refreshes are in progress, the tick looks every time.
    stocks = _in_progress(user, "stocks")
    other = asyncio.run(make_user("other@example.com"))
    finished = _in_progress(other, "finishing")
    sent: list[str] = []

    async def burst(run_id: str, now: datetime, clock: object = None) -> bool:
        sent.append(run_id)
        return True

    monkeypatch.setattr(nightly, "run_burst", burst)

    first = client.post(TICK, headers=TICK_SIGNED).json()
    second = client.post(TICK, headers=TICK_SIGNED).json()

    assert first == {"idle": False, "bursts": 1, "ended": 0, "job_started": True}
    assert sent == [stocks, stocks]
    # The job is started once; the next tick leaves the run to it.
    assert second["job_started"] is False and bursts_on == [JOB]

    async def job_claims() -> str | None:
        async with get_sessionmaker()() as session:
            return await refresh_progress.claim_finishing(
                session, finished, datetime.now(timezone.utc)
            )

    assert asyncio.run(job_claims()) is not None


def test_the_tick_starts_the_job_again_if_it_never_took_the_run_on(
    user: User, bursts_on: list[str]
) -> None:
    _in_progress(user, "finishing")

    assert client.post(TICK, headers=TICK_SIGNED).json()["job_started"] is True
    later = datetime.now(timezone.utc) + refresh_progress.BURST_LEASE

    async def claim_later() -> int:
        async with get_sessionmaker()() as session:
            return await refresh_progress.claim_for_job(session, later)

    assert asyncio.run(claim_later()) == 1


def test_a_failed_job_start_is_reported_for_the_next_tick_to_retry(
    user: User, bursts_on: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _in_progress(user, "finishing")

    async def refuse(name: str) -> None:
        raise JobStartError("Refused.")

    monkeypatch.setattr(internal, "run_job", refuse)

    assert client.post(TICK, headers=TICK_SIGNED).status_code == 502


def test_the_deploy_script_schedules_the_tick_with_its_own_audience() -> None:
    """Scheduler signs each call for the audience its route checks, and the job, with
    bursts, only finishes them."""
    script = open("deploy/cloud-run.sh").read()
    assert f"--oidc-token-audience {internal.NIGHTLY_TRIGGER_AUDIENCE} " in script
    assert f"--oidc-token-audience {internal.NIGHTLY_TICK_AUDIENCE} " in script
    assert '--uri "$url/internal/nightly-tick"' in script
    assert '--schedule "* * * * *"' in script
    assert 'nightly_args+=",finish"' in script
