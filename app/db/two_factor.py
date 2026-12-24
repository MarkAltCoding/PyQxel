"""Storage of two-factor sign-in: each account's authenticator secret, its recovery codes,
the sign-ins waiting for a code, and the wrong codes tried.

The secret is kept Fernet-encrypted under ``CREDENTIALS_ENCRYPTION_KEY``, which lives
outside the database, since the server must read it back to check codes. Recovery codes
and challenge tokens are kept only as hashes.

Every code is accepted at most once: an authenticator code only for a later 30-second
step than the last one accepted (``users.totp_last_step``, moved forward in one
statement), and a recovery code by deleting its row, so two requests sent with the same
code at once cannot both succeed. Wrong codes are counted per account in the database,
so the limit holds across server instances and however many addresses send them.
"""

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import totp
from app.core.security import decrypt_secret, encrypt_secret, hash_api_key
from app.db.tables import (
    ApiKeyRecord,
    TwoFactorChallengeRecord,
    TwoFactorFailureRecord,
    TwoFactorRecoveryCancelRecord,
    TwoFactorRecoveryCodeRecord,
    TwoFactorRecoveryRecord,
    UserRecord,
    as_utc,
)

CHALLENGE_MINUTES: int = 10
"""How long a sign-in waits for its two-factor code."""
ATTEMPTS_PER_CHALLENGE: int = 5
"""Codes one waiting sign-in may try before it must start again from the first step."""
FAILURES_PER_WINDOW: int = 5
"""Wrong codes an account may be tried with in ``FAILURE_WINDOW``, from anywhere."""
FAILURE_WINDOW: timedelta = timedelta(minutes=15)
FAILURES_PER_DAY: int = 20
"""Wrong codes an account may be tried with in a day. With three codes accepted at any
moment, guessing at this rate succeeds about once in 17,000 days."""

CodeKind = Literal["authenticator", "recovery"]


class TwoFactorAlreadyOnError(ValueError):
    """Raised when setting up two-factor sign-in on an account that has it on."""


class NoSetupError(ValueError):
    """Raised when confirming a setup that was never started."""


@dataclass(frozen=True)
class TooManyCodesError(Exception):
    """Raised when an account has been tried with too many wrong codes lately."""

    retry_after: int
    """Seconds until another code may be tried."""


@dataclass(frozen=True)
class TwoFactorState:
    """Whether an account has two-factor sign-in, and what is left of it."""

    enabled: bool
    enabled_at: datetime | None
    recovery_codes_left: int
    setup_pending: bool
    recovery_ready_at: datetime | None = None


async def _account(session: AsyncSession, user_id: str) -> UserRecord:
    record = await session.get(UserRecord, user_id)
    assert record is not None, "the account was authenticated"
    return record


async def is_on(session: AsyncSession, user_id: str) -> bool:
    """Whether the account signs in with a second factor."""
    secret = await session.scalar(select(UserRecord.totp_secret).where(UserRecord.id == user_id))
    return secret is not None


async def state(session: AsyncSession, user_id: str) -> TwoFactorState:
    """The account's two-factor sign-in, as Settings shows it."""
    record = await _account(session, user_id)
    left = await session.scalar(
        select(func.count())
        .select_from(TwoFactorRecoveryCodeRecord)
        .where(TwoFactorRecoveryCodeRecord.user_id == user_id)
    )
    return TwoFactorState(
        enabled=record.totp_secret is not None,
        enabled_at=(
            None if record.two_factor_enabled_at is None else as_utc(record.two_factor_enabled_at)
        ),
        recovery_codes_left=int(left or 0) if record.totp_secret is not None else 0,
        setup_pending=record.totp_pending_secret is not None,
        recovery_ready_at=await pending_recovery(session, user_id),
    )


async def begin_setup(session: AsyncSession, user_id: str) -> str:
    """A new authenticator secret for the account, kept until a code from it turns
    two-factor sign-in on. Starting again replaces it.

    Raises:
        TwoFactorAlreadyOnError: If the account already has it on.
        CredentialsUnavailableError: If the server cannot encrypt the secret.
    """
    record = await _account(session, user_id)
    if record.totp_secret is not None:
        raise TwoFactorAlreadyOnError("Two-factor sign-in is already on.")
    secret = totp.new_secret()
    record.totp_pending_secret = encrypt_secret(secret)
    record.totp_last_step = None
    await session.commit()
    return secret


