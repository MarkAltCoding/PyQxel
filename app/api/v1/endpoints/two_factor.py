"""Two-factor sign-in: turning it on and off in Settings, and finishing a sign-in with a
code from an authenticator app or a recovery code.

Every way of signing in that issues a new key asks for the code once its first step
passes, when the account has two-factor sign-in on: a password (``/auth/password/sign-in``
and choosing one from an emailed link, ``/auth/password/set``), and GitHub, Google, or
Apple (``/auth/{provider}/callback``), for the website and for the native app alike. Each
gives a short-lived token in place of the key, which ``POST /auth/two-factor`` trades with
a right code for the key. A sign-in the native app started in the system browser takes its
code there too, on the website, which then hands the app its one-time ``pyqxel://signin``
code as before, so released apps that know nothing of two-factor sign-in still finish it.

Keys issued before two-factor sign-in was turned on keep working, and so do keys made
for scripts; renewing a sign-in key (``/auth/renew``) is not a new sign-in. Turning it on
offers to sign out every other device, which then signs in again with a code.

Codes are limited per client address (in each server's memory) and per account (in the
database, :mod:`app.db.two_factor`), and each one works once.
"""

import html
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser, presented_key
from app.core.config import get_settings
from app.core.devices import device_label
from app.core.email import Email, EmailSender, email_sender, site_url
from app.core.identity import client_address
from app.core.rate_limit import RateLimitExceeded, check_rate_limit
from app.core.security import CredentialsUnavailableError, encryption_available
from app.core.totp import setup_uri
from app.db import two_factor
from app.db.session import get_session
from app.db.two_factor import NoSetupError, TooManyCodesError, TwoFactorAlreadyOnError
from app.db.passwords import set_password_hash
from app.db.users import (
    create_api_key,
    get_user,
    hold_app_sign_in,
    link_identity,
    signed_in_recently,
)
from app.api.mail import MailUnavailableError, deliver, deliver_later
from app.api.v1.endpoints.password_signin import mail_refused
from app.models.two_factor import (
    RecoveryAsk,
    RecoveryAsked,
    RecoveryCodes,
    RecoveryLink,
    RecoveryResult,
    TwoFactorCode,
    TwoFactorEnable,
    TwoFactorSetup,
    TwoFactorSignedIn,
    TwoFactorSignIn,
    TwoFactorStatus,
)

logger = logging.getLogger(__name__)

router = APIRouter()
"""Routes under ``/me/two-factor``, for the signed-in account."""
auth_router = APIRouter()
"""Routes under ``/auth/two-factor``, which come before a key is issued."""

Session = Annotated[AsyncSession, Depends(get_session)]

APP_LINK = "pyqxel://signin"
"""The link that opens the native app's sign-in page (as ``signin.APP_LINK``)."""
CODES_PER_ADDRESS: int = 5
"""Two-factor codes one client address may send a minute, across every account. The
limits per account, kept in the database, are what stop guessing one person's code."""
RECOVERIES_PER_ADDRESS: int = 5
"""Recoveries by email one client address may ask for an hour."""
RECOVERIES_PER_ACCOUNT: int = 3
"""Recovery emails one account may be sent a day, so nobody can flood its inbox."""
DAY = 24 * 60 * 60.0
WRONG_CODE = (
    "That code is not right, or was already used. Enter the six digits your authenticator "
    "app shows for PyQxel now, or one of your recovery codes."
)


def _too_many(retry_after: int, message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=message,
        headers={"Retry-After": str(retry_after)},
    )


def _unavailable(exc: Exception) -> HTTPException:
    logger.error("Two-factor sign-in could not reach the database or its key: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Two-factor sign-in is unavailable right now. Please try again shortly.",
    )


RECENT_SIGN_IN: timedelta = timedelta(hours=1)
"""How recently this device must have signed in to turn two-factor sign-in on."""


