"""What a key made for a script may not do, and removing a linked GitHub or Google account."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from app.api import sign_in_ways
from app.api.v1.endpoints import signin
from app.core.config import Settings
from app.core.oauth import Identity
from app.db.session import get_sessionmaker
from app.db.tables import IdentityRecord, UserRecord
from app.db.users import authenticate, create_api_key, link_identity
from app.main import app
from tests.conftest import make_user

pytestmark = pytest.mark.usefixtures("real_auth")

SETTINGS = Settings(
    github_client_id="gh",
    github_client_secret=SecretStr("gh-secret"),
    google_client_id="g",
    google_client_secret=SecretStr("g-secret"),
)

SCRIPTS_MAY: set[tuple[str, str]] = {
    # What a script is for: refreshes, schedules, and saved values, and lowering a limit.
    ("PUT", "/api/v1/me/limits"),
    ("PUT", "/api/v1/me/saved"),
    ("PUT", "/api/v1/me/nightly-refresh"),
    ("DELETE", "/api/v1/me/nightly-refresh"),
    ("POST", "/api/v1/me/nightly-refresh/custom-symbols"),
    ("POST", "/api/v1/me/nightly-refresh/sharing"),
    ("POST", "/api/v1/me/nightly-refresh/coverage"),
    ("POST", "/api/v1/me/schedule-conflicts"),
    ("PUT", "/api/v1/me/picks-schedule"),
    ("DELETE", "/api/v1/me/picks-schedule"),
    # Checked in the route: a key may revoke itself.
    ("DELETE", "/api/v1/me/api-keys/{key_id}"),
    # These ask for a sign-in from the last hour, or for a two-factor code.
    ("POST", "/api/v1/me/two-factor/setup"),
    ("POST", "/api/v1/me/two-factor/enable"),
    ("POST", "/api/v1/me/two-factor/recovery-codes"),
    ("POST", "/api/v1/me/two-factor/disable"),
    ("POST", "/api/v1/me/two-factor/recovery/cancel"),
}
"""The changes under ``/me`` a script key may ask for."""


@pytest.fixture(autouse=True)
def _providers(monkeypatch: pytest.MonkeyPatch, isolated_storage: None) -> None:
    monkeypatch.setattr(sign_in_ways, "get_settings", lambda: SETTINGS)
    monkeypatch.setattr(signin, "get_settings", lambda: SETTINGS)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app, base_url="http://testserver", follow_redirects=False) as found:
        yield found


def _account(email: str, *providers: str) -> tuple[str, dict[str, str]]:
    """An account linked to ``providers``: its ID, and a key by who holds it: ``script``, and
    one signed in with each provider."""

    async def make() -> tuple[str, dict[str, str]]:
        user = await make_user(email)
        async with get_sessionmaker()() as session:
            keys = {"script": (await create_api_key(session, user.id, "script")).key}
            for provider in providers:
                await link_identity(session, user.id, provider, f"{provider}-1", email)
                issued = await create_api_key(session, user.id, "web", signed_in_with=provider)
                keys[provider] = issued.key
        return user.id, keys

    return asyncio.run(make())


def _bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _works(key: str) -> bool:
    async def check() -> bool:
        async with get_sessionmaker()() as session:
            return await authenticate(session, key) is not None

    return asyncio.run(check())


def _linked(client: TestClient, key: str) -> dict[str, dict[str, Any]]:
    body = client.get("/api/v1/me/linked-accounts", headers=_bearer(key)).json()
    return {account["provider"]: account for account in body["accounts"]}


def _depends_on(dependant: Any, call: Any) -> bool:
    return any(found.call is call or _depends_on(found, call) for found in dependant.dependencies)


def test_every_account_change_says_whether_a_script_key_may_make_it() -> None:
    checked = 0
    for route in iter_route_contexts(app.routes):
        path = route.path or ""
        if not path.startswith("/api/v1/me") or path == "/api/v1/me/admin":
            continue
        for method in (route.methods or set()) - {"GET", "HEAD"}:
            guarded = _depends_on(route.dependant, sign_in_ways.require_person)
            assert guarded != ((method, path) in SCRIPTS_MAY), f"{method} {path}"
            checked += guarded
    assert checked >= 10


def test_a_script_key_cannot_take_over_or_delete_an_account(client: TestClient) -> None:
    _, keys = _account("owner@example.com", "github")
    script, person = _bearer(keys["script"]), _bearer(keys["github"])
    listed = client.get("/api/v1/me/api-keys", headers=script).json()
    ids = {key["name"]: key["id"] for key in listed}

    refused = client.post("/api/v1/me/api-keys", headers=script, json={"name": "another"})
    assert refused.status_code == 403 and "script key" in refused.json()["detail"]
    assert client.delete(f"/api/v1/me/api-keys/{ids['web']}", headers=script).status_code == 403
    assert client.delete("/api/v1/me", headers=script).status_code == 403
    top_up = {"enabled": False}
    billing = client.put("/api/v1/me/billing/auto-top-up", headers=script, json=top_up)
    assert billing.status_code == 403
    assert _works(keys["github"])

    made = client.post("/api/v1/me/api-keys", headers=person, json={"name": "another"})
    assert made.status_code == 201
    itself = client.delete(f"/api/v1/me/api-keys/{ids['script']}", headers=script)
    assert itself.status_code == 204 and not _works(keys["script"])


def test_a_script_key_does_everything_where_nothing_else_signs_in(client: TestClient) -> None:
    """An account made from the command line, on a server with no other sign-in."""
    _, keys = _account("self-hosted@example.com")
    script = _bearer(keys["script"])
    assert client.post("/api/v1/me/api-keys", headers=script, json={"name": "b"}).is_success
    assert client.delete("/api/v1/me", headers=script).status_code == 204


def test_removing_a_linked_account_signs_its_devices_out_and_keeps_it_out(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id, keys = _account("owner@example.com", "github", "google")
    person = _bearer(keys["google"])
    github = _linked(client, keys["google"])["github"]
    assert github["removable"] and not github["removed"]
    path = f"/api/v1/me/linked-accounts/{github['id']}"
    assert (
        client.post(f"{path}/remove", headers=_bearer(keys["script"]), json={}).status_code == 403
    )

    removed = client.post(f"{path}/remove", headers=person, json={})

    assert removed.status_code == 200
    assert not _works(keys["github"]) and _works(keys["google"]) and _works(keys["script"])
    assert _linked(client, keys["google"])["google"]["removable"] is False

    async def identity(*args: Any) -> Identity:
        return Identity(subject="github-1", email="owner@example.com")

    monkeypatch.setattr("app.core.oauth.OAuthProvider.identity", identity)

    def sign_in() -> str:
        started = client.get("/api/v1/auth/github/start")
        state = started.headers["location"].split("state=")[1].split("&")[0]
        back = client.get(
            "/api/v1/auth/github/callback", params={"code": "the-code", "state": state}
        )
        return str(back.headers["location"])

    # Its email matches the account's, which would link a new one: a removed one stays out.
    assert "removed" in sign_in()
    assert client.post(f"{path}/allow", headers=person, json={}).status_code == 200
    assert "#key=" in sign_in()

    async def owners() -> list[str]:
        async with get_sessionmaker()() as session:
            return list(
                await session.scalars(
                    select(IdentityRecord.user_id).where(IdentityRecord.subject == "github-1")
                )
            )

    assert asyncio.run(owners()) == [user_id]


def test_the_only_way_to_sign_in_cannot_be_removed(client: TestClient) -> None:
    _, keys = _account("one-way@example.com", "github")
    github = _linked(client, keys["github"])["github"]
    assert github["removable"] is False

    refused = client.post(
        f"/api/v1/me/linked-accounts/{github['id']}/remove",
        headers=_bearer(keys["github"]),
        json={},
    )

    assert refused.status_code == 409 and "only way" in refused.json()["detail"]
    assert _works(keys["github"])


def test_removing_a_linked_account_needs_a_code_with_two_factor_on(client: TestClient) -> None:
    user_id, keys = _account("careful@example.com", "github", "google")
    github = _linked(client, keys["google"])["github"]

    async def turn_on() -> None:
        async with get_sessionmaker()() as session:
            account = await session.get(UserRecord, user_id)
            assert account is not None
            account.totp_secret = "encrypted"
            await session.commit()

    asyncio.run(turn_on())
    refused = client.post(
        f"/api/v1/me/linked-accounts/{github['id']}/remove",
        headers=_bearer(keys["google"]),
        json={},
    )
    assert refused.status_code == 400 and "code" in refused.json()["detail"]
    assert _works(keys["github"])
