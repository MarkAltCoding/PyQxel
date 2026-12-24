"""Sending the emails that sign people in: a link to choose a password, which also proves
the address is theirs.

Emails go through a mail server with STARTTLS on port 587, which Cloud Run can reach (it
blocks only port 25): in use, Gmail's, signed in to PyQxel's own Gmail account with an
app password, which is free and sends up to about 500 emails a day. In development,
emails go to the server's output instead. With neither set up, signing in with an email
and password is not offered.
"""

import asyncio
import logging
import re
import smtplib
import ssl
import sys
import unicodedata
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Protocol

from pydantic import SecretStr

from app.core.config import Settings

logger = logging.getLogger(__name__)

HTTP_TIMEOUT_SECONDS = 10.0
SEND_ATTEMPTS = 3
"""Tries at sending one email: the first, and two retries after a network error or a
temporary refusal. Other refusals are not retried."""
RETRY_WAIT_SECONDS = 2.0
"""Wait before the first retry, doubled for the next."""
DEVELOPMENT_URL = "http://localhost:5173"
"""Where emailed links point in development, without ``PUBLIC_URL``: the Vite server."""


class EmailError(Exception):
    """Raised when an email could not be sent.

    ``ours`` says whether the fault is on PyQxel's side (the mail server refused its
    sign-in or reached its daily limit, or could not be reached), which stops every email
    for a while, rather than with the one address (it does not exist)."""

    def __init__(self, message: str, *, ours: bool = True) -> None:
        super().__init__(message)
        self.ours = ours


_ADDRESS_FAULT = re.compile(r"\b5\.1\.\d+\b")
"""An SMTP enhanced status of class 5.1, a problem with the recipient's address (such as
5.1.1, no such user), as opposed to the sender's (5.4.5, its daily limit, or 5.7.x)."""


def _address_fault(text: str) -> bool:
    """Whether a mail server's refusal is about the recipient's address."""
    return _ADDRESS_FAULT.search(text) is not None


@dataclass(frozen=True)
class Email:
    """One message to one address, as plain text and as HTML."""

    to: str
    subject: str
    text: str
    html: str


class EmailSender(Protocol):
    """Something that delivers an :class:`Email`."""

    async def send(self, email: Email) -> None:
        """Deliver ``email``.

        Raises:
            EmailError: If it could not be sent.
        """
        ...


@dataclass(frozen=True)
class SmtpSender:
    """Sends through a mail server with STARTTLS, such as Gmail's with an app password.

    Network faults and temporary refusals (codes 4xx) are retried twice with growing
    waits; a refused sign-in or a permanent refusal (5xx) is not, since trying again
    would not change it.
    """

    host: str
    port: int
    username: str
    password: SecretStr
    sender: str

    async def send(self, email: Email) -> None:
        """Deliver ``email``; raise :class:`EmailError` if the server does not accept it."""
        message = _message(email, self.sender)
        wait = RETRY_WAIT_SECONDS
        for attempt in range(1, SEND_ATTEMPTS + 1):
            last = attempt == SEND_ATTEMPTS
            try:
                await asyncio.to_thread(self._deliver, message)
                return
            except smtplib.SMTPAuthenticationError as exc:
                raise EmailError(
                    f"{self.host} refused PyQxel's sign-in ({exc.smtp_code}): check "
                    "SMTP_USERNAME and SMTP_PASSWORD (for Gmail, an app password)."
                ) from exc
            except smtplib.SMTPRecipientsRefused as exc:
                said = " ".join(str(reply) for reply in exc.recipients.values())
                raise EmailError(
                    f"{self.host} refused the recipient: {said}", ours=not _address_fault(said)
                ) from exc
            except smtplib.SMTPResponseException as exc:
                if not 400 <= exc.smtp_code < 500 or last:
                    said = (
                        exc.smtp_error.decode("utf-8", "replace")
                        if isinstance(exc.smtp_error, bytes)
                        else str(exc.smtp_error)
                    )
                    raise EmailError(
                        f"{self.host} refused the email ({exc.smtp_code}).",
                        ours=not _address_fault(said),
                    ) from exc
            except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, OSError) as exc:
                if last:
                    raise EmailError(f"{self.host} could not be reached: {exc}") from exc
            except smtplib.SMTPException as exc:
                raise EmailError(f"{self.host} refused the email: {exc}") from exc
            await asyncio.sleep(wait)
            wait *= 2

    def _deliver(self, message: EmailMessage) -> None:
        """Connect, switch to TLS (checking the server's certificate), sign in, and send."""
        with smtplib.SMTP(self.host, self.port, timeout=HTTP_TIMEOUT_SECONDS) as server:
            server.starttls(context=ssl.create_default_context())
            server.login(self.username, self.password.get_secret_value())
            server.send_message(message)


ADDRESS_PATTERN: re.Pattern[str] = re.compile(
    r"(?!.*=\?)[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+", re.UNICODE
)
"""An address made only of the characters one needs without quoting, with a dot in its
domain, and no encoded word (``=?``)."""


def is_one_address(address: str) -> bool:
    """Whether ``address`` is written so that an email to it goes there and nowhere else.
    Whether it receives mail is proven by the link sent to it, not by its form.

    A ``To`` header can hold several addresses, names, comments, quotes, and encoded words,
    so text such as ``1,someone@example.com`` or ``"someone@example.com"`` looks like an
    address of its own but reaches someone else's inbox, past the limit on what one inbox is
    sent. Only plain addresses are taken, and none with a look-alike letter that mail
    servers read as a plain one, such as a full-width "e"."""
    return (
        ADDRESS_PATTERN.fullmatch(address) is not None
        and unicodedata.normalize("NFKC", address) == address
    )


def _message(email: Email, sender: str) -> EmailMessage:
    """``email`` as a message with plain text and HTML versions of the same content."""
    message = EmailMessage()
    message["From"] = sender
    message["To"] = email.to
    message["Subject"] = email.subject
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain="pyqxel")
    message.set_content(email.text)
    message.add_alternative(email.html, subtype="html")
    return message


@dataclass(frozen=True)
class ConsoleSender:
    """Writes each email to the server's error output instead of sending it; for
    development only.

    It writes there rather than to the log, whose redaction would hide the link's token,
    since the point is to follow the link.
    """

    async def send(self, email: Email) -> None:
        """Write ``email`` out, link and all."""
        print(f"Email to {email.to}: {email.subject}\n{email.text}", file=sys.stderr, flush=True)


def email_sender(settings: Settings) -> EmailSender | None:
    """How this server sends sign-in emails, or ``None`` when it cannot."""
    if settings.email_to_console:
        return ConsoleSender()
    if (
        settings.smtp_host
        and settings.smtp_username
        and settings.smtp_password
        and settings.email_from
        and settings.public_url
    ):
        return SmtpSender(
            settings.smtp_host,
            settings.smtp_port,
            settings.smtp_username,
            settings.smtp_password,
            settings.email_from,
        )
    return None


def site_url(settings: Settings) -> str | None:
    """The website's address emailed links point to, without a trailing slash, or
    ``None`` when no email can be sent."""
    if settings.public_url:
        return settings.public_url.rstrip("/")
    return DEVELOPMENT_URL if settings.email_to_console else None