async def _require_recent_sign_in(session: AsyncSession, request: Request) -> None:
    """Refuse unless this request's key is a browser's or app's sign-in from the last
    hour, so a stolen or long-lived key cannot put its holder's authenticator on the
    account and lock the owner out.

    Raises:
        HTTPException: 403 otherwise.
    """
    if not await signed_in_recently(session, presented_key(request), RECENT_SIGN_IN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="To keep your account safe, turning on two-factor sign-in needs a recent "
            "sign-in. Sign out, sign in again, and turn it on within the hour.",
        )


async def _limit_address(request: Request) -> None:
    """Count a code from this client address.

    Raises:
        HTTPException: 429 beyond ``CODES_PER_ADDRESS`` this minute.
    """
    try:
        await check_rate_limit(
            f"two-factor:{client_address(request)}", CODES_PER_ADDRESS, shared=True
        )
    except RateLimitExceeded as exc:
        raise _too_many(exc.retry_after, "Too many codes tried; please wait a minute.") from exc


async def _checked(session: AsyncSession, user_id: str, code: str) -> two_factor.CodeKind:
    """Use up ``code`` on the account, or raise the HTTP error that explains why not."""
    try:
        kind = await two_factor.check_code(session, user_id, code)
    except TooManyCodesError as exc:
        raise _too_many(
            exc.retry_after,
            "Too many wrong codes were tried on this account lately, so codes are paused "
            "for a while. If you lost your phone and your recovery codes, choose Lost your "
            "phone to turn two-factor sign-in off by email.",
        ) from exc
    if kind is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=WRONG_CODE)
    return kind


async def require_code(
    session: AsyncSession, user_id: str, code: str | None, request: Request
) -> None:
    """For an account with two-factor sign-in, use up a current code (or a recovery code)
    before a change that would outlast a stolen sign-in, such as a new script key.

    Raises:
        HTTPException: 400 for a missing or wrong code, 429 beyond the codes one client
            may send a minute or the account may be tried with.
    """
    if not await two_factor.is_on(session, user_id):
        return
    if not code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Two-factor sign-in is on, so this needs a code from your authenticator app.",
        )
    await _limit_address(request)
    await _checked(session, user_id, code)


def _notice(to: str, subject: str, lead: str) -> Email:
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


def _notify(tasks: BackgroundTasks, to: str, subject: str, lead: str) -> None:
    """Email a notice after the answer goes, when this server can send email."""
    sender = email_sender(get_settings())
    if sender is not None:
        tasks.add_task(deliver_later, sender, _notice(to, subject, lead), "two_factor_notice")


async def _status(session: AsyncSession, user_id: str) -> TwoFactorStatus:
    found = await two_factor.state(session, user_id)
    return TwoFactorStatus(
        available=encryption_available(),
        enabled=found.enabled,
        enabled_at=found.enabled_at,
        recovery_codes_left=found.recovery_codes_left,
        recovery_ready_at=found.recovery_ready_at,
    )


@router.get("", response_model=TwoFactorStatus, summary="Your two-factor sign-in")
async def read_two_factor(user: CurrentUser, session: Session) -> TwoFactorStatus:
    """Whether your account asks for a code after the first step of signing in, and how
    many recovery codes are left.

    Returns 503 when the database is unavailable.
    """
    try:
        return await _status(session, user.id)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc


@router.post("/setup", response_model=TwoFactorSetup, summary="Start setting up two-factor")
async def start_two_factor(user: CurrentUser, session: Session, request: Request) -> TwoFactorSetup:
    """Make a new authenticator secret to scan. Nothing changes at sign-in until a code
    from it is confirmed with ``/enable``; starting again replaces it. Needs a browser or
    app that signed in within the hour.

    Returns 403 without a recent sign-in, 409 when two-factor sign-in is already on, and
    503 when this server cannot store the secret or the database is unavailable.
    """
    if not encryption_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="This server cannot store two-factor secrets: its encryption key is not set.",
        )
    try:
        await _require_recent_sign_in(session, request)
        secret = await two_factor.begin_setup(session, user.id)
    except TwoFactorAlreadyOnError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (SQLAlchemyError, CredentialsUnavailableError) as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
    return TwoFactorSetup(secret=secret, uri=setup_uri(secret, user.email))


