"""Tests for the oldest app version served (``X-PyQxel-Version``): old and headerless apps
are asked to update, malformed versions are refused, the website and scripts are served
as before, and each sign-in records the app version that last used it."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.core import app_versions
from app.core.app_versions import minimum_app_version, parse_version
from app.db.session import get_sessionmaker
from app.db.users import User, create_api_key, list_api_keys
from app.main import app
from app.version import __version__

APP = {"Origin": "tauri://localhost"}
ME = "/api/v1/me"


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def minimum(monkeypatch: pytest.MonkeyPatch) -> str:
    """A server whose own version is 0.3.0 and whose minimum is 0.3.0."""
    monkeypatch.setattr(app_versions, "__version__", "0.3.0")
    return "0.3.0"


def test_versions_are_read_strictly() -> None:
    assert parse_version("0.3.0") == (0, 3, 0)
    assert parse_version(" 10.20.30 ") == (10, 20, 30)
    for bad in (None, "", "0.3", "0.3.0.1", "v0.3.0", "0.3.0-beta", "0.3.x", "1" * 30, "١.٢.٣"):
        assert parse_version(bad) is None, bad


def test_the_website_and_scripts_need_no_version(client: TestClient, minimum: str) -> None:
    assert client.get(ME).status_code == 200
    assert client.get(ME, headers={"Origin": "https://pyqxel.example"}).status_code == 200


def test_released_apps_without_a_version_are_asked_to_update(
    client: TestClient, minimum: str
) -> None:
    """v0.1.0 and v0.2.0 send no version; their origin gives them away, and the answer
    carries the CORS header so the app can read and show it."""
    for origin in ("tauri://localhost", "http://tauri.localhost"):
        old = client.get(ME, headers={"Origin": origin})
        assert old.status_code == 426
        assert "Please update to version 0.3.0" in old.json()["detail"]
        assert old.headers["access-control-allow-origin"] == origin


def test_apps_below_the_minimum_are_asked_to_update(client: TestClient, minimum: str) -> None:
    assert client.get(ME, headers={**APP, "X-PyQxel-Version": "0.2.9"}).status_code == 426
    assert client.get(ME, headers={**APP, "X-PyQxel-Version": "0.3.0"}).status_code == 200
    assert client.get(ME, headers={**APP, "X-PyQxel-Version": "1.0.0"}).status_code == 200
    # Below the minimum is refused from any origin, not only the apps'.
    assert client.get(ME, headers={"X-PyQxel-Version": "0.1.0"}).status_code == 426


@pytest.mark.parametrize(
    "version", ["", "latest", "0.3", "0.3.0.0", "0.3.0; DROP TABLE users", "9" * 40, "0.3.0-rc1"]
)
def test_malformed_versions_are_refused(client: TestClient, minimum: str, version: str) -> None:
    answer = client.get(ME, headers={**APP, "X-PyQxel-Version": version})
    assert answer.status_code == 400
    assert "X-PyQxel-Version" in answer.json()["detail"]


def test_a_spoofed_version_gains_nothing(client: TestClient, minimum: str) -> None:
    """The header is the client's to write, so it only decides whether to ask for an
    update: it never stands in for a key."""
    answer = client.get(ME, headers={**APP, "X-PyQxel-Version": "99.0.0", "Authorization": ""})
    assert answer.status_code in (200, 401)
    assert client.get("/api/v1/me", headers={"X-PyQxel-Version": "99.99.99"}).status_code == 200


def test_the_minimum_is_never_above_the_servers_own_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An app built from the same code as the server always works, even before the
    version that raised the minimum is released."""
    monkeypatch.setattr(app_versions, "__version__", "0.2.0")
    assert minimum_app_version() == (0, 2, 0)
    monkeypatch.setattr(app_versions, "__version__", "0.4.1")
    assert minimum_app_version() == (0, 3, 0)


def test_pages_outside_the_api_are_left_alone(client: TestClient, minimum: str) -> None:
    assert client.get("/health", headers=APP).status_code != 426


@pytest.mark.usefixtures("real_auth")
def test_each_sign_in_shows_the_app_version_that_last_used_it(
    client: TestClient, user: User
) -> None:
    async def key() -> str:
        async with get_sessionmaker()() as session:
            return (await create_api_key(session, user.id, "Mac", signed_in_with="github")).key

    mac = asyncio.run(key())
    signed = {"Authorization": f"Bearer {mac}"}
    assert client.get(ME, headers=signed).status_code == 200
    assert client.get(ME, headers={**signed, **APP, "X-PyQxel-Version": __version__}).is_success

    async def versions() -> list[str | None]:
        async with get_sessionmaker()() as session:
            return [found.app_version for found in await list_api_keys(session, user.id)]

    assert asyncio.run(versions()) == [__version__]
    listed = client.get("/api/v1/me/api-keys", headers=signed)
    assert listed.status_code == 200 and listed.json()[0]["app_version"] == __version__
