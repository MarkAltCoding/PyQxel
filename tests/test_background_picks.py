"""Claude's Picks made in the background: a list that gathers all the data, however long
that takes, made by the nightly job with the keys stored only until it ends."""

import asyncio
import json
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.api.v1.endpoints import picks as picks_route
from app.core.security import decrypt_secret
from app.db import background_picks as storage
from app.db.session import get_sessionmaker
from app.db.tables import BackgroundPicksRecord
from app.db.users import User
from app.jobs import nightly as job
from app.main import app
from app.models.picks import PicksRequest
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
    response = client.post(
        URL, headers=_headers(key, anthropic=ANTHROPIC, finnhub=FINNHUB), json=body
    )
    assert response.status_code == 200, response.text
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

    async def prompt(session: Any, user_id: str, request: PicksRequest) -> Any:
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


def test_a_prompt_is_kept_when_its_first_connection_was_closed(
    user: User, key: str, started: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hours of gathering can outlast the idle database connection a background prompt
    began with; closing it then fails, but the finished prompt is still stored."""
    response = client.post(
        URL, headers=_headers(key, finnhub=FINNHUB), json={**BODY, "kind": "prompt"}
    )
    assert response.status_code == 200, response.text
    exported = {
        "prompt": "# Claude's Picks",
        "prompt_tokens": 1000,
        "tokens_counted": False,
        "filename": "pyqxel-claudes-picks-prompt.md",
    }

    async def prompt(session: Any, user_id: str, request: PicksRequest) -> Any:
        async def closed() -> None:
            raise OperationalError("ROLLBACK", None, Exception("the connection is closed"))

        session.close = closed
        return type("Exported", (), {"model_dump": lambda self, mode: {**exported}})()

    monkeypatch.setattr(job, "make_picks_prompt", prompt)

    assert asyncio.run(job.run_background_picks_due()) == 1

    status = client.get(URL, headers=_headers(key)).json()
    assert status["state"] == "done" and status["prompt_ready"], status


def test_a_prompt_needs_no_anthropic_key(key: str, started: list[bool]) -> None:
    response = client.post(
        URL, headers=_headers(key, finnhub=FINNHUB), json={**BODY, "kind": "prompt"}
    )

    assert response.status_code == 200 and response.json()["kind"] == "prompt"