async def _count_attempt(session: AsyncSession, user_id: str) -> int:
    """Count a code tried on the account as wrong until it proves right, and refuse it
    when the account has had too many wrong ones lately. Returns the row's id, which a
    right code deletes.

    Counting before checking, and committing at once, means codes sent all together are
    counted against each other rather than all checked first.

    Raises:
        TooManyCodesError: Beyond ``FAILURES_PER_WINDOW`` or ``FAILURES_PER_DAY``.
    """
    now = datetime.now(timezone.utc)
    await session.execute(
        delete(TwoFactorFailureRecord).where(
            TwoFactorFailureRecord.failed_at <= now - timedelta(days=1)
        )
    )
    attempt = TwoFactorFailureRecord(user_id=user_id, failed_at=now)
    session.add(attempt)
    await session.commit()
    times = [
        as_utc(moment)
        for moment in await session.scalars(
            select(TwoFactorFailureRecord.failed_at)
            .where(
                TwoFactorFailureRecord.user_id == user_id,
                TwoFactorFailureRecord.failed_at > now - timedelta(days=1),
            )
            .order_by(TwoFactorFailureRecord.failed_at)
        )
    ]
    recent = [moment for moment in times if moment > now - FAILURE_WINDOW]
    for counted, limit, window in (
        (recent, FAILURES_PER_WINDOW, FAILURE_WINDOW),
        (times, FAILURES_PER_DAY, timedelta(days=1)),
    ):
        if len(counted) > limit:
            # Open again when the oldest attempt that keeps it over the limit leaves the window.
            reopens = counted[len(counted) - limit - 1] + window
            raise TooManyCodesError(retry_after=max(1, int((reopens - now).total_seconds()) + 1))
    return attempt.id


async def check_code(
    session: AsyncSession, user_id: str, text: str, *, pending: bool = False
) -> CodeKind | None:
    """Accept ``text`` as the account's authenticator code or one of its recovery codes,
    using it up; ``None`` when it is neither (or was already used).

    With ``pending``, only an authenticator code from the secret being set up counts.

    Raises:
        TooManyCodesError: When the account has been tried with too many wrong codes.
        CredentialsUnavailableError: If the server cannot decrypt the secret.
    """
    try:
        attempt: int | None = await _count_attempt(session, user_id)
    except TooManyCodesError:
        # Someone guessing wrong codes must not lock the owner out for a day: a recovery
        # code, about 79 random bits, still works past the limit, since guessing one is
        # hopeless however many tries are allowed.
        if pending or totp.recovery_code(text) is None or totp.authenticator_code(text) is not None:
            raise
        attempt = None
    kind = await _use_code(session, user_id, text, pending)
    if kind is None and attempt is None:
        raise TooManyCodesError(retry_after=int(FAILURE_WINDOW.total_seconds()))
    if kind is not None:
        if attempt is not None:
            await session.execute(
                delete(TwoFactorFailureRecord).where(TwoFactorFailureRecord.id == attempt)
            )
        # Whoever has a working code still has the phone or the codes, so a recovery by
        # email in progress was not theirs to need, or no longer is.
        await _drop_recoveries(session, user_id)
        await session.commit()
    return kind


async def _drop_recoveries(session: AsyncSession, user_id: str) -> None:
    """Forget the account's recovery by email in progress and every cancel link sent for it."""
    for table in (TwoFactorRecoveryRecord, TwoFactorRecoveryCancelRecord):
        await session.execute(delete(table).where(table.user_id == user_id))


async def _use_code(
    session: AsyncSession, user_id: str, text: str, pending: bool
) -> CodeKind | None:
    record = await _account(session, user_id)
    stored = record.totp_pending_secret if pending else record.totp_secret
    if stored is None:
        return None
    code = totp.authenticator_code(text)
    if code is not None:
        secret = decrypt_secret(stored).get_secret_value()
        step = totp.matching_step(secret, code)
        if step is None:
            return None
        # A setup's code is used up too: two-factor sign-in starts from its step.
        moved = await session.execute(
            update(UserRecord)
            .where(
                UserRecord.id == user_id,
                or_(UserRecord.totp_last_step.is_(None), UserRecord.totp_last_step < step),
            )
            .values(totp_last_step=step)
        )
        await session.commit()
        return "authenticator" if moved.rowcount else None  # type: ignore[attr-defined]
    recovery = totp.recovery_code(text)
    if recovery is None or pending:
        return None
    taken = await session.execute(
        delete(TwoFactorRecoveryCodeRecord).where(
            TwoFactorRecoveryCodeRecord.user_id == user_id,
            TwoFactorRecoveryCodeRecord.code_hash == totp.hash_recovery_code(recovery),
        )
    )
    await session.commit()
    return "recovery" if taken.rowcount else None  # type: ignore[attr-defined]