@router.post("/enable", response_model=RecoveryCodes, summary="Turn on two-factor sign-in")
async def enable_two_factor(
    body: TwoFactorEnable,
    user: CurrentUser,
    session: Session,
    request: Request,
    tasks: BackgroundTasks,
) -> RecoveryCodes:
    """Turn two-factor sign-in on with a code from the secret ``/setup`` gave, which
    proves the authenticator app has it, and get recovery codes, shown this once. With
    ``sign_out_other_devices``, every other browser and app signed in is signed out;
    keys made for scripts keep working. Needs a browser or app that signed in within the
    hour.

    Returns 400 for a wrong code, 403 without a recent sign-in, 409 when no setup was
    started or it is already on, 429
    beyond the codes one client may send a minute or an account may be tried with, and
    503 when the database or the encryption key is unavailable.
    """
    await _limit_address(request)
    try:
        await _require_recent_sign_in(session, request)
        turned_on = await two_factor.turn_on(
            session, user.id, body.code, body.sign_out_other_devices, presented_key(request)
        )
    except NoSetupError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except TooManyCodesError as exc:
        raise _too_many(exc.retry_after, "Too many wrong codes; please wait.") from exc
    except (SQLAlchemyError, CredentialsUnavailableError) as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
    if turned_on is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="That code is not right. Enter the six digits your authenticator app shows "
            "for PyQxel now; if it was scanned before, scan the new QR code.",
        )
    _notify(
        tasks,
        user.email,
        "Two-factor sign-in is on for your PyQxel account",
        "Two-factor sign-in was turned on for your PyQxel account: signing in now asks for "
        "a code from your authenticator app.",
    )
    return RecoveryCodes(recovery_codes=turned_on.recovery_codes, signed_out=turned_on.signed_out)


@router.post("/recovery-codes", response_model=RecoveryCodes, summary="Make new recovery codes")
async def new_recovery_codes(
    body: TwoFactorCode, user: CurrentUser, session: Session, request: Request
) -> RecoveryCodes:
    """Replace your recovery codes with new ones, shown this once; the old ones stop
    working. Needs a current code, so a stolen sign-in alone cannot take them.

    Returns 400 for a wrong code, 409 when two-factor sign-in is off, 429 beyond the codes
    one client may send a minute or an account may be tried with, and 503 when the
    database or the encryption key is unavailable.
    """
    await _limit_address(request)
    try:
        if not await two_factor.is_on(session, user.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Two-factor sign-in is off."
            )
        await _checked(session, user.id, body.code)
        codes = await two_factor.replace_recovery_codes(session, user.id)
    except (SQLAlchemyError, CredentialsUnavailableError) as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
    return RecoveryCodes(recovery_codes=codes)


@router.post("/disable", response_model=TwoFactorStatus, summary="Turn off two-factor sign-in")
async def disable_two_factor(
    body: TwoFactorCode,
    user: CurrentUser,
    session: Session,
    request: Request,
    tasks: BackgroundTasks,
) -> TwoFactorStatus:
    """Turn two-factor sign-in off with a current code (or a recovery code), forgetting
    the secret and the recovery codes. An email tells the account's address.

    Returns 400 for a wrong code, 409 when it is already off, 429 beyond the codes one
    client may send a minute or an account may be tried with, and 503 when the database
    or the encryption key is unavailable.
    """
    await _limit_address(request)
    try:
        if not await two_factor.is_on(session, user.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Two-factor sign-in is already off."
            )
        await _checked(session, user.id, body.code)
        await two_factor.turn_off(session, user.id)
        answer = await _status(session, user.id)
    except (SQLAlchemyError, CredentialsUnavailableError) as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
    _notify(
        tasks,
        user.email,
        "Two-factor sign-in was turned off on your PyQxel account",
        "Two-factor sign-in was turned off for your PyQxel account: signing in no longer "
        "asks for a code from an authenticator app.",
    )
    return answer


