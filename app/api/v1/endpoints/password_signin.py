"""Signing in with an email address and a password, on the website and in the native app.

Making an account and forgetting a password are the same thing here: the person asks
for a link at their address, and chooses a password on the page it opens. Nothing is
attached to an address before its link is used, so an account, or a password on an
existing account, is only ever made by someone who reads that address's email. The
answer to asking is the same whether or not the address has an account, and so is the
refusal of a wrong password, so neither tells anyone which addresses have accounts.

The native app signs in here directly, with no browser: these routes answer the app's
origin like any other. Only choosing a password happens on the website, where the
emailed link opens.

An account with two-factor sign-in gets a token in place of a key once its password is
right, which ``/auth/two-factor`` trades with a code for the key (see
:mod:`app.api.v1.endpoints.two_factor`). Apps released before two-factor sign-in cannot
ask for a code, so they say so with ``two_factor`` left out, and are told how to finish.

Attempts are limited per client address, per email address, and for the whole server,
so guessing one account's password from many addresses is as slow as from one.
"""

import html
import logging
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.oauth import configured_providers
from app.core.text import listed
from app.db import two_factor
from app.core.devices import device_label
from app.core.identity import client_address, mailbox
from app.api.mail import MailUnavailableError, deliver
from app.core.email import Email, EmailSender, email_sender, is_one_address, site_url
from app.core.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, password_problem
from app.core.rate_limit import RateLimitExceeded, check_rate_limit
from app.core.identity import normalize_email
from app.db.passwords import (
    EMAIL_LINK_MINUTES,
    PASSWORD_SIGN_IN,
    EmailLink,
    email_for_link,
    new_email_link,
    use_email_link,
    user_for_password,
)
from app.db.session import get_session
from app.db.users import create_api_key, find_user_by_email

logger = logging.getLogger(__name__)

router = APIRouter()
"""Routes under ``/auth/password``."""

Session = Annotated[AsyncSession, Depends(get_session)]

HOUR = 60 * 60.0
DAY = 24 * HOUR
ATTEMPTS_PER_ADDRESS: int = 30
"""Password sign-ins one client address may try a minute. Generous, since many people can
share one address (a campus, an office, or a phone carrier's network); the limit per
account is what stops guessing one person's password."""
ATTEMPTS_PER_ACCOUNT: int = 10
"""Password sign-ins one email address may be tried with in ``ACCOUNT_WINDOW_SECONDS``,
from any number of client addresses."""
ACCOUNT_WINDOW_SECONDS: float = 15 * 60.0
ATTEMPTS_PER_SERVER: int = 1200
"""Password sign-ins the whole server takes a minute, across every instance: each costs
an Argon2 hash, so this bounds the work a flood from many addresses can cause. It is 40
addresses' worth of :data:`ATTEMPTS_PER_ADDRESS`, so no one address can use it up."""
LINKS_PER_ADDRESS: int = 20
"""Links one client address may ask for an hour, enough for a class or an office signing up
together from one shared address."""
LINKS_PER_ADDRESS_A_DAY: int = 60
"""Links one client address may ask for a day: a small part of the server's daily emails
(:data:`app.db.sent_emails.ASKED_PER_DAY`), so no one can use them up and keep everyone
else from signing in."""
LINKS_PER_EMAIL: int = 3
"""Links one inbox may be sent an hour, so nobody can flood someone's inbox."""
LINKS_PER_EMAIL_A_DAY: int = 10
"""Links one inbox may be sent a day."""
LINKS_PER_SERVER: int = 120
"""Links the whole server sends an hour, so that many addresses asking at once cannot spend
the day's emails in a few minutes."""


class PasswordSignInInfo(BaseModel):
    """Whether this server offers signing in with an email and password."""

    available: bool = Field(
        description="Whether it does: it needs a way to send email, set up by the server's "
        "owner."
    )
    min_length: int = Field(description="Fewest characters a password may have.")


class EmailAddress(BaseModel):
    """An address to send a link to, to make an account or choose a new password."""

    email: str = Field(min_length=3, max_length=320, description="The email address.")


class LinkSent(BaseModel):
    """What asking for a link says, the same whether or not the address has an account."""

    message: str = Field(description="What to do next.")


class LinkToken(BaseModel):
    """The token from an emailed link."""

    token: str = Field(min_length=20, max_length=128, description="The link's token.")


class LinkAddress(BaseModel):
    """The address a working link was sent to."""

    email: str = Field(description="The address the password will belong to.")
    has_account: bool = Field(
        default=False,
        description="Whether the address already has an account, whose devices and scripts "
        "can be signed out with the new password.",
    )


