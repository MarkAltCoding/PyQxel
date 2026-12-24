"""Tests for two-factor sign-in: authenticator codes, turning it on and off, recovery codes,
the code step of every way of signing in, apps released before it, and the limits on
guessing.

The clock the codes are computed from is the test's own, so a test can move to the next
30-second step instead of waiting for it.
"""

import asyncio
import base64
import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import delete, select, update

from app.api import mail
from app.api.v1.endpoints import password_signin, signin, two_factor
from app.core import totp
from app.core.config import Settings, get_settings
from app.core.email import Email
from app.core.passwords import hash_password
from app.core.security import generate_encryption_key
from app.db import sent_emails
from app.db import tables as two_factor_tables
from app.db.session import get_sessionmaker
from app.db import users as user_storage
from app.db.tables import (
    ApiKeyRecord,
    IdentityRecord,
    TwoFactorRecoveryCodeRecord,
    TwoFactorRecoveryRecord,
    UserRecord,
)
from app.db.users import User, authenticate, create_api_key, list_api_keys
from app.main import app

PASSWORD = "correct horse battery staple"
SITE = "https://pyqxel.example"
START = 1_800_000_000.0
"""The test clock's first moment, at the start of a 30-second step."""


class Clock:
    """The time codes are computed from, moved on by hand."""

    def __init__(self) -> None:
        self.now = START

    def step(self, count: int = 1) -> None:
        self.now += totp.STEP_SECONDS * count


class Mailbox:
    def __init__(self) -> None:
        self.sent: list[Email] = []

    async def send(self, email: Email) -> None:
        self.sent.append(email)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    moments = Clock()
    monkeypatch.setattr(totp, "clock", lambda: moments.now)
    return moments


@pytest.fixture(autouse=True)
def encryption(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        get_settings(), "credentials_encryption_key", SecretStr(generate_encryption_key())
    )


@pytest.fixture(autouse=True)
def recent_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """Count the test account's requests, which send no key, as a recent sign-in;
    ``test_turning_it_on_needs_a_recent_sign_in`` checks the real rule."""

    async def recent(*args: object) -> bool:
        return True

    monkeypatch.setattr(two_factor, "signed_in_recently", recent)


@pytest.fixture
def mailbox(monkeypatch: pytest.MonkeyPatch) -> Mailbox:
    """A server that sends email, caught here, with GitHub sign-in set up."""
    box = Mailbox()
    settings = Settings(
        public_url=SITE,
        smtp_host="smtp.example",
        smtp_username="a@b.example",
        smtp_password=SecretStr("p"),
        email_from="PyQxel <a@b.example>",
        github_client_id="gh-client",
        github_client_secret=SecretStr("gh-secret"),
    )
    for module in (password_signin, signin, two_factor, mail):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    for module in (password_signin, two_factor, mail):
        monkeypatch.setattr(module, "email_sender", lambda settings: box)
    return box


@pytest.fixture
def client() -> TestClient:
    return TestClient(app, follow_redirects=False)


def _code(secret: str, clock: Clock, offset: int = 0) -> str:
    return totp.code_at(secret, totp.current_step(clock.now) + offset)


def _turn_on(client: TestClient, clock: Clock, **headers: str) -> tuple[str, list[str]]:
    """Turn two-factor sign-in on for the signed-in account; return the secret and the
    recovery codes, and move the clock past the step the confirming code used."""
    setup = client.post("/api/v1/me/two-factor/setup", headers=headers)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    enabled = client.post(
        "/api/v1/me/two-factor/enable", json={"code": _code(secret, clock)}, headers=headers
    )
    assert enabled.status_code == 200, enabled.text
    clock.step()
    return secret, enabled.json()["recovery_codes"]


async def _set_password(email: str) -> None:
    async with get_sessionmaker()() as session:
        record = await session.scalar(select(UserRecord).where(UserRecord.email == email))
        assert record is not None
        record.password_hash = hash_password(PASSWORD)
        await session.commit()


def _password_sign_in(client: TestClient, *, two_factor: bool | None = True, **headers: str) -> Any:
    body: dict[str, Any] = {"email": "tester@example.com", "password": PASSWORD}
    if two_factor is not None:
        body["two_factor"] = two_factor
    return client.post("/api/v1/auth/password/sign-in", json=body, headers=headers)


def _finish(client: TestClient, token: str, code: str, **headers: str) -> Any:
    return client.post(
        "/api/v1/auth/two-factor", json={"token": token, "code": code}, headers=headers
    )


async def _email_for(key: str) -> str | None:
    async with get_sessionmaker()() as session:
        user = await authenticate(session, key)
        return None if user is None else user.email


# The codes themselves