async def _new_recovery_codes(session: AsyncSession, user_id: str) -> list[str]:
    """Replace the account's recovery codes with new ones, returned this once."""
    codes = totp.new_recovery_codes()
    now = datetime.now(timezone.utc)
    await session.execute(
        delete(TwoFactorRecoveryCodeRecord).where(TwoFactorRecoveryCodeRecord.user_id == user_id)
    )
    for code in codes:
        normalized = totp.recovery_code(code)
        assert normalized is not None
        session.add(
            TwoFactorRecoveryCodeRecord(
                code_hash=totp.hash_recovery_code(normalized), user_id=user_id, created_at=now
            )
        )
    return codes


@dataclass(frozen=True)
class TurnedOn:
    """Two-factor sign-in turned on: the recovery codes, shown once, and how many other
    devices were signed out."""

    recovery_codes: list[str]
    signed_out: int


async def turn_on(
    session: AsyncSession, user_id: str, code: str, sign_out_others: bool, keep_key: str | None
) -> TurnedOn | None:
    """Turn two-factor sign-in on once ``code`` comes from the secret being set up, make
    recovery codes, and, with ``sign_out_others``, revoke every other sign-in key (not
    ``keep_key``, this device's, nor keys made for scripts). ``None`` for a wrong code.

    Raises:
        NoSetupError: When no setup was started, or it is already on.
        TooManyCodesError: When the account has been tried with too many wrong codes.
    """
    record = await _account(session, user_id)
    if record.totp_pending_secret is None or record.totp_secret is not None:
        raise NoSetupError("Start setting up two-factor sign-in first.")
    if await check_code(session, user_id, code, pending=True) is None:
        return None
    record = await _account(session, user_id)
    await session.refresh(record)
    if record.totp_pending_secret is None:
        raise NoSetupError("Start setting up two-factor sign-in first.")
    record.totp_secret = record.totp_pending_secret
    record.totp_pending_secret = None
    record.two_factor_enabled_at = datetime.now(timezone.utc)
    codes = await _new_recovery_codes(session, user_id)
    signed_out = 0
    if sign_out_others:
        signed_out = await _sign_out_others(session, user_id, keep_key)
    await session.commit()
    return TurnedOn(recovery_codes=codes, signed_out=signed_out)


async def _sign_out_others(
    session: AsyncSession, user_id: str, keep_key: str | None, *, scripts_too: bool = False
) -> int:
    """Revoke the account's working sign-in keys but ``keep_key``; keys for scripts stay
    unless ``scripts_too``."""
    conditions = [ApiKeyRecord.user_id == user_id, ApiKeyRecord.revoked_at.is_(None)]
    if not scripts_too:
        conditions.append(ApiKeyRecord.signed_in_with.is_not(None))
    if keep_key is not None:
        conditions.append(ApiKeyRecord.key_hash != hash_api_key(keep_key))
    revoked = await session.execute(
        update(ApiKeyRecord).where(*conditions).values(revoked_at=datetime.now(timezone.utc))
    )
    return int(revoked.rowcount)  # type: ignore[attr-defined]


async def replace_recovery_codes(session: AsyncSession, user_id: str) -> list[str]:
    """New recovery codes for an account with two-factor sign-in, the old ones no longer
    working. The caller has checked a code first."""
    codes = await _new_recovery_codes(session, user_id)
    await session.commit()
    return codes


async def turn_off(session: AsyncSession, user_id: str) -> None:
    """Turn two-factor sign-in off, forgetting the secret, the recovery codes, and any
    sign-in waiting for a code. The caller has checked a code first."""
    record = await _account(session, user_id)
    record.totp_secret = None
    record.totp_pending_secret = None
    record.two_factor_enabled_at = None
    record.totp_last_step = None
    for table in (TwoFactorRecoveryCodeRecord, TwoFactorChallengeRecord):
        await session.execute(delete(table).where(table.user_id == user_id))
    await _drop_recoveries(session, user_id)
    await session.commit()


RECOVERY_WAIT: timedelta = timedelta(hours=24)
"""How long after it is asked for an emailed recovery link starts working."""
RECOVERY_LINK_DAYS: int = 7
"""How long after it starts working a recovery link keeps working."""


@dataclass(frozen=True)
class RecoveryStarted:
    """A recovery by email just asked for: its two links' tokens and when it works."""

    token: str
    cancel_token: str
    ready_at: datetime