@router.post(
    "/recovery/cancel", response_model=TwoFactorStatus, summary="Cancel turning two-factor off"
)
async def cancel_recovery(
    body: TwoFactorCode, user: CurrentUser, session: Session, request: Request
) -> TwoFactorStatus:
    """Cancel a recovery by email in progress on your account, from a signed-in device,
    with a current code or a recovery code, so a stolen sign-in alone cannot stop the
    owner from getting back in. (An accepted code cancels it in any case.)

    Returns 400 for a wrong code, 429 beyond the codes one client may send a minute or an
    account may be tried with, and 503 when the database is unavailable.
    """
    await _limit_address(request)
    try:
        if await two_factor.is_on(session, user.id):
            await _checked(session, user.id, body.code)
        await two_factor.cancel_recovery(session, user_id=user.id)
        return await _status(session, user.id)
    except SQLAlchemyError as exc:
        await session.rollback()
        raise _unavailable(exc) from exc


@auth_router.post("", response_model=TwoFactorSignedIn, summary="Finish signing in with a code")
async def finish_two_factor_sign_in(
    body: TwoFactorSignIn, request: Request, session: Session, tasks: BackgroundTasks
) -> TwoFactorSignedIn:
    """Finish a sign-in whose first step gave a two-factor token, with a code from the
    authenticator app or a recovery code, and get its API key. A sign-in the native app
    started in the system browser gets ``app_link`` instead, which hands the app a
    one-time code to collect its key with.

    Returns 400 for a wrong or used code, or a token that is unknown, expired, or has had
    five tries (sign in again then), 429 beyond the codes one client may send a minute or
    an account may be tried with, and 503 when accounts are unavailable.
    """
    await _limit_address(request)
    try:
        challenge = await two_factor.open_challenge(session, body.token)
        if challenge is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This sign-in expired or had too many wrong codes. Please sign in again.",
            )
        kind = await _checked(session, challenge.user_id, body.code)
        user = await get_user(session, challenge.user_id)
        if user is None or not await two_factor.finish_challenge(session, challenge):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This sign-in was already finished. Please sign in again.",
            )
        if challenge.pending_password_hash is not None:
            # The password an emailed link chose takes effect only now, with the code.
            await set_password_hash(session, user.id, challenge.pending_password_hash)
        if challenge.pending_identity is not None:
            # So is a GitHub or Google identity new to the account.
            await link_identity(
                session, user.id, challenge.signed_in_with, challenge.pending_identity, user.email
            )
        left = None
        fresh: list[str] | None = None
        if kind == "recovery":
            left = (await two_factor.state(session, user.id)).recovery_codes_left
            if left == 0:
                # The last one: a new set, so the account is never left without any.
                fresh = await two_factor.replace_recovery_codes(session, user.id)
                left = len(fresh)
            _notify(
                tasks,
                user.email,
                "A recovery code signed in to your PyQxel account",
                "A recovery code was used to sign in to your PyQxel account; "
                + (
                    "it was the last, so a new set was made and shown at sign-in."
                    if fresh
                    else f"{left} remain. Make new ones in Settings if you are running low."
                ),
            )
        if challenge.app_challenge is not None:
            handoff = await hold_app_sign_in(
                session,
                user.id,
                challenge.signed_in_with,
                challenge.app_challenge,
                challenge.destination,
            )
            link = f"{APP_LINK}#{urlencode({'code': handoff, 'next': challenge.destination})}"
            return TwoFactorSignedIn(
                email=user.email,
                next=challenge.destination,
                app_link=link,
                recovery_codes_left=left,
                recovery_codes=fresh,
            )
        issued = await create_api_key(
            session,
            user.id,
            challenge.key_name,
            signed_in_with=challenge.signed_in_with,
            expires_after=timedelta(days=get_settings().sign_in_key_days),
            device=device_label(request.headers.get("user-agent"), request.headers.get("origin")),
        )
    except (SQLAlchemyError, CredentialsUnavailableError) as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
    return TwoFactorSignedIn(
        key=issued.key,
        email=user.email,
        next=challenge.destination,
        recovery_codes_left=left,
        recovery_codes=fresh,
    )


