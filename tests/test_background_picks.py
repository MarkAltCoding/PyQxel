"""Claude's Picks made in the background: a list that gathers all the data, however long
that takes, made by the nightly job with the keys stored only until it ends."""

import asyncio
import contextlib
import json
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from fakeredis import FakeAsyncRedis
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.api.v1.endpoints import picks as picks_route
from app.core.cache import cache_set, configure_cache
from app.core.config import get_settings
from app.core.security import decrypt_secret
from app.data.fetcher import ProviderNotConfiguredError
from app.db import background_picks as storage
from app.db.session import get_sessionmaker
from app.db.tables import BackgroundPicksRecord
from app.db.users import User
from app.jobs import nightly as job
from app.main import app
from app.models.picks import PicksRequest
from tests.test_picks import screener  # noqa: F401 (a fixture)
from tests.test_nightly_refresh import (  # noqa: F401 (encryption is a fixture)
    ANTHROPIC,
    FINNHUB,
    _headers,
    _key_for,
    encryption,
)

client = TestClient(app)
pytestmark = pytest.mark.usefixtures("real_auth", "encryption")
URL = "/api/v1/picks/background"
BODY = {
    "request": {"profile": {"risk_tolerance": "moderate"}, "wait_seconds": 3 * 3600},
    "estimated_seconds": 3 * 3600 + 600,
}


@pytest.fixture
def key(user: User) -> str:
    return _key_for(user)


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """The job starts asked for, in place of starting one."""
    calls: list[bool] = []

    async def start() -> None:
        calls.append(True)

    monkeypatch.setattr(picks_route, "start_background_job", start)
    return calls


def _stored(user: User) -> BackgroundPicksRecord | None:
    async def read() -> BackgroundPicksRecord | None:
        async with get_sessionmaker()() as session:
            return await session.get(BackgroundPicksRecord, user.id)

    return asyncio.run(read())


def test_asking_stores_the_keys_encrypted_starts_the_job_and_allows_one_at_a_time(
    user: User, key: str, started: list[bool]
) -> None:
    assert client.get(URL, headers=_headers(key)).json()["state"] == "none"

    response = client.post(
        URL, headers=_headers(key, anthropic=ANTHROPIC, finnhub=FINNHUB), json=BODY
    )

    assert response.status_code == 200, response.text
    assert response.json()["state"] == "waiting"
    assert response.json()["estimated_seconds"] == BODY["estimated_seconds"]
    assert started == [True]
    record = _stored(user)
    assert record is not None and record.credentials and ANTHROPIC not in record.credentials
    assert json.loads(decrypt_secret(record.credentials).get_secret_value()) == {
        "anthropic": ANTHROPIC,
        "finnhub": FINNHUB,
    }
    # A wait past an hour is accepted for picks, which only the background can spend.
    assert record.request["wait_seconds"] == 3 * 3600

    again = client.post(URL, headers=_headers(key, anthropic=ANTHROPIC), json=BODY)
    assert again.status_code == 409

    canceled = client.delete(URL, headers=_headers(key)).json()
    assert canceled["state"] == "canceled"
    record = _stored(user)
    assert record is not None and record.credentials is None, "canceling deletes the keys"


def test_asking_needs_an_anthropic_key(key: str, started: list[bool]) -> None:
    response = client.post(URL, headers=_headers(key, finnhub=FINNHUB), json=BODY)

    assert response.status_code == 422 and "Anthropic" in response.json()["detail"]
    assert started == []