class NewPassword(BaseModel):
    """The password chosen on the page an emailed link opens."""

    token: str = Field(min_length=20, max_length=128, description="The link's token.")
    # Its length is checked by ``password_problem``, which explains a refusal plainly.
    password: str = Field(
        max_length=4 * MAX_PASSWORD_LENGTH,
        description=f"The new password, {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} "
        "characters.",
    )
    sign_out_everywhere: bool = Field(
        default=False,
        description="Whether to revoke every other key to the account too: every device's, "
        "however it signed in, and those made for scripts.",
    )


class PasswordSignIn(BaseModel):
    """An email and password to sign in with."""

    email: str = Field(min_length=3, max_length=320, description="The account's email address.")
    password: str = Field(
        min_length=1, max_length=MAX_PASSWORD_LENGTH, description="The account's password."
    )
    app: bool = Field(
        default=False, description="Whether the native app is signing in, which names its key."
    )
    two_factor: bool = Field(
        default=False,
        description="Whether this client can ask for a two-factor code. Without it, an "
        "account with two-factor sign-in is refused with 401 and told how to finish.",
    )


class PasswordSignedIn(BaseModel):
    """The API key a password sign-in issued, and whose account it is; or, for an account
    with two-factor sign-in, the token to finish with a code."""

    key: str | None = Field(
        description="The new API key, shown this once; null when a two-factor code is "
        "needed first."
    )
    email: str = Field(description="The account's email address.")
    two_factor_token: str | None = Field(
        default=None,
        description="When the account has two-factor sign-in: the token that "
        "POST /auth/two-factor takes with a code for the key, good for ten minutes.",
    )


def _too_many(exc: RateLimitExceeded, message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=message,
        headers={"Retry-After": str(exc.retry_after)},
    )


def _address(request: Request) -> str:
    return client_address(request)


def _sender() -> tuple[EmailSender, str]:
    """How emails are sent and the site their links point to, or a 404 without them."""
    settings = get_settings()
    sender, site = email_sender(settings), site_url(settings)
    if sender is None or site is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Signing in with an email and password is not set up on this server.",
        )
    return sender, site


def _email(value: str) -> str:
    """``value`` as accounts store addresses, or a 422 if it is not one."""
    email = normalize_email(value)
    if not is_one_address(email):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="That is not an email address.",
        )
    return email


def _unavailable(exc: SQLAlchemyError) -> HTTPException:
    logger.error("Password sign-in could not reach the database: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Accounts are unavailable right now. Please try again shortly.",
    )


def link_email(to: str, url: str, link: EmailLink) -> Email:
    """The email carrying ``url``, worded for an address with or without an account.

    Only the reader of the address sees which it is, since the page that asked says the
    same either way.
    """
    if link.has_password:
        subject = "Reset your PyQxel password"
        lead = "Someone asked to reset the password of the PyQxel account at this address."
        action = "Choose a new password"
    elif link.has_account:
        subject = "Add a password to your PyQxel account"
        lead = (
            "Someone asked to add a password to the PyQxel account at this address, so it "
            "can sign in with an email and password as well as the way it does now."
        )
        action = "Choose a password"
    else:
        subject = "Finish making your PyQxel account"
        lead = "Someone asked to make a PyQxel account with this address."
        action = "Choose a password"
    ignore = (
        "If that was not you, ignore this email: nothing changes unless the link is used, "
        f"and it stops working in {EMAIL_LINK_MINUTES} minutes. Never forward it, since "
        "whoever opens it can choose the password."
    )
    text = f"{lead}\n\n{action}: {url}\n\n{ignore}\n\nPyQxel"
    safe_url = html.escape(url, quote=True)
    body = (
        f"<p>{html.escape(lead)}</p>"
        f'<p><a href="{safe_url}" style="display:inline-block;padding:10px 16px;'
        "border-radius:8px;background:#2a78d6;color:#ffffff;font-weight:600;"
        f'text-decoration:none">{html.escape(action)}</a></p>'
        f"<p>Or open this address: {safe_url}</p>"
        f'<p style="color:#52514e">{html.escape(ignore)}</p><p>PyQxel</p>'
    )
    return Email(to=to, subject=subject, text=text, html=body)


def other_ways(detail: str) -> str:
    """``detail``, adding the providers that still sign people in without email."""
    providers = [provider.label for provider in configured_providers(get_settings()).values()]
    if not providers:
        return detail
    return f"{detail} Signing in with {listed(providers, 'or')} still works."


