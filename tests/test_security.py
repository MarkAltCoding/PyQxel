"""Protections against spoofed addresses, look-alike emails, open redirects, unbounded
memory, a changed docs page, and missing security headers."""

import asyncio
import inspect
import re
import time
from pathlib import Path
from typing import Any

import pytest
from fakeredis import FakeAsyncRedis
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select
from starlette.requests import Request
from starlette.websockets import WebSocketDisconnect

from app.api import docs
from app.api.v1.endpoints import password_signin, signin
from app.api.v1.endpoints import two_factor as two_factor_route
from app.api.v1.endpoints.signin import _destination
from app.core import rate_limit
from app.core.cache import configure_cache, sends_password_in_the_clear
from app.core.identity import client_address, normalize_email
from app.db.session import get_sessionmaker
from app.db.passwords import new_email_link
from app.db.tables import Base
from app.db.users import create_api_key, create_user, user_for_identity
from app.main import app


def _request(headers: list[tuple[bytes, bytes]], client: str = "10.0.0.1") -> Request:
    return Request(
        {"type": "http", "headers": headers, "client": (client, 1234), "method": "GET", "path": "/"}
    )


def test_the_client_address_is_the_one_cloud_run_appended() -> None:
    spoofed = _request([(b"x-forwarded-for", b"1.2.3.4, 5.6.7.8, 203.0.113.9")])
    assert client_address(spoofed) == "203.0.113.9"
    assert client_address(_request([])) == "10.0.0.1"


def test_moving_within_one_ipv6_network_does_not_get_a_fresh_limit() -> None:
    """One home or server is given a whole /64 of IPv6 addresses, so they count as one."""

    def counted_as(address: str) -> str:
        return client_address(_request([(b"x-forwarded-for", address.encode())]))

    assert counted_as("2001:db8:1:2::1") == counted_as("2001:db8:1:2:ffff:1:2:3")
    assert counted_as("2001:db8:1:2::1") != counted_as("2001:db8:1:3::1")
    assert counted_as("::ffff:203.0.113.9") == counted_as("203.0.113.9") == "203.0.113.9"


def test_a_spoofed_forwarded_header_does_not_get_a_fresh_sign_in_limit() -> None:
    rate_limit.clear_local_counts()

    async def attempts() -> int:
        made = 0
        for n in range(signin.SIGN_INS_PER_ADDRESS + 5):
            spoofed = _request([(b"x-forwarded-for", f"198.51.100.{n}, 203.0.113.9".encode())])
            try:
                await signin._throttle(spoofed)
            except rate_limit.RateLimitExceeded:
                break
            made += 1
        return made

    assert asyncio.run(attempts()) == signin.SIGN_INS_PER_ADDRESS
    rate_limit.clear_local_counts()


def test_emails_are_lowered_except_letters_that_become_ascii() -> None:
    assert normalize_email("  Someone@Example.COM ") == "someone@example.com"
    assert normalize_email("ÄBC@example.com") == "äbc@example.com"
    kelvin = "marK@example.com"
    assert normalize_email(kelvin) != "mark@example.com"


def test_a_look_alike_address_does_not_join_another_account() -> None:
    async def scenario() -> tuple[str, str]:
        async with get_sessionmaker()() as session:
            owner = await create_user(session, "mark@example.com")
            other = await user_for_identity(session, "github", "999", "MARK@example.com")
            return owner.id, other.id

    owner, other = asyncio.run(scenario())
    assert owner != other


def test_sign_in_destinations_stay_on_this_site() -> None:
    assert _destination("/stocks/AAPL?x=1#ai-report") == "/stocks/AAPL?x=1#ai-report"
    for outside in (
        "//evil.example",
        "/\\evil.example",
        "/\t/evil.example",
        "/\n/evil",
        "https://x",
    ):
        assert _destination(outside) == "/"


def test_rate_limit_counts_of_ended_windows_are_dropped() -> None:
    rate_limit.clear_local_counts()

    async def count(name: str, now: float) -> None:
        await rate_limit.check_rate_limit(name, 100, now=now)

    async def scenario() -> None:
        for n in range(500):
            await count(f"sign-in:198.51.100.{n}", 1_000_000.0)
        await count("someone-else", 1_000_000.0 + 3 * rate_limit.WINDOW_SECONDS)

    asyncio.run(scenario())
    assert len(rate_limit._local) == 1
    rate_limit.clear_local_counts()


