"""Sending PyQxel's emails within its mail provider's limits, and saying so when it cannot.

Every route that emails goes through :func:`deliver`: it refuses at once while email is
marked down or the day's count is reached, counts the email, sends it, and marks email
down when the mail server refuses PyQxel itself. Routes that someone waits on send before
answering, so they never say an email is on its way when it is not; notices that follow
an action go out after the answer, with :func:`deliver_later`.
"""

import html
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import BackgroundTasks
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.email import Email, EmailError, EmailSender, email_sender
from app.db import sent_emails
from app.db.session import get_sessionmaker

logger = logging.getLogger(__name__)

CANNOT_SEND: str = "PyQxel cannot send email right now. Please try again in an hour."
SENT_ENOUGH: str = "PyQxel has sent as many emails as it can for today. Please try again tomorrow."
NOT_DELIVERED: str = (
    "The email could not be delivered to that address. Please check it and try again."
)


@dataclass
class MailUnavailableError(Exception):
    """Raised when an email was not sent; ``detail`` says why, for the person waiting."""

    detail: str
    retry_after: int | None = None


def _seconds_until(moment: datetime) -> int:
    return max(1, math.ceil((moment - datetime.now(timezone.utc)).total_seconds()))


async def deliver(
    session: AsyncSession, sender: EmailSender, email: Email, kind: str, *, asked: bool = True
) -> None:
    """Send ``email``, of ``kind``, counting it against the day's limit (the lower one
    for ``asked``, an email someone asked for).

    Raises:
        MailUnavailableError: When email is marked down, the day's limit is reached, or
            the email could not be sent.
        SQLAlchemyError: When the count cannot be read or written.
    """
    until = await sent_emails.down_until(session)
    if until is not None:
        raise MailUnavailableError(CANNOT_SEND, _seconds_until(until))
    limit = sent_emails.ASKED_PER_DAY if asked else sent_emails.ALL_PER_DAY
    if not await sent_emails.reserve(session, kind, limit):
        logger.error("No %s email was sent: the day's %d emails are reached.", kind, limit)
        raise MailUnavailableError(SENT_ENOUGH, 3600)
    try:
        await sender.send(email)
    except EmailError as exc:
        if not exc.ours:
            logger.warning("A %s email was not delivered: %s", kind, exc)
            raise MailUnavailableError(NOT_DELIVERED) from exc
        until = await sent_emails.mark_down(session)
        logger.error("Email is stopped for an hour after a %s email failed: %s", kind, exc)
        raise MailUnavailableError(CANNOT_SEND, _seconds_until(until)) from exc


async def deliver_later(sender: EmailSender, email: Email, kind: str) -> None:
    """Send a notice after the answer has gone, as :func:`deliver` does, with a session of
    its own; a notice that cannot be sent is logged."""
    try:
        async with get_sessionmaker()() as session:
            await deliver(session, sender, email, kind, asked=False)
    except MailUnavailableError as exc:
        logger.warning("A %s notice was not sent: %s", kind, exc.detail)
    except SQLAlchemyError as exc:
        logger.error("A %s notice was not sent: the database is unavailable: %s", kind, exc)


def security_notice(to: str, subject: str, lead: str) -> Email:
    """A short security notice to the account's address."""
    ignore = (
        "If that was you, there is nothing to do. If it was not, sign in to PyQxel, choose "
        "a new password if you have one, and in Settings revoke the devices you do not "
        "recognize."
    )
    return Email(
        to=to,
        subject=subject,
        text=f"{lead}\n\n{ignore}\n\nPyQxel",
        html=f"<p>{html.escape(lead)}</p><p>{html.escape(ignore)}</p><p>PyQxel</p>",
    )


def notify(tasks: BackgroundTasks, to: str, subject: str, lead: str, kind: str) -> None:
    """Email a security notice after the answer goes, when this server can send email."""
    sender = email_sender(get_settings())
    if sender is not None:
        tasks.add_task(deliver_later, sender, security_notice(to, subject, lead), kind)


def notify_sign_in_added(tasks: BackgroundTasks, to: str, provider_label: str) -> None:
    """Tell the account a GitHub or Google account was added as a way to sign in, so
    someone who did not add it can act."""
    notify(
        tasks,
        to,
        f"{provider_label} was added to your PyQxel account",
        f"A {provider_label} account can now sign in to your PyQxel account: it was used "
        "to sign in for the first time.",
        "sign_in_notice",
    )