async def start_recovery(session: AsyncSession, user_id: str) -> RecoveryStarted:
    """Start turning the account's two-factor sign-in off by email, replacing any earlier
    request, which keeps its time: asking again never makes the wait longer, nor shorter.
    Every cancel link emailed for the request keeps working, so asking again cannot
    disarm one the owner already has. Expired requests and links, anyone's, are deleted
    on the way."""
    now = datetime.now(timezone.utc)
    for table in (TwoFactorRecoveryRecord, TwoFactorRecoveryCancelRecord):
        await session.execute(delete(table).where(table.expires_at <= now))
    earlier = await session.scalar(
        select(TwoFactorRecoveryRecord.ready_at).where(TwoFactorRecoveryRecord.user_id == user_id)
    )
    ready_at = now + RECOVERY_WAIT if earlier is None else as_utc(earlier)
    await session.execute(
        delete(TwoFactorRecoveryRecord).where(TwoFactorRecoveryRecord.user_id == user_id)
    )
    token, cancel = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    session.add(
        TwoFactorRecoveryRecord(
            token_hash=hash_api_key(token),
            cancel_hash=hash_api_key(cancel),
            user_id=user_id,
            created_at=now,
            ready_at=ready_at,
            expires_at=ready_at + timedelta(days=RECOVERY_LINK_DAYS),
        )
    )
    session.add(
        TwoFactorRecoveryCancelRecord(
            cancel_hash=hash_api_key(cancel),
            user_id=user_id,
            expires_at=ready_at + timedelta(days=RECOVERY_LINK_DAYS),
        )
    )
    await session.commit()
    return RecoveryStarted(token=token, cancel_token=cancel, ready_at=ready_at)


async def pending_recovery(session: AsyncSession, user_id: str) -> datetime | None:
    """When the account's recovery by email in progress starts working, if one is."""
    ready = await session.scalar(
        select(TwoFactorRecoveryRecord.ready_at).where(
            TwoFactorRecoveryRecord.user_id == user_id,
            TwoFactorRecoveryRecord.expires_at > datetime.now(timezone.utc),
        )
    )
    return None if ready is None else as_utc(ready)


@dataclass(frozen=True)
class RecoveryOutcome:
    """What using a recovery link did: ``done``, ``early`` (with when it works), or
    ``unknown`` (used, canceled, expired, or never made)."""

    result: Literal["done", "early", "unknown"]
    user_id: str | None = None
    ready_at: datetime | None = None
    signed_out: int = 0


async def finish_recovery(session: AsyncSession, token: str) -> RecoveryOutcome:
    """Turn two-factor sign-in off with a recovery link whose day has passed, and revoke
    every key to the account, scripts' too, since whoever lost the second factor may
    also have lost control of a key."""
    record = await session.get(TwoFactorRecoveryRecord, hash_api_key(token))
    now = datetime.now(timezone.utc)
    if record is None or as_utc(record.expires_at) <= now:
        return RecoveryOutcome("unknown")
    if as_utc(record.ready_at) > now:
        return RecoveryOutcome("early", ready_at=as_utc(record.ready_at))
    user_id = record.user_id
    taken = await session.execute(
        delete(TwoFactorRecoveryRecord).where(
            TwoFactorRecoveryRecord.token_hash == record.token_hash
        )
    )
    if not taken.rowcount:  # type: ignore[attr-defined]
        await session.rollback()
        return RecoveryOutcome("unknown")
    signed_out = await _sign_out_others(session, user_id, None, scripts_too=True)
    await session.commit()
    await turn_off(session, user_id)
    return RecoveryOutcome("done", user_id=user_id, signed_out=signed_out)


async def cancel_recovery(
    session: AsyncSession, *, cancel_token: str | None = None, user_id: str | None = None
) -> str | None:
    """Cancel a recovery by email, by any cancel link emailed for it or for a signed-in
    account; returns the account's id when one was canceled."""
    owner: str | None = user_id
    if cancel_token is not None:
        cancel_hash = hash_api_key(cancel_token)
        owner = await session.scalar(
            select(TwoFactorRecoveryCancelRecord.user_id).where(
                TwoFactorRecoveryCancelRecord.cancel_hash == cancel_hash
            )
        )
        if owner is None:
            # A link sent before cancel links had their own table.
            owner = await session.scalar(
                select(TwoFactorRecoveryRecord.user_id).where(
                    TwoFactorRecoveryRecord.cancel_hash == cancel_hash
                )
            )
    if owner is None:
        return None
    canceled = await session.execute(
        delete(TwoFactorRecoveryRecord).where(TwoFactorRecoveryRecord.user_id == owner)
    )
    await session.execute(
        delete(TwoFactorRecoveryCancelRecord).where(TwoFactorRecoveryCancelRecord.user_id == owner)
    )
    await session.commit()
    return owner if canceled.rowcount else None  # type: ignore[attr-defined]