def _recovery_sender() -> tuple[EmailSender, str]:
    """How recovery emails are sent and the site their links open, or a 404 without them."""
    settings = get_settings()
    sender, site = email_sender(settings), site_url(settings)
    if sender is None or site is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recovery by email is not set up on this server.",
        )
    return sender, site


def _moment(moment: datetime) -> str:
    """A moment as people read it, in Eastern Time, as the app shows every time."""
    eastern = moment.astimezone(ZoneInfo("America/New_York"))
    return f"{eastern:%B} {eastern.day}, {eastern:%Y}, at {eastern:%I:%M %p} ET".replace(" 0", " ")


def recovery_email(to: str, site: str, started: two_factor.RecoveryStarted) -> Email:
    """The email that turns two-factor sign-in off a day later, or cancels that."""
    finish = f"{site}/signin/recover#token={started.token}"
    cancel = f"{site}/signin/recover#cancel={started.cancel_token}"
    when = _moment(started.ready_at)
    lead = (
        "Someone who signed in to your PyQxel account asked to turn off its two-factor "
        "sign-in, saying the phone and the recovery codes are lost."
    )
    wait = (
        f"For your safety, the link below works from {when}. Opening it then turns "
        "two-factor sign-in off and signs out every device, and you sign in again with "
        "your password, GitHub, or Google."
    )
    stop = (
        "If this was not you, cancel it now, then choose a new password: whoever asked "
        "knows your current one, or has your GitHub or Google account."
    )
    text = "\n\n".join(
        [lead, wait, f"Turn off two-factor sign-in: {finish}", stop, f"Cancel: {cancel}", "PyQxel"]
    )
    body = (
        f"<p>{html.escape(lead)}</p><p>{html.escape(wait)}</p>"
        f'<p><a href="{html.escape(finish, quote=True)}">Turn off two-factor sign-in</a></p>'
        f"<p><strong>{html.escape(stop)}</strong></p>"
        f'<p><a href="{html.escape(cancel, quote=True)}" style="display:inline-block;'
        "padding:10px 16px;border-radius:8px;background:#b3261e;color:#ffffff;"
        'font-weight:600;text-decoration:none">This was not me: cancel</a></p><p>PyQxel</p>'
    )
    return Email(
        to=to, subject="Turning off two-factor sign-in on your PyQxel account", text=text, html=body
    )