def mail_refused(exc: MailUnavailableError) -> HTTPException:
    """The answer for an email that was not sent: 503, with when to try again."""
    headers = None if exc.retry_after is None else {"Retry-After": str(exc.retry_after)}
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=other_ways(exc.detail),
        headers=headers,
    )


def offered(settings: Settings) -> bool:
    """Whether this server can send the emails password sign-in needs."""
    return email_sender(settings) is not None and site_url(settings) is not None


@router.get("", response_model=PasswordSignInInfo, summary="Password sign-in offered")
async def password_sign_in_info() -> PasswordSignInInfo:
    """Whether people can sign in with an email and password here, and the shortest
    password allowed."""
    return PasswordSignInInfo(available=offered(get_settings()), min_length=MIN_PASSWORD_LENGTH)


@router.post(
    "/link",
    response_model=LinkSent,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Email a link to choose a password",
)
async def send_password_link(body: EmailAddress, request: Request, session: Session) -> LinkSent:
    """Email ``email`` a link to choose a password, which makes the account if the
    address has none. The answer is the same either way.

    The email is sent before the answer, so a link that could not be sent is never
    reported as sent. That says nothing about whether the address has an account, since
    either way an email is sent.

    Returns 404 when this server cannot send email, 422 for something that is not an
    email address, 429 beyond 20 links an hour (60 a day) from one client or three an hour
    (10 a day) to one inbox, or when the whole server is asked for too many, and 503 when
    accounts are unavailable or the email could not be sent (while email is stopped, after
    the server's daily number, or when it fails).
    """
    sender, site = _sender()
    email = _email(body.email)
    try:
        # The server's own limit comes last, so refused requests do not use it up.
        for name, limit, window in (
            (_address(request), LINKS_PER_ADDRESS, HOUR),
            (_address(request), LINKS_PER_ADDRESS_A_DAY, DAY),
            (mailbox(email), LINKS_PER_EMAIL, HOUR),
            (mailbox(email), LINKS_PER_EMAIL_A_DAY, DAY),
            ("all", LINKS_PER_SERVER, HOUR),
        ):
            await check_rate_limit(f"password-link:{name}", limit, None, window, shared=True)
    except RateLimitExceeded as exc:
        raise _too_many(exc, "Too many emails asked for; please try again later.") from exc
    try:
        link = await new_email_link(session, email)
        # The token goes in the fragment, which browsers never send to a server, so it is
        # not written to logs, and a mail scanner that opens the link cannot use it up.
        url = f"{site}/signin/password#token={link.token}"
        await deliver(session, sender, link_email(email, url, link), "password_link")
    except MailUnavailableError as exc:
        raise mail_refused(exc) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
    return LinkSent(
        message=f"We sent a link to {email}. Open it within {EMAIL_LINK_MINUTES} minutes to "
        "choose your password. If it does not arrive, check your spam folder."
    )


@router.post("/check", response_model=LinkAddress, summary="Check an emailed link")
async def check_password_link(body: LinkToken, request: Request, session: Session) -> LinkAddress:
    """The address an emailed link was sent to, so its page can name the account,
    without using the link up.

    Returns 400 for a link that is unknown, used, or expired, 429 beyond the sign-in
    attempts one client may make a minute, and 503 when accounts are unavailable.
    """
    try:
        await check_rate_limit(f"password:{_address(request)}", ATTEMPTS_PER_ADDRESS, shared=True)
    except RateLimitExceeded as exc:
        raise _too_many(exc, "Too many attempts; please wait a minute.") from exc
    try:
        email = await email_for_link(session, body.token)
        known = email is not None and await find_user_by_email(session, email) is not None
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc
    if email is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="That link has expired or was already used. Ask for a new one.",
        )
    return LinkAddress(email=email, has_account=known)