@pytest.mark.parametrize(
    ("moment", "expected"),
    [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")],
)
def test_codes_match_rfc_6238(moment: int, expected: str) -> None:
    """The RFC's SHA-1 test vectors, cut to six digits."""
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert totp.code_at(secret, moment // 30) == expected


def test_a_code_is_accepted_one_step_either_side() -> None:
    secret = totp.new_secret()
    now = START + 10
    step = totp.current_step(now)
    for offset in (-1, 0, 1):
        assert totp.matching_step(secret, totp.code_at(secret, step + offset), now) == step + offset
    assert totp.matching_step(secret, totp.code_at(secret, step + 2), now) is None


def test_recovery_codes_are_long_and_read_however_they_are_typed() -> None:
    codes = totp.new_recovery_codes()
    assert len(codes) == 10 and len(set(codes)) == 10
    code = codes[0]
    assert len(code) == 19 and code.count("-") == 3
    assert totp.recovery_code(code.upper().replace("-", " ")) == code.replace("-", "")
    assert totp.recovery_code("123456") is None


def test_the_setup_link_names_pyqxel_and_the_account() -> None:
    uri = totp.setup_uri("ABCDEF", "someone@example.com")
    assert uri.startswith("otpauth://totp/PyQxel:someone@example.com?")
    query = parse_qs(urlsplit(uri).query)
    assert query["secret"] == ["ABCDEF"] and query["issuer"] == ["PyQxel"]


# Settings


def test_turning_it_on_needs_a_code_from_the_new_secret(client: TestClient, clock: Clock) -> None:
    assert client.get("/api/v1/me/two-factor").json()["enabled"] is False
    secret = client.post("/api/v1/me/two-factor/setup").json()["secret"]
    # Nothing changes until it is confirmed.
    assert client.get("/api/v1/me/two-factor").json()["enabled"] is False

    wrong = client.post("/api/v1/me/two-factor/enable", json={"code": "000000"})
    assert wrong.status_code == 400
    right = client.post("/api/v1/me/two-factor/enable", json={"code": _code(secret, clock)})
    assert right.status_code == 200
    status = client.get("/api/v1/me/two-factor").json()
    assert status["enabled"] is True and status["recovery_codes_left"] == 10
    assert client.post("/api/v1/me/two-factor/setup").status_code == 409


def test_enabling_without_a_setup_is_refused(client: TestClient) -> None:
    assert client.post("/api/v1/me/two-factor/enable", json={"code": "123456"}).status_code == 409


def test_it_needs_the_encryption_key(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "credentials_encryption_key", None)
    assert client.get("/api/v1/me/two-factor").json()["available"] is False
    assert client.post("/api/v1/me/two-factor/setup").status_code == 503


def test_the_secret_is_encrypted_and_the_recovery_codes_hashed(
    client: TestClient, clock: Clock, user: User
) -> None:
    secret, codes = _turn_on(client, clock)

    async def stored() -> tuple[str | None, list[str]]:
        async with get_sessionmaker()() as session:
            record = await session.get(UserRecord, user.id)
            hashes = list(await session.scalars(select(TwoFactorRecoveryCodeRecord.code_hash)))
            return (None if record is None else record.totp_secret), hashes

    kept, hashes = asyncio.run(stored())
    assert kept is not None and secret not in kept
    assert len(hashes) == 10
    assert not any(code.replace("-", "") in "".join(hashes) for code in codes)


def test_new_recovery_codes_need_a_code_and_replace_the_old(
    client: TestClient, clock: Clock
) -> None:
    secret, old = _turn_on(client, clock)
    refused = client.post("/api/v1/me/two-factor/recovery-codes", json={"code": "000000"})
    assert refused.status_code == 400
    made = client.post("/api/v1/me/two-factor/recovery-codes", json={"code": _code(secret, clock)})
    assert made.status_code == 200
    new = made.json()["recovery_codes"]
    assert set(new).isdisjoint(old)
    clock.step()
    stale = client.post("/api/v1/me/two-factor/disable", json={"code": old[0]})
    assert stale.status_code == 400
    assert client.post("/api/v1/me/two-factor/disable", json={"code": new[0]}).status_code == 200


def test_turning_it_off_needs_a_current_code_and_says_so_by_email(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    secret, _ = _turn_on(client, clock)
    assert client.post("/api/v1/me/two-factor/disable", json={"code": "999999"}).status_code == 400
    off = client.post("/api/v1/me/two-factor/disable", json={"code": _code(secret, clock)})
    assert off.status_code == 200 and off.json()["enabled"] is False
    assert off.json()["recovery_codes_left"] == 0
    assert any("turned off" in email.subject for email in mailbox.sent)
    assert client.post("/api/v1/me/two-factor/disable", json={"code": "123456"}).status_code == 409


@pytest.mark.usefixtures("real_auth")
def test_turning_it_on_can_sign_out_every_other_device(
    client: TestClient, clock: Clock, user: User
) -> None:
    async def keys() -> tuple[str, str, str]:
        async with get_sessionmaker()() as session:
            here = await create_api_key(session, user.id, "here", signed_in_with="github")
            there = await create_api_key(session, user.id, "there", signed_in_with="email")
            script = await create_api_key(session, user.id, "script")
            return here.key, there.key, script.key

    here, there, script = asyncio.run(keys())
    headers = {"Authorization": f"Bearer {here}"}
    secret = client.post("/api/v1/me/two-factor/setup", headers=headers).json()["secret"]
    turned_on = client.post(
        "/api/v1/me/two-factor/enable",
        json={"code": _code(secret, clock), "sign_out_other_devices": True},
        headers=headers,
    )
    assert turned_on.status_code == 200 and turned_on.json()["signed_out"] == 1
    assert asyncio.run(_email_for(here)) == "tester@example.com"
    assert asyncio.run(_email_for(there)) is None
    assert asyncio.run(_email_for(script)) == "tester@example.com"


# Signing in


def test_a_password_sign_in_asks_for_the_code(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    secret, _ = _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))

    first = _password_sign_in(client)
    assert first.status_code == 200
    body = first.json()
    assert body["key"] is None and body["two_factor_token"]

    assert _finish(client, body["two_factor_token"], "000000").status_code == 400
    done = _finish(client, body["two_factor_token"], _code(secret, clock))
    assert done.status_code == 200
    assert asyncio.run(_email_for(done.json()["key"])) == "tester@example.com"
    # The token is used up, and so is the code.
    assert _finish(client, body["two_factor_token"], _code(secret, clock)).status_code == 400


def test_each_code_works_once(client: TestClient, clock: Clock, mailbox: Mailbox) -> None:
    secret, _ = _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    code = _code(secret, clock)
    first = _password_sign_in(client).json()["two_factor_token"]
    assert _finish(client, first, code).status_code == 200
    second = _password_sign_in(client).json()["two_factor_token"]
    assert _finish(client, second, code).status_code == 400
    # An earlier step's code is no use either, once a later one was accepted.
    assert _finish(client, second, _code(secret, clock, -1)).status_code == 400


def test_a_recovery_code_signs_in_once_and_is_reported(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    _, codes = _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    token = _password_sign_in(client).json()["two_factor_token"]
    done = _finish(client, token, codes[3].upper())
    assert done.status_code == 200 and done.json()["recovery_codes_left"] == 9
    assert any("recovery code" in email.subject for email in mailbox.sent)
    again = _password_sign_in(client).json()["two_factor_token"]
    assert _finish(client, again, codes[3]).status_code == 400


def test_released_apps_are_told_how_to_finish(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    """An app that does not send ``two_factor`` gets no key and no token, but a reason it
    can act on; accounts without two-factor sign in as before."""
    asyncio.run(_set_password("tester@example.com"))
    before = _password_sign_in(client, two_factor=None)
    assert before.status_code == 200 and before.json()["key"]

    _turn_on(client, clock)
    old_app = _password_sign_in(client, two_factor=None)
    assert old_app.status_code == 401
    detail = old_app.json()["detail"]
    assert "two-factor" in detail and "Update PyQxel" in detail and "GitHub" in detail


def test_choosing_a_password_by_email_still_asks_for_the_code(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    secret, _ = _turn_on(client, clock)
    client.post("/api/v1/auth/password/link", json={"email": "tester@example.com"})
    link = next(word for word in mailbox.sent[-1].text.split() if word.startswith(SITE))
    token = link.split("#token=", 1)[1]
    chosen = client.post("/api/v1/auth/password/set", json={"token": token, "password": PASSWORD})
    assert chosen.status_code == 200
    assert chosen.json()["key"] is None
    done = _finish(client, chosen.json()["two_factor_token"], _code(secret, clock))
    assert done.status_code == 200 and done.json()["key"]


def _github(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub answers as the test account's owner."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url.endswith("/login/oauth/access_token"):
            return httpx2.Response(200, json={"access_token": "provider-token"})
        if url == "https://api.github.com/user":
            return httpx2.Response(200, json={"id": 77, "login": "tester"})
        if url == "https://api.github.com/user/emails":
            return httpx2.Response(
                200, json=[{"email": "tester@example.com", "primary": True, "verified": True}]
            )
        return httpx2.Response(404)

    transport = httpx2.MockTransport(answer)
    real_client = httpx2.AsyncClient
    monkeypatch.setattr(
        "app.core.oauth.httpx2.AsyncClient", lambda **kwargs: real_client(transport=transport)
    )


def _github_callback(client: TestClient, **start: str) -> dict[str, str]:
    started = client.get("/api/v1/auth/github/start", params=start)
    state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
    back = client.get("/api/v1/auth/github/callback", params={"code": "c", "state": state})
    assert back.status_code == 303
    location = back.headers["location"]
    assert location.startswith("/signin#")
    return {name: values[0] for name, values in parse_qs(location.split("#", 1)[1]).items()}


def test_a_github_sign_in_asks_for_the_code_on_the_website(
    client: TestClient, clock: Clock, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret, _ = _turn_on(client, clock)
    _github(monkeypatch)
    fragment = _github_callback(client, next="/portfolio")
    assert "key" not in fragment and fragment["next"] == "/portfolio"
    done = _finish(client, fragment["two_factor"], _code(secret, clock))
    assert done.status_code == 200
    assert done.json()["next"] == "/portfolio" and done.json()["app_link"] is None
    assert asyncio.run(_email_for(done.json()["key"])) == "tester@example.com"


def test_an_app_sign_in_takes_its_code_in_the_browser_and_hands_the_app_a_code(
    client: TestClient, clock: Clock, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A released app starts and collects its sign-in as it always has; the code step
    happens in the browser between the two."""
    secret, _ = _turn_on(client, clock)
    _github(monkeypatch)
    verifier = "v" * 43
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    fragment = _github_callback(client, next="/", app=challenge)
    done = _finish(client, fragment["two_factor"], _code(secret, clock))
    assert done.status_code == 200
    body = done.json()
    assert body["key"] is None and body["app_link"].startswith("pyqxel://signin#")
    handoff = parse_qs(body["app_link"].split("#", 1)[1])["code"][0]
    collected = client.post(
        "/api/v1/auth/app/collect", json={"code": handoff, "verifier": verifier}
    )
    assert collected.status_code == 200
    assert asyncio.run(_email_for(collected.json()["key"])) == "tester@example.com"


def test_sign_ins_without_two_factor_are_unchanged(
    client: TestClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _github(monkeypatch)
    assert "key" in _github_callback(client)


# Attempts to get around it


@pytest.mark.usefixtures("real_auth")
def test_the_waiting_sign_in_token_is_not_an_api_key(
    client: TestClient, clock: Clock, mailbox: Mailbox, user: User
) -> None:
    async def key() -> str:
        async with get_sessionmaker()() as session:
            return (await create_api_key(session, user.id, "here", signed_in_with="email")).key

    here = asyncio.run(key())
    _turn_on(client, clock, Authorization=f"Bearer {here}")
    asyncio.run(_set_password("tester@example.com"))
    token = _password_sign_in(client).json()["two_factor_token"]
    refused = client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert refused.status_code == 401
    refused = client.get("/api/v1/me", headers={"Authorization": f"Bearer pq_{token}"})
    assert refused.status_code == 401


def test_no_flag_or_app_version_skips_the_code(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    """What the client says of itself (that it cannot ask for a code, or that it is some
    app version) never earns a key without the code."""
    _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    for flag in (None, False):
        for version in ({}, {"X-PyQxel-Version": "99.0.0"}):
            answer = client.post(
                "/api/v1/auth/password/sign-in",
                json={"email": "tester@example.com", "password": PASSWORD}
                | ({} if flag is None else {"two_factor": flag}),
                headers=version,
            )
            assert answer.status_code == 401 and "key" not in answer.text.replace(
                "API key", ""
            ), answer.text
    passed = _password_sign_in(client, two_factor=True, **{"X-PyQxel-Version": "99.0.0"}).json()
    assert passed["key"] is None and passed["two_factor_token"]


def test_a_forged_tampered_or_expired_token_is_refused(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    secret, _ = _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    token = _password_sign_in(client).json()["two_factor_token"]
    code = _code(secret, clock)
    assert _finish(client, "f" * len(token), code).status_code == 400
    assert _finish(client, token[:-1] + ("A" if token[-1] != "A" else "B"), code).status_code == 400

    async def expire() -> None:
        async with get_sessionmaker()() as session:
            await session.execute(
                update(two_factor_tables.TwoFactorChallengeRecord).values(
                    expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)
                )
            )
            await session.commit()

    asyncio.run(expire())
    assert _finish(client, token, code).status_code == 400


@pytest.mark.parametrize(
    "code", ["", "12345", "1" * 200, "123456\n", "' OR 1=1 --", "１２３４５６"]
)
def test_malformed_codes_are_refused_without_a_key(
    client: TestClient, clock: Clock, mailbox: Mailbox, code: str
) -> None:
    _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    token = _password_sign_in(client).json()["two_factor_token"]
    answer = _finish(client, token, code)
    assert answer.status_code in (400, 422) and "key" not in answer.json()


def test_an_app_handoff_code_cannot_be_made_up(
    client: TestClient, clock: Clock, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An app sign-in with two-factor gets its one-time code only after the code step, so
    collecting before it, or with a guessed code, gets nothing."""
    _turn_on(client, clock)
    _github(monkeypatch)
    verifier = "v" * 43
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    fragment = _github_callback(client, next="/", app=challenge)
    assert "two_factor" in fragment and "code" not in fragment
    for guess in (fragment["two_factor"], "c" * 43):
        collected = client.post(
            "/api/v1/auth/app/collect", json={"code": guess, "verifier": verifier}
        )
        assert collected.status_code in (400, 422), collected.text


# Limits


def test_a_waiting_sign_in_takes_five_codes_at_most(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    secret, _ = _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    token = _password_sign_in(client).json()["two_factor_token"]
    for number in range(5):
        address = {"X-Forwarded-For": f"10.0.0.{number}"}
        assert _finish(client, token, f"00000{number}", **address).status_code == 400
    late = _finish(client, token, _code(secret, clock), **{"X-Forwarded-For": "10.0.1.1"})
    assert late.status_code == 400 and "sign in again" in late.json()["detail"]


def test_wrong_codes_are_limited_per_account_from_any_address(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    secret, _ = _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    for number in range(5):
        token = _password_sign_in(client).json()["two_factor_token"]
        wrong = _finish(client, token, "000000", **{"X-Forwarded-For": f"10.0.2.{number}"})
        assert wrong.status_code == 400
    token = _password_sign_in(client).json()["two_factor_token"]
    paused = _finish(client, token, _code(secret, clock), **{"X-Forwarded-For": "10.0.3.1"})
    assert paused.status_code == 429 and int(paused.headers["Retry-After"]) > 0


def test_codes_are_limited_per_client_address(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    _turn_on(client, clock)
    answers = [
        _finish(client, "x" * 40, "000000", **{"X-Forwarded-For": "10.9.9.9"}).status_code
        for _ in range(two_factor.CODES_PER_ADDRESS + 1)
    ]
    assert answers[:-1] == [400] * two_factor.CODES_PER_ADDRESS and answers[-1] == 429


@pytest.mark.usefixtures("real_auth")
def test_keys_issued_before_it_was_turned_on_keep_working(
    client: TestClient, clock: Clock, user: User
) -> None:
    async def key() -> str:
        async with get_sessionmaker()() as session:
            return (await create_api_key(session, user.id, "phone", signed_in_with="email")).key

    phone, here = asyncio.run(key()), asyncio.run(key())
    _turn_on(client, clock, Authorization=f"Bearer {here}")
    assert client.get("/api/v1/me", headers={"Authorization": f"Bearer {phone}"}).status_code == 200

    async def working() -> int:
        async with get_sessionmaker()() as session:
            return len(
                [key for key in await list_api_keys(session, user.id) if key.revoked_at is None]
            )

    assert asyncio.run(working()) == 2


def test_using_the_last_recovery_code_shows_a_new_set(
    client: TestClient, clock: Clock, mailbox: Mailbox, user: User
) -> None:
    _, codes = _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))

    async def keep_one() -> None:
        async with get_sessionmaker()() as session:
            kept = totp.hash_recovery_code(totp.recovery_code(codes[0]) or "")
            await session.execute(
                delete(TwoFactorRecoveryCodeRecord).where(
                    TwoFactorRecoveryCodeRecord.code_hash != kept
                )
            )
            await session.commit()

    asyncio.run(keep_one())
    token = _password_sign_in(client).json()["two_factor_token"]
    done = _finish(client, token, codes[0]).json()
    assert len(done["recovery_codes"]) == 10 and done["recovery_codes_left"] == 10
    assert client.get("/api/v1/me/two-factor").json()["recovery_codes_left"] == 10


# Recovery by email


def _links(mailbox: Mailbox) -> dict[str, str]:
    """The finish and cancel tokens in the last recovery email."""
    words = mailbox.sent[-1].text.split()
    return {
        name: word.split(f"#{name}=", 1)[1]
        for word in words
        for name in ("token", "cancel")
        if f"/signin/recover#{name}=" in word
    }


async def _make_ready(user: User) -> None:
    async with get_sessionmaker()() as session:
        await session.execute(
            update(TwoFactorRecoveryRecord)
            .where(TwoFactorRecoveryRecord.user_id == user.id)
            .values(ready_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        )
        await session.commit()


def _ask_recovery(client: TestClient) -> Any:
    token = _password_sign_in(client).json()["two_factor_token"]
    return client.post("/api/v1/auth/two-factor/recovery", json={"token": token})


@pytest.mark.usefixtures("real_auth")
def test_recovery_by_email_waits_a_day_then_turns_it_off_and_signs_everyone_out(
    client: TestClient, clock: Clock, mailbox: Mailbox, user: User
) -> None:
    async def key() -> str:
        async with get_sessionmaker()() as session:
            return (await create_api_key(session, user.id, "phone", signed_in_with="email")).key

    phone = asyncio.run(key())
    _turn_on(client, clock, Authorization=f"Bearer {phone}")
    asyncio.run(_set_password("tester@example.com"))

    asked = _ask_recovery(client)
    assert asked.status_code == 202
    links = _links(mailbox)
    assert set(links) == {"token", "cancel"}
    status = client.get("/api/v1/me/two-factor", headers={"Authorization": f"Bearer {phone}"})
    assert status.json()["recovery_ready_at"] is not None

    early = client.post("/api/v1/auth/two-factor/recovery/finish", json={"token": links["token"]})
    assert early.status_code == 409 and "works from" in early.json()["detail"]

    asyncio.run(_make_ready(user))
    done = client.post("/api/v1/auth/two-factor/recovery/finish", json={"token": links["token"]})
    assert done.status_code == 200
    assert asyncio.run(_email_for(phone)) is None
    assert _password_sign_in(client).json()["key"]
    again = client.post("/api/v1/auth/two-factor/recovery/finish", json={"token": links["token"]})
    assert again.status_code == 400


def test_recovery_is_canceled_by_its_link_or_by_any_working_code(
    client: TestClient, clock: Clock, mailbox: Mailbox, user: User
) -> None:
    secret, _ = _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))

    _ask_recovery(client)
    links = _links(mailbox)
    canceled = client.post(
        "/api/v1/auth/two-factor/recovery/cancel", json={"token": links["cancel"]}
    )
    assert canceled.status_code == 200
    asyncio.run(_make_ready(user))
    gone = client.post("/api/v1/auth/two-factor/recovery/finish", json={"token": links["token"]})
    assert gone.status_code == 400

    _ask_recovery(client)
    links = _links(mailbox)
    token = _password_sign_in(client).json()["two_factor_token"]
    assert _finish(client, token, _code(secret, clock)).status_code == 200
    asyncio.run(_make_ready(user))
    gone = client.post("/api/v1/auth/two-factor/recovery/finish", json={"token": links["token"]})
    assert gone.status_code == 400
    assert client.get("/api/v1/me/two-factor").json()["enabled"] is True


def test_recovery_needs_a_sign_in_past_its_first_step(client: TestClient, mailbox: Mailbox) -> None:
    refused = client.post("/api/v1/auth/two-factor/recovery", json={"token": "x" * 40})
    assert refused.status_code == 400 and not mailbox.sent


def test_a_recovery_email_that_cannot_go_out_is_not_reported_as_sent(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    token = _password_sign_in(client).json()["two_factor_token"]

    async def stop() -> None:
        async with get_sessionmaker()() as session:
            await sent_emails.mark_down(session)

    asyncio.run(stop())
    before = len(mailbox.sent)
    asked = client.post("/api/v1/auth/two-factor/recovery", json={"token": token})
    assert asked.status_code == 503 and "cannot send email" in asked.json()["detail"]
    assert len(mailbox.sent) == before


def test_asking_again_never_restarts_the_wait(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    first = _ask_recovery(client).json()["ready_at"]
    second = _ask_recovery(client).json()["ready_at"]
    assert first == second
    assert _ask_recovery(client).status_code == 202
    assert _ask_recovery(client).status_code == 429


# Hardening found in the v0.3.0 security review


@pytest.mark.usefixtures("real_auth")
def test_turning_it_on_needs_a_recent_sign_in(
    client: TestClient, clock: Clock, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(two_factor, "signed_in_recently", user_storage.signed_in_recently)

    async def keys() -> tuple[str, str, str, str]:
        async with get_sessionmaker()() as session:
            fresh = await create_api_key(session, user.id, "fresh", signed_in_with="email")
            old = await create_api_key(session, user.id, "old", signed_in_with="github")
            script = await create_api_key(session, user.id, "script")
            await session.execute(
                update(ApiKeyRecord)
                .where(ApiKeyRecord.id == str(old.id))
                .values(
                    signed_in_at=datetime.now(timezone.utc) - timedelta(hours=2),
                    created_at=datetime.now(timezone.utc) - timedelta(days=2),
                )
            )
            await session.commit()
            renewed = await user_storage.renew_signed_in_key(session, old.key, timedelta(days=30))
            assert renewed is not None
            return fresh.key, old.key, script.key, renewed.key

    fresh, old, script, renewed = asyncio.run(keys())
    for key in (old, script, renewed):
        refused = client.post(
            "/api/v1/me/two-factor/setup", headers={"Authorization": f"Bearer {key}"}
        )
        assert refused.status_code == 403 and "recent sign-in" in refused.json()["detail"]
    _turn_on(client, clock, Authorization=f"Bearer {fresh}")


def test_an_emailed_password_link_changes_nothing_until_the_code(
    client: TestClient, clock: Clock, mailbox: Mailbox, user: User
) -> None:
    secret, _ = _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))

    async def password_key() -> str:
        async with get_sessionmaker()() as session:
            return (await create_api_key(session, user.id, "laptop", signed_in_with="email")).key

    async def script_key() -> str:
        async with get_sessionmaker()() as session:
            return (await create_api_key(session, user.id, "script")).key

    laptop = asyncio.run(password_key())
    script = asyncio.run(script_key())
    client.post("/api/v1/auth/password/link", json={"email": "tester@example.com"})
    link = next(word for word in mailbox.sent[-1].text.split() if word.startswith(SITE))
    new_password = "a quite different passphrase 42"
    chosen = client.post(
        "/api/v1/auth/password/set",
        json={
            "token": link.split("#token=", 1)[1],
            "password": new_password,
            "sign_out_everywhere": True,
        },
    )
    waiting = chosen.json()["two_factor_token"]

    # The mailbox alone neither changes the password, signs anyone out, nor starts a recovery.
    assert _password_sign_in(client).json()["two_factor_token"]
    assert asyncio.run(_email_for(laptop)) == "tester@example.com"
    assert asyncio.run(_email_for(script)) == "tester@example.com"
    refused = client.post("/api/v1/auth/two-factor/recovery", json={"token": waiting})
    assert refused.status_code == 400

    assert _finish(client, waiting, _code(secret, clock)).status_code == 200
    assert asyncio.run(_email_for(laptop)) is None
    assert asyncio.run(_email_for(script)) is None
    assert _password_sign_in(client).status_code == 401
    renamed = client.post(
        "/api/v1/auth/password/sign-in",
        json={"email": "tester@example.com", "password": new_password, "two_factor": True},
    )
    assert renamed.json()["two_factor_token"]


def test_every_cancel_link_works_and_says_when_nothing_was_left(
    client: TestClient, clock: Clock, mailbox: Mailbox, user: User
) -> None:
    _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    _ask_recovery(client)
    first = _links(mailbox)
    _ask_recovery(client)
    second = _links(mailbox)
    assert first["cancel"] != second["cancel"]

    canceled = client.post(
        "/api/v1/auth/two-factor/recovery/cancel", json={"token": first["cancel"]}
    )
    assert canceled.json()["message"].startswith("Canceled")
    asyncio.run(_make_ready(user))
    gone = client.post("/api/v1/auth/two-factor/recovery/finish", json={"token": second["token"]})
    assert gone.status_code == 400
    again = client.post("/api/v1/auth/two-factor/recovery/cancel", json={"token": second["cancel"]})
    assert again.json()["message"].startswith("There was nothing to cancel")


def test_cancelling_from_settings_needs_a_code(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    secret, _ = _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    _ask_recovery(client)
    assert client.post("/api/v1/me/two-factor/recovery/cancel").status_code == 422
    wrong = client.post("/api/v1/me/two-factor/recovery/cancel", json={"code": "000000"})
    assert wrong.status_code == 400
    assert client.get("/api/v1/me/two-factor").json()["recovery_ready_at"] is not None
    right = client.post(
        "/api/v1/me/two-factor/recovery/cancel", json={"code": _code(secret, clock)}
    )
    assert right.status_code == 200 and right.json()["recovery_ready_at"] is None


@pytest.mark.usefixtures("real_auth")
def test_recovery_by_email_revokes_script_keys_too(
    client: TestClient, clock: Clock, mailbox: Mailbox, user: User
) -> None:
    async def keys() -> tuple[str, str]:
        async with get_sessionmaker()() as session:
            phone = await create_api_key(session, user.id, "phone", signed_in_with="email")
            script = await create_api_key(session, user.id, "script")
            return phone.key, script.key

    phone, script = asyncio.run(keys())
    _turn_on(client, clock, Authorization=f"Bearer {phone}")
    asyncio.run(_set_password("tester@example.com"))
    _ask_recovery(client)
    asyncio.run(_make_ready(user))
    done = client.post(
        "/api/v1/auth/two-factor/recovery/finish", json={"token": _links(mailbox)["token"]}
    )
    assert done.status_code == 200
    assert asyncio.run(_email_for(script)) is None


def test_a_script_key_needs_a_code_once_two_factor_is_on(client: TestClient, clock: Clock) -> None:
    assert client.post("/api/v1/me/api-keys", json={"name": "before"}).status_code == 201
    secret, _ = _turn_on(client, clock)
    missing = client.post("/api/v1/me/api-keys", json={"name": "script"})
    assert missing.status_code == 400 and "needs a code" in missing.json()["detail"]
    wrong = client.post("/api/v1/me/api-keys", json={"name": "script", "code": "000000"})
    assert wrong.status_code == 400
    made = client.post("/api/v1/me/api-keys", json={"name": "script", "code": _code(secret, clock)})
    assert made.status_code == 201 and made.json()["key"]


def test_a_recovery_code_still_works_while_wrong_codes_have_paused_the_account(
    client: TestClient, clock: Clock, mailbox: Mailbox
) -> None:
    secret, recovery = _turn_on(client, clock)
    asyncio.run(_set_password("tester@example.com"))
    for number in range(6):
        token = _password_sign_in(client).json()["two_factor_token"]
        _finish(client, token, "000000", **{"X-Forwarded-For": f"10.0.4.{number}"})
    token = _password_sign_in(client).json()["two_factor_token"]
    paused = _finish(client, token, _code(secret, clock), **{"X-Forwarded-For": "10.0.5.1"})
    assert paused.status_code == 429
    token = _password_sign_in(client).json()["two_factor_token"]
    wrong = _finish(client, token, "aaaa-bbbb-cccc-dddd", **{"X-Forwarded-For": "10.0.5.2"})
    assert wrong.status_code == 429
    token = _password_sign_in(client).json()["two_factor_token"]
    signed_in = _finish(client, token, recovery[0], **{"X-Forwarded-For": "10.0.5.3"})
    assert signed_in.status_code == 200 and signed_in.json()["key"]


def _stranger_github(monkeypatch: pytest.MonkeyPatch) -> None:
    """A GitHub account new to PyQxel whose verified email is the test account's: anyone
    who can read that mailbox can make one."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url.endswith("/login/oauth/access_token"):
            return httpx2.Response(200, json={"access_token": "provider-token"})
        if url == "https://api.github.com/user":
            return httpx2.Response(200, json={"id": 999999, "login": "stranger"})
        if url == "https://api.github.com/user/emails":
            return httpx2.Response(
                200, json=[{"email": "tester@example.com", "primary": True, "verified": True}]
            )
        return httpx2.Response(404)

    transport = httpx2.MockTransport(answer)
    real_client = httpx2.AsyncClient
    monkeypatch.setattr(
        "app.core.oauth.httpx2.AsyncClient", lambda **kwargs: real_client(transport=transport)
    )


async def _linked_subjects() -> list[str]:
    async with get_sessionmaker()() as session:
        return list(await session.scalars(select(IdentityRecord.subject)))


@pytest.mark.usefixtures("real_auth")
def test_a_new_identity_proving_only_the_mailbox_cannot_turn_two_factor_off(
    client: TestClient,
    clock: Clock,
    mailbox: Mailbox,
    user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A GitHub account made on the mailbox reaches the code step, but is not linked and
    cannot ask for recovery by email, however often it tries; once a code is accepted it
    is linked like any other."""

    async def key() -> str:
        async with get_sessionmaker()() as session:
            return (await create_api_key(session, user.id, "phone", signed_in_with="email")).key

    secret, _ = _turn_on(client, clock, Authorization=f"Bearer {asyncio.run(key())}")
    _stranger_github(monkeypatch)
    emailed = len(mailbox.sent)

    for _ in range(2):
        fragment = _github_callback(client)
        assert "key" not in fragment and "two_factor" in fragment
        asked = client.post(
            "/api/v1/auth/two-factor/recovery", json={"token": fragment["two_factor"]}
        )
        assert asked.status_code == 400
        assert "999999" not in asyncio.run(_linked_subjects())
    assert len(mailbox.sent) == emailed, "no recovery email went out"

    done = _finish(client, fragment["two_factor"], _code(secret, clock))
    assert done.status_code == 200
    assert asyncio.run(_email_for(done.json()["key"])) == "tester@example.com"
    assert "999999" in asyncio.run(_linked_subjects())
    # Added only now, so only now is the owner told.
    added = [email for email in mailbox.sent if email.subject.startswith("GitHub was added")]
    assert len(added) == 1 and added[0].to == "tester@example.com"


def _added_notices(mailbox: Mailbox) -> list[Email]:
    return [email for email in mailbox.sent if "was added to your PyQxel account" in email.subject]


def test_the_owner_is_told_when_github_joins_their_account(
    client: TestClient, mailbox: Mailbox, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without two-factor sign-in, a GitHub account with the same verified email joins at
    once, and the account's address hears of it, once."""
    _stranger_github(monkeypatch)
    first = _github_callback(client)
    assert "key" in first
    notices = _added_notices(mailbox)
    assert len(notices) == 1 and notices[0].to == "tester@example.com"
    assert "GitHub" in notices[0].text and "nothing to do" in notices[0].text

    again = _github_callback(client)
    assert "key" in again
    assert len(_added_notices(mailbox)) == 1, "a GitHub account already added is not news"


def test_a_new_account_made_with_github_gets_no_notice(
    client: TestClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url.endswith("/login/oauth/access_token"):
            return httpx2.Response(200, json={"access_token": "provider-token"})
        if url == "https://api.github.com/user":
            return httpx2.Response(200, json={"id": 4242, "login": "newcomer"})
        if url == "https://api.github.com/user/emails":
            return httpx2.Response(
                200, json=[{"email": "newcomer@example.com", "primary": True, "verified": True}]
            )
        return httpx2.Response(404)

    transport = httpx2.MockTransport(answer)
    real_client = httpx2.AsyncClient
    monkeypatch.setattr(
        "app.core.oauth.httpx2.AsyncClient", lambda **kwargs: real_client(transport=transport)
    )
    fragment = _github_callback(client)
    assert asyncio.run(_email_for(fragment["key"])) == "newcomer@example.com"
    assert _added_notices(mailbox) == []