def test_responses_carry_security_headers() -> None:
    response = TestClient(app, base_url="https://testserver").get("/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "max-age" in response.headers["strict-transport-security"]
    assert "camera=()" in response.headers["permissions-policy"]
    plain = TestClient(app).get("/health")
    assert "strict-transport-security" not in plain.headers


def test_answers_given_before_the_app_carry_them_too() -> None:
    """A request too large, one from an app too old, and a browser's preflight are answered
    by middleware, without reaching a route."""
    client = TestClient(app)
    origin = {"Origin": "tauri://localhost", "Access-Control-Request-Method": "GET"}
    answers = {
        413: client.post("/api/v1/auth/password/link", content=b"x" * (5 * 1024 * 1024)),
        426: client.get("/api/v1/me", headers={"X-PyQxel-Version": "0.0.1"}),
        200: client.options("/api/v1/me", headers=origin),
    }
    for status, answer in answers.items():
        assert answer.status_code == status
        assert answer.headers["x-content-type-options"] == "nosniff", status


def test_no_cache_keeps_an_api_answer() -> None:
    assert TestClient(app).get("/api/v1/me").headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("url", "clear"),
    [
        ("redis://default:secret@eu1.upstash.io:6379", True),
        ("redis://:secret@8.8.8.8:6379", True),
        ("rediss://default:secret@eu1.upstash.io:6379", False),
        ("redis://redis:6379/0", False),
        ("redis://localhost:6379/0", False),
        ("redis://10.0.0.5:6379", False),
    ],
)
def test_a_redis_password_sent_unencrypted_is_noticed(url: str, clear: bool) -> None:
    assert sends_password_in_the_clear(url) is clear


def test_the_docs_page_pins_swagger_and_checks_its_files() -> None:
    client = TestClient(app)
    page = client.get("/docs")
    assert page.status_code == 200
    assert docs.SWAGGER_JS_INTEGRITY in page.text and docs.SWAGGER_CSS_INTEGRITY in page.text
    assert f"swagger-ui-dist@{docs.SWAGGER_VERSION}/" in page.text
    assert "<script>" not in page.text  # no inline script: it starts from /docs/start.js
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert client.get("/docs/start.js").headers["content-type"].startswith("text/javascript")
    assert client.get("/redoc").status_code == 404


class _BrokenRedis(FakeAsyncRedis):
    """A Redis client whose server stops answering."""

    def pipeline(self, *args: Any, **kwargs: Any) -> Any:
        raise RedisConnectionError("Connection refused")


def test_guessing_limits_count_across_every_instance_through_redis() -> None:
    """A shared limit counts in Redis, so a second instance, with nothing counted in its
    own memory, still refuses the try past the limit."""
    configure_cache(FakeAsyncRedis())
    rate_limit.clear_local_counts()
    # The start of the current minute: Redis drops a count once its window has ended.
    now = time.time() // rate_limit.WINDOW_SECONDS * rate_limit.WINDOW_SECONDS

    async def tries() -> None:
        for _ in range(3):
            await rate_limit.check_rate_limit("password:1.2.3.4", 3, now=now, shared=True)
        # Another instance: its memory is empty, but Redis holds the count.
        rate_limit.clear_local_counts()
        with pytest.raises(rate_limit.RateLimitExceeded):
            await rate_limit.check_rate_limit("password:1.2.3.4", 3, now=now, shared=True)
        # The next window starts afresh.
        await rate_limit.check_rate_limit(
            "password:1.2.3.4", 3, now=now + rate_limit.WINDOW_SECONDS, shared=True
        )

    try:
        asyncio.run(tries())
        assert rate_limit._local == {}, "a shared limit kept nothing in memory"
    finally:
        configure_cache(None)
        rate_limit.clear_local_counts()


def test_guessing_limits_still_hold_while_redis_is_down() -> None:
    configure_cache(_BrokenRedis())
    rate_limit.clear_local_counts()

    async def tries() -> None:
        for _ in range(2):
            await rate_limit.check_rate_limit("two-factor:1.2.3.4", 2, now=5.0, shared=True)
        with pytest.raises(rate_limit.RateLimitExceeded):
            await rate_limit.check_rate_limit("two-factor:1.2.3.4", 2, now=5.0, shared=True)

    try:
        asyncio.run(tries())
    finally:
        configure_cache(None)
        rate_limit.clear_local_counts()