async def peek_challenge(session: AsyncSession, token: str) -> str | None:
    """The account a waiting sign-in belongs to, without counting a try; ``None`` when
    it is unknown or expired, or when it came from an emailed password link or from a
    GitHub or Google identity not yet linked to the account, since the mailbox alone
    (which such a provider verified) must never be enough to turn two-factor sign-in off."""
    record = await session.get(TwoFactorChallengeRecord, hash_api_key(token))
    if record is None or as_utc(record.expires_at) <= datetime.now(timezone.utc):
        return None
    if record.from_email_link or record.pending_identity_subject is not None:
        return None
    return record.user_id


async def new_challenge(
    session: AsyncSession,
    user_id: str,
    signed_in_with: str,
    key_name: str,
    destination: str,
    app_challenge: str | None = None,
    pending_password_hash: str | None = None,
    pending_identity: str | None = None,
    pending_sign_out: bool = False,
) -> str:
    """Keep a sign-in that passed its first step until its code comes, and return the
    token it is finished with. Expired ones, anyone's, are deleted on the way.

    ``pending_password_hash`` is a new password from an emailed link, set, with
    ``pending_sign_out``, along with signing out everywhere, and ``pending_identity`` the
    provider's ID of an identity new to the account, each only once the code is accepted."""
    now = datetime.now(timezone.utc)
    await session.execute(
        delete(TwoFactorChallengeRecord).where(TwoFactorChallengeRecord.expires_at <= now)
    )
    token = secrets.token_urlsafe(32)
    session.add(
        TwoFactorChallengeRecord(
            token_hash=hash_api_key(token),
            user_id=user_id,
            signed_in_with=signed_in_with,
            key_name=key_name[:100],
            app_challenge=app_challenge,
            destination=destination,
            from_email_link=pending_password_hash is not None or None,
            pending_password_hash=pending_password_hash,
            pending_sign_out=pending_sign_out or None,
            pending_identity_subject=pending_identity,
            attempts=0,
            created_at=now,
            expires_at=now + timedelta(minutes=CHALLENGE_MINUTES),
        )
    )
    await session.commit()
    return token


@dataclass(frozen=True)
class Challenge:
    """A sign-in waiting for its code."""

    token_hash: str
    user_id: str
    signed_in_with: str
    key_name: str
    app_challenge: str | None
    destination: str
    pending_password_hash: str | None = None
    pending_identity: str | None = None
    pending_sign_out: bool = False


async def open_challenge(session: AsyncSession, token: str) -> Challenge | None:
    """The waiting sign-in ``token`` stands for, counting one more code tried on it;
    ``None`` when it is unknown, expired, or has had its tries (it is deleted then)."""
    token_hash = hash_api_key(token)
    record = await session.get(TwoFactorChallengeRecord, token_hash)
    if record is None or as_utc(record.expires_at) <= datetime.now(timezone.utc):
        return None
    counted = await session.execute(
        update(TwoFactorChallengeRecord)
        .where(
            TwoFactorChallengeRecord.token_hash == token_hash,
            TwoFactorChallengeRecord.attempts < ATTEMPTS_PER_CHALLENGE,
        )
        .values(attempts=TwoFactorChallengeRecord.attempts + 1)
    )
    if not counted.rowcount:  # type: ignore[attr-defined]
        await session.execute(
            delete(TwoFactorChallengeRecord).where(
                TwoFactorChallengeRecord.token_hash == token_hash
            )
        )
        await session.commit()
        return None
    await session.commit()
    return Challenge(
        token_hash=token_hash,
        user_id=record.user_id,
        signed_in_with=record.signed_in_with,
        key_name=record.key_name,
        app_challenge=record.app_challenge,
        destination=record.destination,
        pending_password_hash=record.pending_password_hash,
        pending_identity=record.pending_identity_subject,
        pending_sign_out=bool(record.pending_sign_out),
    )


async def finish_challenge(session: AsyncSession, challenge: Challenge) -> bool:
    """Use up a waiting sign-in whose code was accepted; ``False`` if another request
    already did, so one sign-in issues one key."""
    taken = await session.execute(
        delete(TwoFactorChallengeRecord).where(
            TwoFactorChallengeRecord.token_hash == challenge.token_hash
        )
    )
    await session.commit()
    return bool(taken.rowcount)  # type: ignore[attr-defined]
