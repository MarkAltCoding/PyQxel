"""Tests for sending email within the mail provider's limits (``app.api.mail``): emails
someone waits on are sent before the answer, a failure on PyQxel's side stops email for
an hour on every instance, the day's count is shared and stores no address, and a
refused address is told apart from a refused sender."""

import asyncio
import smtplib
from collections.abc import Iterator

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import inspect, select

from app.api import mail
from app.api.v1.endpoints import password_signin
from app.core import email as email_module
from app.core.config import Settings
from app.core.email import Email, EmailError, ResendSender, SmtpSender
from app.db import sent_emails
from app.db.session import get_sessionmaker
from app.db.tables import SentEmailRecord
from app.main import app

SITE = "https://pyqxel.example"
LINK = "/api/v1/auth/password/link"


class Outbox:
    """Keeps what would have been emailed, or fails with ``error``."""

    def __init__(self) -> None:
        self.sent: list[Email] = []
        self.error: EmailError | None = None

    async def send(self, email: Email) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append(email)


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> Iterator[Outbox]:
    box = Outbox()
    settings = Settings(
        public_url=SITE,
        resend_api_key=SecretStr("re_test"),
        email_from="PyQxel <a@b.example>",
        github_client_id="gh",
        github_client_secret=SecretStr("gh-secret"),
    )
    monkeypatch.setattr(password_signin, "get_settings", lambda: settings)
    monkeypatch.setattr(password_signin, "email_sender", lambda settings: box)
    yield box


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _ask(client: TestClient, address: str, number: int = 1) -> httpx2.Response:
    return client.post(
        LINK, json={"email": address}, headers={"X-Forwarded-For": f"10.1.0.{number}"}
    )


async def _rows() -> list[SentEmailRecord]:
    async with get_sessionmaker()() as session:
        return list(await session.scalars(select(SentEmailRecord)))


def test_a_link_is_sent_before_the_answer_and_counted_without_its_address(
    client: TestClient, outbox: Outbox
) -> None:
    assert _ask(client, "someone@example.com").status_code == 202
    assert [email.to for email in outbox.sent] == ["someone@example.com"]
    rows = asyncio.run(_rows())
    assert [row.kind for row in rows] == ["password_link"]
    columns = {column.key for column in inspect(SentEmailRecord).columns}
    assert columns == {"id", "sent_at", "kind"}, "no address is kept"


def test_a_failure_on_pyqxels_side_is_said_and_stops_email_for_an_hour(
    client: TestClient, outbox: Outbox
) -> None:
    outbox.error = EmailError("smtp.gmail.com refused the email (550).")
    failed = _ask(client, "someone@example.com")
    assert failed.status_code == 503
    detail = failed.json()["detail"]
    assert "cannot send email right now" in detail and "GitHub" in detail
    assert 3000 < int(failed.headers["Retry-After"]) <= 3600

    # Every later email is refused at once, without trying the mail server again.
    outbox.error = None
    again = _ask(client, "other@example.com", 2)
    assert again.status_code == 503 and outbox.sent == []


def test_a_refused_address_does_not_stop_email(client: TestClient, outbox: Outbox) -> None:
    outbox.error = EmailError("No such user (5.1.1).", ours=False)
    failed = _ask(client, "nobody@example.com")
    assert failed.status_code == 503 and "could not be delivered" in failed.json()["detail"]
    outbox.error = None
    assert _ask(client, "someone@example.com", 2).status_code == 202


def test_the_days_count_leaves_room_for_security_notices(
    client: TestClient, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sent_emails, "ASKED_PER_DAY", 2)
    monkeypatch.setattr(sent_emails, "ALL_PER_DAY", 3)
    assert _ask(client, "a@example.com", 1).status_code == 202
    assert _ask(client, "b@example.com", 2).status_code == 202
    full = _ask(client, "c@example.com", 3)
    assert full.status_code == 503 and "as many emails" in full.json()["detail"]

    notice = Email(to="a@example.com", subject="Notice", text="t", html="h")
    asyncio.run(mail.deliver_later(outbox, notice, "two_factor_notice"))
    asyncio.run(mail.deliver_later(outbox, notice, "two_factor_notice"))
    assert [email.subject for email in outbox.sent].count("Notice") == 1
    assert len(asyncio.run(_rows())) == 3


def test_a_notice_is_skipped_while_email_is_stopped(outbox: Outbox) -> None:
    async def stop() -> None:
        async with get_sessionmaker()() as session:
            await sent_emails.mark_down(session)

    asyncio.run(stop())
    notice = Email(to="a@example.com", subject="Notice", text="t", html="h")
    asyncio.run(mail.deliver_later(outbox, notice, "two_factor_notice"))
    assert outbox.sent == []


# Telling PyQxel's faults from the address's


class FakeServer:
    """An SMTP server that refuses with ``error``."""

    error: Exception

    def __init__(self, host: str, port: int, timeout: float) -> None:
        pass

    def __enter__(self) -> "FakeServer":
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def starttls(self, context: object) -> None:
        pass

    def login(self, user: str, password: str) -> None:
        pass

    def send_message(self, message: object) -> None:
        raise FakeServer.error


def _gmail_refusal(monkeypatch: pytest.MonkeyPatch, error: Exception) -> EmailError:
    FakeServer.error = error
    monkeypatch.setattr(smtplib, "SMTP", FakeServer)
    monkeypatch.setattr(email_module, "RETRY_WAIT_SECONDS", 0.0)
    sender = SmtpSender("smtp.gmail.com", 587, "a@b.example", SecretStr("p"), "a@b.example")
    with pytest.raises(EmailError) as refused:
        asyncio.run(sender.send(Email(to="x@example.com", subject="s", text="t", html="h")))
    return refused.value


def test_gmail_refusals_say_whose_fault_they_are(monkeypatch: pytest.MonkeyPatch) -> None:
    limit = smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded.")
    assert _gmail_refusal(monkeypatch, limit).ours
    signed = smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
    assert _gmail_refusal(monkeypatch, signed).ours
    no_user = smtplib.SMTPRecipientsRefused({"x@example.com": (550, b"5.1.1 No such user")})
    assert not _gmail_refusal(monkeypatch, no_user).ours
    bad_address = smtplib.SMTPDataError(553, b"5.1.3 Invalid address")
    assert not _gmail_refusal(monkeypatch, bad_address).ours


@pytest.mark.parametrize(("status", "ours"), [(422, False), (403, True), (401, True)])
def test_resend_refusals_say_whose_fault_they_are(
    monkeypatch: pytest.MonkeyPatch, status: int, ours: bool
) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"message": "no"})

    real = httpx2.AsyncClient
    monkeypatch.setattr(
        httpx2,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx2.MockTransport(reply), **kwargs),
    )
    sender = ResendSender(SecretStr("re_x"), "a@b.example")
    with pytest.raises(EmailError) as refused:
        asyncio.run(sender.send(Email(to="x@example.com", subject="s", text="t", html="h")))
    assert refused.value.ours is ours