def test_the_job_makes_the_list_with_hours_to_wait_and_deletes_the_keys(
    user: User, key: str, started: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post(URL, headers=_headers(key, anthropic=ANTHROPIC, finnhub=FINNHUB), json=BODY)
    made: list[tuple[PicksRequest, int, bool]] = []
    made_id = uuid4()

    async def make(user_id: str, request: PicksRequest, api_key: Any, handoff: bool = True) -> Any:
        made.append((request, picks_route.RUN_LIMIT.get(), handoff))
        return type("Made", (), {"id": made_id})()

    monkeypatch.setattr(job, "make_scheduled_picks", make)

    assert asyncio.run(job.run_background_picks_due()) == 1

    request, limit, handoff = made[0]
    assert request.wait_seconds == 3 * 3600
    assert limit == storage.BACKGROUND_RUN_SECONDS, "it may run for hours, not one"
    assert handoff is False, "the request carries its own handoff"
    assert picks_route.RUN_LIMIT.get() == picks_route.RUN_SECONDS
    status = client.get(URL, headers=_headers(key)).json()
    assert status["state"] == "done" and status["picks_id"] == str(made_id)
    record = _stored(user)
    assert record is not None and record.credentials is None
    # Nothing is left waiting, so another job makes nothing.
    assert asyncio.run(job.run_background_picks_due()) == 0


@pytest.mark.parametrize("fails", [False, True])
def test_a_list_pays_for_the_cache_commands_it_sent(
    fails: bool, user: User, key: str, started: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the host's rate, beside its time on the server, whether or not it was made."""
    client.post(URL, headers=_headers(key, anthropic=ANTHROPIC, finnhub=FINNHUB), json=BODY)
    charged: list[int] = []

    async def make(*args: Any, **kwargs: Any) -> Any:
        for _ in range(3):
            await cache_set("quote", "1", 60)
        if fails:
            raise RuntimeError("Finnhub could not be reached.")
        return type("Made", (), {"id": uuid4()})()

    async def charge(session: Any, user_id: str, cost: int, run_id: str | None) -> None:
        charged.append(cost)

    monkeypatch.setattr(job, "make_scheduled_picks", make)
    monkeypatch.setattr(job, "charge_usage", charge)
    monkeypatch.setattr(job, "run_cost_micros", lambda seconds: 7)
    # A hundredth of a cent a command.
    monkeypatch.setattr(get_settings(), "cache_100k_commands_usd", 10.0)
    configure_cache(FakeAsyncRedis(decode_responses=True))
    try:
        assert asyncio.run(job.run_background_picks_due()) == 1
    finally:
        configure_cache(None)

    assert charged == [307]


def test_a_failed_run_says_why_without_the_key(
    user: User, key: str, started: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post(URL, headers=_headers(key, anthropic=ANTHROPIC, finnhub=FINNHUB), json=BODY)

    async def make(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"'https://finnhub.io/api/v1/news?token={FINNHUB}' failed")

    monkeypatch.setattr(job, "make_scheduled_picks", make)
    asyncio.run(job.run_background_picks_due())

    status = client.get(URL, headers=_headers(key)).json()
    assert status["state"] == "failed"
    assert "finnhub.io" in status["error"] and FINNHUB not in status["error"]


def test_the_wait_plans_name_the_wait_that_gathers_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With more stocks than an hour of a free plan covers, no choice is complete, and the
    full plan is the longer wait that is."""

    async def minute_room() -> tuple[int, int]:
        return 60, 60

    async def plan(
        news_wanted: int,
        horizon_days: float | None,
        wait_seconds: float = 0,
        signals_wanted: int | None = None,
        peers_wanted: int = 0,
    ) -> picks_route.FetchPlan:
        minutes = 1 + int(wait_seconds // 60)
        done = minutes >= 90
        return picks_route.FetchPlan(
            news=news_wanted,
            calendar_days=90,
            signals=news_wanted if done else min(news_wanted, minutes * 10),
            minutes=minutes,
            more=None if done else "more",
            requests=minutes * 60,
            full_minutes=90,
        )

    monkeypatch.setattr(picks_route, "_minute_room", minute_room)
    monkeypatch.setattr(picks_route, "plan_requests", plan)

    plans = asyncio.run(picks_route.wait_plans([("Candidates", 2000)], 30, most=2000))

    assert not any(choice.complete for choice in plans.choices)
    assert plans.full is not None and plans.full.complete
    assert plans.full.wait_seconds == 89 * 60


def test_a_prompt_is_made_in_the_background_without_the_anthropic_key(
    user: User, key: str, started: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prompt for Claude outside the app gathers the same data with hours to wait,
    stores only the market data keys, and is then read back to paste."""
    body = {**BODY, "kind": "prompt"}
    assert client.get(f"{URL}/request", headers=_headers(key)).status_code == 404
    response = client.post(
        URL, headers=_headers(key, anthropic=ANTHROPIC, finnhub=FINNHUB), json=body
    )
    assert response.status_code == 200, response.text
    # Any device can say what the prompt holds, whatever its own form says.
    held = client.get(f"{URL}/request", headers=_headers(key)).json()
    assert held["profile"]["risk_tolerance"] == "moderate" and held["wait_seconds"] == 3 * 3600
    record = _stored(user)
    assert record is not None and record.credentials
    assert json.loads(decrypt_secret(record.credentials).get_secret_value()) == {
        "finnhub": FINNHUB
    }, "the Anthropic key is never stored for a prompt"
    assert client.get(f"{URL}/prompt", headers=_headers(key)).status_code == 404

    asked: list[tuple[PicksRequest, int]] = []
    exported = {
        "prompt": "# Claude's Picks",
        "prompt_tokens": 1000,
        "tokens_counted": False,
        "filename": "pyqxel-claudes-picks-prompt.md",
    }

    async def prompt(user_id: str, request: PicksRequest) -> Any:
        asked.append((request, picks_route.RUN_LIMIT.get()))
        return type("Exported", (), {"model_dump": lambda self, mode: {**exported}})()

    async def no_picks(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a prompt run writes no picks")

    monkeypatch.setattr(job, "make_picks_prompt", prompt)
    monkeypatch.setattr(job, "make_scheduled_picks", no_picks)

    assert asyncio.run(job.run_background_picks_due()) == 1

    request, limit = asked[0]
    assert request.wait_seconds == 3 * 3600 and limit == storage.BACKGROUND_RUN_SECONDS
    status = client.get(URL, headers=_headers(key)).json()
    assert status["state"] == "done" and status["kind"] == "prompt" and status["prompt_ready"]
    assert _stored(user).credentials is None  # type: ignore[union-attr]


@contextlib.contextmanager
def _connections_closed_while_gathering(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """While the data is gathered, the database closes every connection a session holds
    idle, as Neon does after hours of waiting: using or closing such a session then fails.
    Yields the sessions it found holding one."""
    holding: set[Session] = set()
    found: list[str] = []

    def began(session: Session, transaction: Any, connection: Any) -> None:
        holding.add(session)

    def ended(session: Session, transaction: Any) -> None:
        if transaction.parent is None:
            holding.discard(session)

    def closed(*args: Any, **kwargs: Any) -> None:
        raise OperationalError("ROLLBACK", None, Exception("the connection is closed"))

    async def backdrop(*args: Any, **kwargs: Any) -> Any:
        for session in list(holding):
            found.append(repr(session))
            for name in ("close", "rollback", "commit", "execute"):
                setattr(session, name, closed)
        raise ProviderNotConfiguredError("No Finnhub key.")

    async def none(symbols: Any, failed: Any = None) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(picks_route, "fetch_picks_backdrop", backdrop)
    monkeypatch.setattr(picks_route, "_signals", none)
    monkeypatch.setattr(picks_route, "_peer_lists", none)
    event.listen(Session, "after_begin", began)
    event.listen(Session, "after_transaction_end", ended)
    try:
        yield found
    finally:
        event.remove(Session, "after_begin", began)
        event.remove(Session, "after_transaction_end", ended)


QUICK = {"profile": {"risk_tolerance": "moderate"}, "wait_seconds": 3 * 3600, "web_search": False}


@pytest.mark.usefixtures("screener")
def test_a_prompt_survives_the_database_closing_connections_while_it_gathers(
    key: str, started: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hours of gathering outlast any idle database connection, so the background prompt
    holds none open while it gathers, and is stored when it ends."""
    body = {**BODY, "request": QUICK, "kind": "prompt"}
    assert client.post(URL, headers=_headers(key, finnhub=FINNHUB), json=body).status_code == 200

    with _connections_closed_while_gathering(monkeypatch) as held:
        assert asyncio.run(job.run_background_picks_due()) == 1

    assert held == [], "no session is held open across the gathering"
    status = client.get(URL, headers=_headers(key)).json()
    assert status["state"] == "done" and status["prompt_ready"] and not status["error"], status
    exported = client.get(f"{URL}/prompt", headers=_headers(key)).json()
    assert "BIG" in exported["prompt"]


@pytest.mark.usefixtures("screener")
def test_background_picks_survive_the_database_closing_connections_while_they_gather(
    key: str, started: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A list made in the background (the scheduled picks' path) holds no session open
    while it gathers, so the list is stored."""
    body = {**BODY, "request": QUICK}
    assert (
        client.post(URL, headers=_headers(key, anthropic=ANTHROPIC), json=body).status_code == 200
    )

    with _connections_closed_while_gathering(monkeypatch) as held:
        assert asyncio.run(job.run_background_picks_due()) == 1

    assert held == []
    status = client.get(URL, headers=_headers(key)).json()
    assert status["state"] == "done" and status["picks_id"] and not status["error"], status


@pytest.mark.usefixtures("screener")
def test_picks_in_the_app_hold_no_session_while_they_gather(
    key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The in-app list and the exported prompt read the screener in short sessions too."""
    request = {**QUICK, "wait_seconds": 60}
    with _connections_closed_while_gathering(monkeypatch) as held:
        made = client.post(
            "/api/v1/picks", headers=_headers(key, anthropic=ANTHROPIC), json=request
        )
        exported = client.post("/api/v1/picks/prompt", headers=_headers(key), json=request)

    assert made.status_code == 200, made.text
    assert exported.status_code == 200, exported.text
    assert held == []


def test_a_prompt_needs_no_anthropic_key(key: str, started: list[bool]) -> None:
    response = client.post(
        URL, headers=_headers(key, finnhub=FINNHUB), json={**BODY, "kind": "prompt"}
    )

    assert response.status_code == 200 and response.json()["kind"] == "prompt"