def test_every_guessing_limit_is_shared_and_no_one_address_fills_the_server_caps() -> None:
    """Each sign-in, password, code, and recovery limit counts across instances, and the
    whole server's caps sit far above what one address may send."""
    for module in (signin, password_signin, two_factor_route):
        source = inspect.getsource(module)
        calls = source.count("await check_rate_limit(")
        assert calls > 0 and source.count("shared=True") >= calls, module.__name__
    assert signin.SIGN_INS_PER_SERVER >= 100 * signin.SIGN_INS_PER_ADDRESS
    assert password_signin.ATTEMPTS_PER_SERVER >= 20 * password_signin.ATTEMPTS_PER_ADDRESS


SERVER_DECIDES: re.Pattern[str] = re.compile(
    r"(^|_)(user_?id|owner|admin|credit|balance|billed|micros|licensed|role)(_|$)"
    r"|stripe|customer|subscription|revoked|signed_in|expires|password_hash|key_hash"
)
"""Names of what only the server may decide: whose a row is, what an account may do, what
it has paid or owes, and how long a key lasts."""

REQUEST_FIELDS_THAT_ARE_FINE: set[tuple[str, str]] = {
    ("AssistantTurn", "role"),  # Who spoke in a chat with the coding assistant.
}

SECRET_NAMES: re.Pattern[str] = re.compile(
    r"hash|encrypt|cipher|secret|password|totp|credential|user_?id|stripe|customer"
    r"|payment_(method|intent)|(^|_)(key|token|email)$"
)
"""Names of what an answer should not hold: a secret, its hash or encrypted form, a
provider's key, or anything that names another account."""

ANSWERS_THAT_MAY: set[tuple[str, str]] = {
    # The PyQxel key a person just made or signed in for, shown to them this once.
    ("NewApiKey", "key"),
    ("AppSignInKey", "key"),
    ("PasswordSignedIn", "key"),
    ("RenewedKey", "key"),
    ("TwoFactorSignedIn", "key"),
    # The next step of a sign-in under way, and the secret an authenticator app is given.
    ("PasswordSignedIn", "two_factor_token"),
    ("TwoFactorSetup", "secret"),
    # The person's own address: signed in, or holding the link sent to it.
    ("Account", "email"),
    ("LinkAddress", "email"),
    ("PasswordSignedIn", "email"),
    ("TwoFactorSignedIn", "email"),
    # The address of the person's own GitHub or Google account.
    ("LinkedAccount", "email"),
    # Whether the server offers signing in with a password, a yes or no.
    ("LinkedAccounts", "password_offered"),
    # What a check on a pick is known by, not a secret.
    ("CheckFlag", "key"),
}


def _schema_names(part: object) -> set[str]:
    """The names of the schemas ``part`` of the API's schema refers to directly."""
    if isinstance(part, dict):
        here = {str(part["$ref"]).rsplit("/", 1)[-1]} if "$ref" in part else set()
        return here.union(*(_schema_names(value) for value in part.values()))
    if isinstance(part, list):
        return set().union(*(_schema_names(value) for value in part))
    return set()


def _fields(side: str) -> set[tuple[str, str]]:
    """Every (schema, field) the API takes (``requestBody``) or answers with
    (``responses``), those inside other schemas included."""
    spec = app.openapi()
    schemas: dict[str, Any] = spec["components"]["schemas"]
    found: set[str] = set()
    waiting = {
        name
        for operations in spec["paths"].values()
        for operation in operations.values()
        for name in _schema_names(operation.get(side, {}))
    }
    while waiting:
        found |= waiting
        waiting = set().union(*(_schema_names(schemas[name]) for name in waiting)) - found
    return {(name, field) for name in found for field in schemas[name].get("properties", {})}


def test_no_request_can_set_what_the_server_decides() -> None:
    """A field added to a request later cannot quietly let someone set their own credit, act
    on another account, or make a key that never expires."""
    settable = {field for field in _fields("requestBody") if SERVER_DECIDES.search(field[1])}
    assert settable - REQUEST_FIELDS_THAT_ARE_FINE == set()


