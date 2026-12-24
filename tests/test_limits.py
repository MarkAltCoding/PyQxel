"""Tests for limits on what one account may hold open or store (``app.api.limits``), and on
numbers in a request that a route could not use."""

from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.models.research import AnalysisDelta
from app.api import limits
from app.api.v1.endpoints import quotes, strategy_assistant
from app.core.credentials import key_limits_from
from app.db.users import User
from app.main import app

client = TestClient(app)

STREAM = "/api/v1/backtests/assistant/stream"
QUESTION = {"code": "def strategy(bars): ...", "message": "Why?"}


def _routes() -> Iterator[RouteContext]:
    """Every API route the app serves, those of included routers too."""
    for route in iter_route_contexts(app.routes):
        if isinstance(route.original_route, APIRoute):
            yield route


def _depends_on(dependant: Dependant, call: object) -> bool:
    return dependant.call is call or any(
        _depends_on(inner, call) for inner in dependant.dependencies
    )


def test_every_stream_is_limited_for_each_account() -> None:
    """A streamed route added later has to count its streams too."""
    streams = [r for r in _routes() if r.response_class is EventSourceResponse]
    assert len(streams) >= 5
    for route in streams:
        assert _depends_on(route.dependant, limits.one_stream), route.path


def test_every_saved_import_is_limited_for_each_account() -> None:
    saves = [
        route
        for route in _routes()
        if (route.path or "").endswith("/import") and (route.summary or "").startswith("Save ")
    ]
    assert len(saves) >= 4
    for route in saves:
        assert _depends_on(route.dependant, limits.one_import), route.path


def test_a_stream_counts_until_its_last_event(user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    during: list[int] = []

    async def stream(request: object, *, client: Any) -> AsyncIterator[object]:
        for text in ("one", "two"):
            during.append(limits._open[("stream", user.id)])
            yield AnalysisDelta(channel="thinking", text=text)

    monkeypatch.setattr(strategy_assistant, "stream_assistant_reply", stream)
    assert client.post(STREAM, json=QUESTION).status_code == 200
    assert during == [1, 1], "the stream was not counted while it was being sent"
    assert ("stream", user.id) not in limits._open

    monkeypatch.setitem(limits._open, ("stream", user.id), limits.STREAMS_PER_ACCOUNT)
    refused = client.post(STREAM, json=QUESTION)
    assert refused.status_code == 429 and refused.headers["Retry-After"]
    assert len(during) == 2, "a refused stream started"


def test_one_account_may_hold_only_so_many_quote_connections(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quotes, "SOCKETS_PER_ACCOUNT", 1)
    with client.websocket_connect("/api/v1/ws/quotes"):
        with pytest.raises(WebSocketDisconnect) as refused:
            with client.websocket_connect("/api/v1/ws/quotes"):
                pass
        assert refused.value.code == 1008
    assert ("socket", user.id) not in limits._open
    with client.websocket_connect("/api/v1/ws/quotes"):
        pass  # Room again once the first has closed.


def test_an_oversized_quote_command_is_refused() -> None:
    with client.websocket_connect("/api/v1/ws/quotes") as socket:
        socket.send_text("x" * (quotes.MAX_COMMAND_LENGTH + 1))
        assert "too long" in socket.receive_json()["detail"]


def test_imports_stop_at_the_hours_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "IMPORTS_AN_HOUR", 1)
    path = "/api/v1/picks/import"
    assert client.post(path, json={}).status_code == 422
    refused = client.post(path, json={})
    assert refused.status_code == 429 and int(refused.headers["Retry-After"]) > 0


@pytest.mark.parametrize("number", ["²", "٣", "9" * 5000, "-1", ""])
def test_a_malformed_key_limit_is_ignored(number: str) -> None:
    assert key_limits_from({"X-PyQxel-Key-Limits": f"tiingo=3,fmp={number}"}) == {"tiingo": 3}


@pytest.mark.parametrize("count", ["²", "9" * 5000])
def test_a_malformed_price_limit_is_refused(count: str) -> None:
    answer = client.get(
        "/api/v1/me/nightly-refresh",
        params={"use_key": "tiingo", "price_limit": f"tiingo:{count}"},
    )
    assert answer.status_code == 422


@pytest.mark.parametrize(
    "path", ["/api/v1/analyses", "/api/v1/backtests", "/api/v1/portfolio/simulations"]
)
def test_an_offset_past_what_a_database_counts_to_is_refused(path: str) -> None:
    assert client.get(path, params={"offset": 10**30}).status_code == 422
    assert client.get(path, params={"offset": 1000}).status_code == 200


def test_a_position_too_large_to_total_is_refused() -> None:
    holding = {"symbol": "ALFA", "shares": 1e300}
    assert client.put("/api/v1/portfolio/holdings", json={"holdings": [holding]}).status_code == 422