@auth_router.post(
    "/recovery",
    response_model=RecoveryAsked,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask to turn two-factor off by email",
)
async def ask_recovery(body: RecoveryAsk, request: Request, session: Session) -> RecoveryAsked:
    """For someone who lost both the phone and the recovery codes: email the account a
    link that turns two-factor sign-in off a day from now, and a link that cancels it.
    Needs the token of a sign-in that passed its first step. Any accepted code cancels it.

    Returns 400 for a token that is unknown or expired, or that came from an emailed link
    or a GitHub or Google identity new to the account (each proves only the mailbox, the
    same proof the recovery email asks for), 404 when this server cannot send
    email, 429 beyond five requests an hour from one client or three emails a day to one
    account, and 503 when accounts are unavailable or the email could not be sent.
    """
    sender, site = _recovery_sender()
    try:
        await check_rate_limit(
            f"two-factor-recovery:{client_address(request)}",
            RECOVERIES_PER_ADDRESS,
            None,
            3600.0,
            shared=True,
        )
    except RateLimitExceeded as exc:
        raise _too_many(exc.retry_after, "Too many requests; please try again later.") from exc
    try:
        user_id = await two_factor.peek_challenge(session, body.token)
        user = None if user_id is None else await get_user(session, user_id)
        if user is None or not await two_factor.is_on(session, user.id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "This sign-in expired, or cannot ask for this: sign in again with your "
                    "password, or with GitHub or Google as you have before, then ask again."
                ),
            )
        try:
            await check_rate_limit(
                f"two-factor-recovery:{user.id}", RECOVERIES_PER_ACCOUNT, None, DAY, shared=True
            )
        except RateLimitExceeded as exc:
            raise _too_many(
                exc.retry_after, "A recovery email was already sent; please check your inbox."
            ) from exc
        started = await two_factor.start_recovery(session, user.id)
        # Sent before the answer, so a recovery email that could not go out is never
        # reported as sent.
        await deliver(session, sender, recovery_email(user.email, site, started), "recovery")
    except MailUnavailableError as exc:
        raise mail_refused(exc) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
    return RecoveryAsked(
        message=f"We emailed {user.email}. The link in it works from "
        f"{_moment(started.ready_at)}, and turns two-factor sign-in off then. If you find "
        "your phone or a recovery code before that, just sign in with it, which cancels this.",
        ready_at=started.ready_at,
    )


@auth_router.post(
    "/recovery/finish", response_model=RecoveryResult, summary="Turn two-factor off by email"
)
async def finish_recovery(
    body: RecoveryLink, request: Request, session: Session, tasks: BackgroundTasks
) -> RecoveryResult:
    """Turn two-factor sign-in off with the emailed recovery link, once its day has
    passed, and sign out every device signed in to the account.

    Returns 400 for a link that is unknown, used, canceled, or expired, 409 before it
    works (the detail says when), 429 beyond the codes one client may send a minute, and
    503 when accounts are unavailable.
    """
    await _limit_address(request)
    try:
        outcome = await two_factor.finish_recovery(session, body.token)
        user = None if outcome.user_id is None else await get_user(session, outcome.user_id)
    except SQLAlchemyError as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
    if outcome.result == "early" and outcome.ready_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"This link works from {_moment(outcome.ready_at)}. Open it again then.",
        )
    if outcome.result != "done" or user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This link was used, canceled, or has expired. Sign in and ask again if "
            "you still need to.",
        )
    _notify(
        tasks,
        user.email,
        "Two-factor sign-in was turned off on your PyQxel account",
        "A recovery link turned off two-factor sign-in for your PyQxel account and signed "
        "out every device.",
    )
    return RecoveryResult(
        message="Two-factor sign-in is off, and every device was signed out. Sign in again, "
        "then turn it on again in Settings with your new phone."
    )


@auth_router.post(
    "/recovery/cancel", response_model=RecoveryResult, summary="Cancel turning two-factor off"
)
async def cancel_recovery_by_link(
    body: RecoveryLink, request: Request, session: Session
) -> RecoveryResult:
    """Cancel a recovery by email with the cancel link in its email.

    Every cancel link emailed for a request works, the first as well as the last. The
    answer says when there was nothing left to cancel.

    Returns 429 beyond the codes one client may send a minute, and 503 when accounts are
    unavailable.
    """
    await _limit_address(request)
    try:
        canceled = await two_factor.cancel_recovery(session, cancel_token=body.token)
    except SQLAlchemyError as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
    if canceled is None:
        return RecoveryResult(
            message="There was nothing to cancel: this request was already canceled, finished, "
            "or has expired. If two-factor sign-in is off and you did not turn it off, sign in, "
            "choose a new password, and turn it on again."
        )
    return RecoveryResult(
        message="Canceled: two-factor sign-in stays on. If you did not ask for it, choose a "
        "new password now, since whoever asked got past it."
    )