def test_no_answer_holds_a_secret_or_names_another_account() -> None:
    """Every field of every answer is checked by name, so one added later that would send a
    hash, an encrypted value, or a provider's key has to be allowed here, with its reason."""
    revealing = {field for field in _fields("responses") if SECRET_NAMES.search(field[1])}
    assert revealing - ANSWERS_THAT_MAY == set()
    assert ANSWERS_THAT_MAY - revealing == set(), "an exception no longer needed"


PUBLIC_OPERATIONS: set[tuple[str, str]] = {
    ("get", "/health"),
    ("get", "/health/ready"),
    ("get", "/api/v1/auth/providers"),
    ("get", "/api/v1/auth/password"),
    ("post", "/api/v1/auth/password/link"),
    ("post", "/api/v1/auth/password/check"),
    ("post", "/api/v1/auth/password/set"),
    ("post", "/api/v1/auth/password/sign-in"),
    ("post", "/api/v1/auth/two-factor"),
    ("post", "/api/v1/auth/two-factor/recovery"),
    ("post", "/api/v1/auth/two-factor/recovery/finish"),
    ("post", "/api/v1/auth/two-factor/recovery/cancel"),
    ("post", "/api/v1/auth/app/collect"),
    ("post", "/api/v1/auth/signout"),
}
"""The only operations in the API's schema that answer without a PyQxel key: health
checks and the steps of signing in, which come before there is a key."""


@pytest.mark.usefixtures("real_auth")
def test_every_other_api_operation_refuses_a_request_without_a_key() -> None:
    """A route added later is covered at once: unless it is listed above, a request with
    no key gets 401 before the route runs."""
    client = TestClient(app)
    paths = app.openapi()["paths"]
    seen: set[tuple[str, str]] = set()
    for path, operations in paths.items():
        url = re.sub(r"\{\w+\}", "00000000-0000-4000-8000-000000000000", path)
        for method in operations:
            seen.add((method, path))
            if (method, path) in PUBLIC_OPERATIONS:
                continue
            if path.endswith("/quotes"):
                continue  # The quote stream is a WebSocket, refused at the handshake below.
            response = client.request(method.upper(), url, json={})
            assert response.status_code == 401, f"{method.upper()} {path}: {response.status_code}"
    assert PUBLIC_OPERATIONS <= seen, "a public operation listed here no longer exists"
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/v1/quotes"):
            pass


def test_attempts_are_limited_by_client_address_alone() -> None:
    """Only ``client_address`` reads the connection's own address: uvicorn's is the first
    ``X-Forwarded-For`` entry, which the client writes."""
    app_dir = Path(__file__).resolve().parent.parent / "app"
    readers = [
        str(path.relative_to(app_dir))
        for path in app_dir.rglob("*.py")
        if "client.host" in path.read_text()
    ]
    assert readers == ["core/identity.py"]


def test_the_web_app_never_inserts_raw_html() -> None:
    """Reports, news, and pasted answers are text from outside: React escapes them, and
    nothing in the app (its tests aside) writes markup from a string, which would let a
    script in."""
    web = Path(__file__).resolve().parent.parent / "web" / "src"
    writers = [
        str(path.relative_to(web))
        for path in [*web.rglob("*.ts"), *web.rglob("*.tsx")]
        if ".test." not in path.name
        if re.search(
            r"dangerouslySetInnerHTML|\.innerHTML\s*=|\.outerHTML\s*=|insertAdjacentHTML",
            path.read_text(),
        )
    ]
    assert writers == []


def test_keys_and_emailed_link_codes_are_stored_only_as_hashes() -> None:
    """Nothing in the database could be used as a PyQxel key or an emailed link: a copy of
    it would sign no one in."""

    async def issue() -> tuple[str, str, list[str]]:
        async with get_sessionmaker()() as session:
            owner = await create_user(session, "hashes@example.com")
            key = (await create_api_key(session, owner.id, "laptop")).key
            link = (await new_email_link(session, "hashes@example.com")).token
            stored: list[str] = []
            for table in Base.metadata.sorted_tables:
                for row in await session.execute(select(table)):
                    stored += [str(value) for value in row]
            return key, link, stored

    key, link, stored = asyncio.run(issue())
    assert key.startswith("pq_") and len(link) >= 32
    assert not any(key in value or link in value for value in stored)