@router.post("/set", response_model=PasswordSignedIn, summary="Choose a password")
async def set_password(body: NewPassword, request: Request, session: Session) -> PasswordSignedIn:
    """Set the password of the account an emailed link was sent to, making the account
    if there is none, and sign this browser in. Replacing a password signs out every
    device that signed in with the old one, and ``sign_out_everywhere`` revokes every
    other key as well. An account with two-factor sign-in gets
    ``two_factor_token`` in place of the key, to finish with a code.

    Returns 400 for a link that is unknown, used, or expired, 422 for a password too
    short, too long, or too easy to guess (the link still works then), 429 beyond the
    attempts one client may make a minute, and 503 when accounts are unavailable.
    """
    try:
        await check_rate_limit(f"password:{_address(request)}", ATTEMPTS_PER_ADDRESS, shared=True)
    except RateLimitExceeded as exc:
        raise _too_many(exc, "Too many attempts; please wait a minute.") from exc
    try:
        email = await email_for_link(session, body.token)
        if email is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="That link has expired or was already used. Ask for a new one.",
            )
        # Checked before the link is used up, so a refused password can be retried.
        problem = password_problem(body.password, email)
        if problem:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=problem)
        result = await use_email_link(
            session, body.token, body.password, sign_out_everywhere=body.sign_out_everywhere
        )
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="That link has expired or was already used. Ask for a new one.",
            )
        # The link proves the address, not the phone: the code is still asked for.
        if await two_factor.is_on(session, result.user.id):
            # The new password waits on the challenge and is set only once the code is
            # accepted, so the mailbox alone changes nothing.
            token = await two_factor.new_challenge(
                session,
                result.user.id,
                PASSWORD_SIGN_IN,
                "Email sign-in",
                "/",
                pending_password_hash=result.held_hash,
                pending_sign_out=body.sign_out_everywhere,
            )
            return PasswordSignedIn(key=None, email=result.user.email, two_factor_token=token)
        issued = await create_api_key(
            session,
            result.user.id,
            "Email sign-in",
            signed_in_with=PASSWORD_SIGN_IN,
            expires_after=timedelta(days=get_settings().sign_in_key_days),
            device=_device(request),
        )
    except SQLAlchemyError as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
    return PasswordSignedIn(key=issued.key, email=result.user.email)


@router.post("/sign-in", response_model=PasswordSignedIn, summary="Sign in with a password")
async def sign_in_with_password(
    body: PasswordSignIn, request: Request, session: Session
) -> PasswordSignedIn:
    """Sign in with an email and password and get an API key, which expires after
    ``SIGN_IN_KEY_DAYS`` and is revoked by signing out.

    An account with two-factor sign-in gets ``two_factor_token`` in place of the key when
    the client sends ``two_factor``, and 401 with how to finish otherwise.

    Returns 401 when the email and password do not match an account (the same for an
    unknown address), 404 when this server does not offer password sign-in, 429 beyond
    30 attempts a minute from one client, ten in 15 minutes at one account or the
    server's limit, and 503 when accounts are unavailable.
    """
    _sender()
    email = normalize_email(body.email)
    try:
        await check_rate_limit(f"password:{_address(request)}", ATTEMPTS_PER_ADDRESS, shared=True)
        await check_rate_limit(
            f"password-account:{email}",
            ATTEMPTS_PER_ACCOUNT,
            None,
            ACCOUNT_WINDOW_SECONDS,
            shared=True,
        )
        await check_rate_limit("password:all", ATTEMPTS_PER_SERVER, shared=True)
    except RateLimitExceeded as exc:
        raise _too_many(
            exc,
            "Too many sign-in attempts; please wait, or use Forgot password to get a link "
            "by email.",
        ) from exc
    try:
        user = await user_for_password(session, email, body.password)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="That email and password do not match an account. Check them, or "
                "use Forgot password to choose a new one.",
            )
        name = "Email sign-in (app)" if body.app else "Email sign-in"
        if await two_factor.is_on(session, user.id):
            if not body.two_factor:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED, detail=_update_to_finish()
                )
            token = await two_factor.new_challenge(session, user.id, PASSWORD_SIGN_IN, name, "/")
            return PasswordSignedIn(key=None, email=user.email, two_factor_token=token)
        issued = await create_api_key(
            session,
            user.id,
            name,
            signed_in_with=PASSWORD_SIGN_IN,
            expires_after=timedelta(days=get_settings().sign_in_key_days),
            device=_device(request),
        )
    except SQLAlchemyError as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
    return PasswordSignedIn(key=issued.key, email=user.email)


def _update_to_finish() -> str:
    """What an app too old to ask for a two-factor code is told, once the password was
    right: the ways it can still finish."""
    providers = [provider.label for provider in configured_providers(get_settings()).values()]
    lead = (
        "Your password is right, but this account also uses two-factor sign-in, which this "
        "version of PyQxel cannot ask for."
    )
    if not providers:
        return f"{lead} Update PyQxel to sign in here, or sign in on the website."
    return (
        f"{lead} Update PyQxel, or choose Continue with {listed(providers, 'or')} here, which "
        "finishes in your browser and asks for the code there. It reaches this account when "
        "it uses the same email address."
    )


def _device(request: Request) -> str | None:
    """The kind of device ``request`` came from, for the list of signed-in devices."""
    return device_label(request.headers.get("user-agent"), request.headers.get("origin"))
