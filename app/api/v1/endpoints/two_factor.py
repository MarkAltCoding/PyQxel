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
from datetime import timedelta
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser, presented_key
from app.core.config import get_settings
from app.core.devices import device_label
from app.core.email import Email, EmailError, EmailSender, email_sender
from app.core.identity import client_address
from app.core.rate_limit import RateLimitExceeded, check_rate_limit
from app.core.security import CredentialsUnavailableError, encryption_available
from app.core.totp import setup_uri
from app.db import two_factor
from app.db.session import get_session
from app.db.two_factor import NoSetupError, TooManyCodesError, TwoFactorAlreadyOnError
from app.db.users import create_api_key, get_user, hold_app_sign_in
from app.models.two_factor import (
    RecoveryCodes,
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
CODES_PER_ADDRESS: int = 10
"""Two-factor codes one client address may send a minute, across every account."""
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


async def _limit_address(request: Request) -> None:
    """Count a code from this client address.

    Raises:
        HTTPException: 429 beyond ``CODES_PER_ADDRESS`` this minute.
    """
    try:
        await check_rate_limit(f"two-factor:{client_address(request)}", CODES_PER_ADDRESS)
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
            "for a while.",
        ) from exc
    if kind is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=WRONG_CODE)
    return kind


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


async def _send(sender: EmailSender, email: Email) -> None:
    try:
        await sender.send(email)
    except EmailError as exc:
        logger.error("Could not send a two-factor notice: %s", exc)


def _notify(tasks: BackgroundTasks, to: str, subject: str, lead: str) -> None:
    """Email a notice after the answer goes, when this server can send email."""
    sender = email_sender(get_settings())
    if sender is not None:
        tasks.add_task(_send, sender, _notice(to, subject, lead))


async def _status(session: AsyncSession, user_id: str) -> TwoFactorStatus:
    found = await two_factor.state(session, user_id)
    return TwoFactorStatus(
        available=encryption_available(),
        enabled=found.enabled,
        enabled_at=found.enabled_at,
        recovery_codes_left=found.recovery_codes_left,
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
async def start_two_factor(user: CurrentUser, session: Session) -> TwoFactorSetup:
    """Make a new authenticator secret to scan. Nothing changes at sign-in until a code
    from it is confirmed with ``/enable``; starting again replaces it.

    Returns 409 when two-factor sign-in is already on, and 503 when this server cannot
    store the secret or the database is unavailable.
    """
    if not encryption_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="This server cannot store two-factor secrets: its encryption key is not set.",
        )
    try:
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
    keys made for scripts keep working.

    Returns 400 for a wrong code, 409 when no setup was started or it is already on, 429
    beyond the codes one client may send a minute or an account may be tried with, and
    503 when the database or the encryption key is unavailable.
    """
    await _limit_address(request)
    try:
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
        left = None
        if kind == "recovery":
            left = (await two_factor.state(session, user.id)).recovery_codes_left
            _notify(
                tasks,
                user.email,
                "A recovery code signed in to your PyQxel account",
                f"A recovery code was used to sign in to your PyQxel account; {left} "
                "remain. Make new ones in Settings if you are running low.",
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
        key=issued.key, email=user.email, next=challenge.destination, recovery_codes_left=left
    )
