"""Storage of accounts, their API keys, and AI limits.

Provider keys are not stored: browsers keep them and send them with each request.
"""

import base64
import hashlib
import hmac
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.identity import normalize_email
from app.core.security import API_KEY_DISPLAY_LENGTH, generate_api_key, hash_api_key
from app.db.tables import (
    AnalysisRecord,
    AppSignInRecord,
    ApiKeyRecord,
    AssistantRequestRecord,
    BacktestRecord,
    BillingAccountRecord,
    BillingEntryRecord,
    CheckCredentialsRecord,
    EmailLinkRecord,
    HoldingRecord,
    IdentityRecord,
    NightlyRefreshRecord,
    PicksCheckPromptRecord,
    PicksCheckRecord,
    PicksCheckSettingsRecord,
    PicksRecord,
    RefreshProgressRecord,
    ScheduledPicksRecord,
    BackgroundPicksRecord,
    StagedMetricRecord,
    PortfolioAnalysisRecord,
    SavedStateRecord,
    PortfolioRecord,
    SimulationRecord,
    StoredHistoryRecord,
    TwoFactorChallengeRecord,
    TwoFactorFailureRecord,
    TwoFactorRecoveryCancelRecord,
    TwoFactorRecoveryCodeRecord,
    TwoFactorRecoveryRecord,
    UserRecord,
    UserScreenerRunRecord,
    UserScreenerStockRecord,
    as_utc,
)
from app.models.account import AiLimits, AiUsage, ApiKeyInfo, NewApiKey

LAST_USED_RESOLUTION: timedelta = timedelta(minutes=1)
"""How stale a key's ``last_used_at`` may get, so busy keys are not written every request."""


class EmailTakenError(ValueError):
    """Raised when an account already uses the email address."""


@dataclass(frozen=True)
class User:
    """An authenticated account."""

    id: str
    email: str
    created_at: datetime
    limits: AiLimits
    own_restricted_sources: bool = False

    @property
    def is_admin(self) -> bool:
        """Whether this is the account ``ADMIN_EMAIL`` names; none is when it is unset."""
        admin = get_settings().admin_email
        return admin is not None and self.email == admin


def _user(record: UserRecord) -> User:
    return User(
        id=record.id,
        email=record.email,
        created_at=as_utc(record.created_at),
        limits=AiLimits(
            ai_requests_per_hour=record.ai_requests_per_hour,
            ai_requests_per_day=record.ai_requests_per_day,
        ),
        own_restricted_sources=bool(record.own_restricted_sources),
    )


def _key_info(record: ApiKeyRecord) -> ApiKeyInfo:
    return ApiKeyInfo(
        id=UUID(record.id),
        name=record.name,
        prefix=record.prefix,
        created_at=as_utc(record.created_at),
        last_used_at=None if record.last_used_at is None else as_utc(record.last_used_at),
        revoked_at=None if record.revoked_at is None else as_utc(record.revoked_at),
        expires_at=None if record.expires_at is None else as_utc(record.expires_at),
        device=record.device,
        app_version=record.app_version,
    )


def _expired(record: ApiKeyRecord, now: datetime) -> bool:
    """Whether ``record`` has passed its expiry, if it has one."""
    return record.expires_at is not None and as_utc(record.expires_at) <= now


async def create_user(session: AsyncSession, email: str) -> User:
    """Create an account for ``email``.

    Raises:
        EmailTakenError: If an account already uses ``email``.
    """
    email = normalize_email(email)
    if await session.scalar(select(UserRecord.id).where(UserRecord.email == email)):
        raise EmailTakenError(f"An account already uses {email}.")
    record = UserRecord(id=str(uuid4()), email=email, created_at=datetime.now(timezone.utc))
    session.add(record)
    await session.commit()
    return _user(record)


async def find_user_by_email(session: AsyncSession, email: str) -> User | None:
    """The account using ``email``, if any."""
    record = await session.scalar(
        select(UserRecord).where(UserRecord.email == normalize_email(email))
    )
    return None if record is None else _user(record)


async def get_user(session: AsyncSession, user_id: str) -> User | None:
    """The account with ``user_id``, if any."""
    record = await session.get(UserRecord, user_id)
    return None if record is None else _user(record)


async def create_api_key(
    session: AsyncSession,
    user_id: str,
    name: str,
    signed_in_with: str | None = None,
    expires_after: timedelta | None = None,
    device: str | None = None,
    signed_in_at: datetime | None = None,
) -> NewApiKey:
    """Issue an API key for the account; the key is returned this once and stored hashed.

    ``signed_in_with`` names the provider of a sign-in the key is issued for, which marks
    it as one that signing out revokes; the account's earlier sign-in keys that have
    been revoked or have expired are deleted then, so signing in often does not pile
    them up. ``expires_after`` limits how long the key works. ``device`` names the kind
    of device the sign-in came from (:func:`app.core.devices.device_label`). A sign-in
    key records ``signed_in_at``, now unless a renewal passes on the old key's.
    """
    now = datetime.now(timezone.utc)
    if signed_in_with is not None:
        await session.execute(
            delete(ApiKeyRecord).where(
                ApiKeyRecord.user_id == user_id,
                ApiKeyRecord.signed_in_with.is_not(None),
                or_(ApiKeyRecord.revoked_at.is_not(None), ApiKeyRecord.expires_at <= now),
            )
            # A key a renewal loaded may be among them; SQLite's times would not compare in
            # Python, and the database alone decides.
            .execution_options(synchronize_session=False)
        )
    key = generate_api_key()
    record = ApiKeyRecord(
        id=str(uuid4()),
        user_id=user_id,
        name=name,
        prefix=key[:API_KEY_DISPLAY_LENGTH],
        key_hash=hash_api_key(key),
        created_at=now,
        signed_in_with=signed_in_with,
        expires_at=None if expires_after is None else now + expires_after,
        device=None if device is None else device[:80],
        signed_in_at=None if signed_in_with is None else (signed_in_at or now),
    )
    session.add(record)
    await session.commit()
    return NewApiKey(**_key_info(record).model_dump(), key=key)


async def user_for_identity(session: AsyncSession, provider: str, subject: str, email: str) -> User:
    """The account a GitHub or Google identity signs in to, made on its first sign-in.

    A known identity keeps its account, and its email is brought up to date. A new one
    joins the account that already uses its email, which the provider has verified, so
    the same person can sign in either way; failing that, a new account is made.
    """
    email = normalize_email(email)
    identity = await session.scalar(
        select(IdentityRecord).where(
            IdentityRecord.provider == provider, IdentityRecord.subject == subject
        )
    )
    if identity is not None:
        identity.email = email
        await session.commit()
        user = await get_user(session, identity.user_id)
        assert user is not None, "an identity's account is deleted with it"
        return user
    user = await find_user_by_email(session, email) or await create_user(session, email)
    await link_identity(session, user.id, provider, subject, email)
    return user


async def identity_removed(session: AsyncSession, provider: str, subject: str) -> bool:
    """Whether a GitHub or Google identity was removed from its account by the account's
    owner, and so may not sign in."""
    found = await session.scalar(
        select(IdentityRecord.id).where(
            IdentityRecord.provider == provider,
            IdentityRecord.subject == subject,
            IdentityRecord.removed_at.is_not(None),
        )
    )
    return found is not None


async def linked_identities(session: AsyncSession, user_id: str) -> list[IdentityRecord]:
    """The GitHub and Google identities of an account, removed ones too, oldest first."""
    found = await session.scalars(
        select(IdentityRecord)
        .where(IdentityRecord.user_id == user_id)
        .order_by(IdentityRecord.created_at, IdentityRecord.id)
    )
    return list(found)


async def find_identity(
    session: AsyncSession, user_id: str, identity_id: str
) -> IdentityRecord | None:
    """One of the account's own identities, by its ID."""
    record: IdentityRecord | None = await session.scalar(
        select(IdentityRecord).where(
            IdentityRecord.id == identity_id, IdentityRecord.user_id == user_id
        )
    )
    return record


async def remove_identity(
    session: AsyncSession,
    user_id: str,
    identity_id: str,
    other_way: Callable[[], Awaitable[bool]],
) -> bool:
    """Stop one of the account's identities from signing in, and sign out what signed in
    with its provider: every such key, and every such sign-in under way. ``False``, and no
    change, when ``other_way`` says the account could then not be signed in to.

    The account's row is locked first, so removing two identities at once cannot leave
    none.
    """
    await session.execute(select(UserRecord.id).where(UserRecord.id == user_id).with_for_update())
    record = await find_identity(session, user_id, identity_id)
    if record is None or not await other_way():
        await session.rollback()
        return False
    now, provider = datetime.now(timezone.utc), record.provider
    record.removed_at = now
    await session.execute(
        update(ApiKeyRecord)
        .where(
            ApiKeyRecord.user_id == user_id,
            ApiKeyRecord.signed_in_with == provider,
            ApiKeyRecord.revoked_at.is_(None),
        )
        .values(revoked_at=now)
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        delete(AppSignInRecord).where(
            AppSignInRecord.user_id == user_id, AppSignInRecord.provider == provider
        )
    )
    await session.execute(
        delete(TwoFactorChallengeRecord).where(
            TwoFactorChallengeRecord.user_id == user_id,
            TwoFactorChallengeRecord.signed_in_with == provider,
        )
    )
    await session.commit()
    return True


async def allow_identity(session: AsyncSession, user_id: str, identity_id: str) -> None:
    """Let one of the account's removed identities sign in again."""
    await session.execute(
        update(IdentityRecord)
        .where(IdentityRecord.id == identity_id, IdentityRecord.user_id == user_id)
        .values(removed_at=None)
    )
    await session.commit()


async def has_identity(session: AsyncSession, provider: str, subject: str) -> bool:
    """Whether a GitHub or Google identity is already linked to an account."""
    found = await session.scalar(
        select(IdentityRecord.id).where(
            IdentityRecord.provider == provider, IdentityRecord.subject == subject
        )
    )
    return found is not None


async def link_identity(
    session: AsyncSession, user_id: str, provider: str, subject: str, email: str
) -> bool:
    """Let a GitHub or Google identity sign in to ``user_id``'s account from now on, and
    return whether it was added now. One linked already, as by another sign-in finished
    at the same moment, stays as it is."""
    session.add(
        IdentityRecord(
            id=str(uuid4()),
            user_id=user_id,
            provider=provider,
            subject=subject,
            email=normalize_email(email),
            created_at=datetime.now(timezone.utc),
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return False
    return True


APP_SIGN_IN_SECONDS: int = 5 * 60
"""How long the native app has to collect a sign-in finished in the system browser."""


@dataclass(frozen=True)
class AppSignIn:
    """A sign-in the native app collected: whose it is, how it was made, where to go."""

    user_id: str
    provider: str
    destination: str


def _challenge_for(verifier: str) -> str:
    """The PKCE S256 challenge for ``verifier``, as the app computes it."""
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


async def hold_app_sign_in(
    session: AsyncSession, user_id: str, provider: str, challenge: str, destination: str
) -> str:
    """Keep a sign-in finished for the native app until it collects it, and return the
    one-time code it collects it with. Expired sign-ins nobody collected are deleted."""
    now = datetime.now(timezone.utc)
    await session.execute(delete(AppSignInRecord).where(AppSignInRecord.expires_at <= now))
    code = secrets.token_urlsafe(32)
    session.add(
        AppSignInRecord(
            code_hash=hash_api_key(code),
            user_id=user_id,
            provider=provider,
            challenge=challenge,
            destination=destination,
            expires_at=now + timedelta(seconds=APP_SIGN_IN_SECONDS),
        )
    )
    await session.commit()
    return code


async def collect_app_sign_in(session: AsyncSession, code: str, verifier: str) -> AppSignIn | None:
    """The sign-in ``code`` stands for, if ``verifier`` matches the challenge it started
    with and it has not expired; ``None`` otherwise.

    A code is used up by the first attempt, right or wrong, so it cannot be guessed at.
    """
    record = await session.get(AppSignInRecord, hash_api_key(code))
    if record is None:
        return None
    # One statement takes the code, so two requests sent with it at once cannot both.
    taken = await session.execute(
        delete(AppSignInRecord).where(AppSignInRecord.code_hash == record.code_hash)
    )
    await session.commit()
    if not taken.rowcount:  # type: ignore[attr-defined]
        return None
    fresh = as_utc(record.expires_at) > datetime.now(timezone.utc)
    if not fresh or not hmac.compare_digest(record.challenge, _challenge_for(verifier)):
        return None
    return AppSignIn(
        user_id=record.user_id, provider=record.provider, destination=record.destination
    )


async def revoke_signed_in_key(session: AsyncSession, key: str) -> bool:
    """Revoke ``key`` if a sign-in issued it, as signing out does, with every other key
    the same sign-in still holds: the keys renewals traded it for, which keep the device
    and the time it signed in. Two tabs renewing the same key at once each get a new one,
    and a renewal still on its way when the person signs out returns one the browser never
    keeps, so those are signed out too, not left listed in Settings for 30 days. Keys made
    for scripts are left alone. Returns whether a key was revoked."""
    record = await session.scalar(
        select(ApiKeyRecord).where(
            ApiKeyRecord.key_hash == hash_api_key(key),
            ApiKeyRecord.signed_in_with.is_not(None),
        )
    )
    if record is None:
        return False
    same_sign_in = ApiKeyRecord.id == record.id
    if record.signed_in_at is not None:
        same_sign_in = or_(
            same_sign_in,
            and_(
                ApiKeyRecord.signed_in_at == record.signed_in_at,
                (
                    ApiKeyRecord.device.is_(None)
                    if record.device is None
                    else ApiKeyRecord.device == record.device
                ),
            ),
        )
    revoked = await session.execute(
        update(ApiKeyRecord)
        .where(
            ApiKeyRecord.user_id == record.user_id,
            ApiKeyRecord.signed_in_with.is_not(None),
            ApiKeyRecord.revoked_at.is_(None),
            same_sign_in,
        )
        .values(revoked_at=datetime.now(timezone.utc))
        # Nothing loaded needs updating, and SQLite's times would not compare in Python.
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return bool(revoked.rowcount)  # type: ignore[attr-defined]


RENEW_AFTER: timedelta = timedelta(days=1)
"""How old a sign-in key must be before it is renewed, so a renewal happens at most daily."""
RENEWED_KEY_GRACE: timedelta = timedelta(minutes=5)
"""How long a renewed key keeps working, for requests already on their way with it."""


async def renew_signed_in_key(
    session: AsyncSession, key: str, lifetime: timedelta
) -> NewApiKey | None:
    """A new key, good for ``lifetime``, in place of ``key`` if a sign-in issued it more
    than a day ago and it still works; ``None`` otherwise (keys for scripts included).

    The old key stops working a few minutes later rather than at once, so requests sent
    with it just before the swap still succeed.
    """
    record = await session.scalar(
        select(ApiKeyRecord).where(
            ApiKeyRecord.key_hash == hash_api_key(key),
            ApiKeyRecord.revoked_at.is_(None),
            ApiKeyRecord.signed_in_with.is_not(None),
        )
    )
    now = datetime.now(timezone.utc)
    if record is None or _expired(record, now) or now - as_utc(record.created_at) < RENEW_AFTER:
        return None
    grace = now + RENEWED_KEY_GRACE
    if record.expires_at is None or as_utc(record.expires_at) > grace:
        record.expires_at = grace
    return await create_api_key(
        session,
        record.user_id,
        record.name,
        signed_in_with=record.signed_in_with,
        expires_after=lifetime,
        # A renewed key is the same device's sign-in, made when that one was.
        device=record.device,
        signed_in_at=as_utc(record.signed_in_at or record.created_at),
    )


async def is_script_key(session: AsyncSession, key: str) -> bool:
    """Whether ``key`` was made for a script rather than issued by signing in."""
    found = await session.scalar(
        select(ApiKeyRecord.id).where(
            ApiKeyRecord.key_hash == hash_api_key(key), ApiKeyRecord.signed_in_with.is_(None)
        )
    )
    return found is not None


async def signed_in_recently(session: AsyncSession, key: str | None, within: timedelta) -> bool:
    """Whether ``key`` is a sign-in key whose device signed in within ``within``, so a
    sensitive change is made by someone who just proved who they are, not by whoever
    holds an old key."""
    if key is None:
        return False
    record = await session.scalar(
        select(ApiKeyRecord).where(
            ApiKeyRecord.key_hash == hash_api_key(key),
            ApiKeyRecord.revoked_at.is_(None),
            ApiKeyRecord.signed_in_with.is_not(None),
        )
    )
    if record is None or record.signed_in_at is None:
        return False
    return datetime.now(timezone.utc) - as_utc(record.signed_in_at) <= within


async def authenticate(
    session: AsyncSession, key: str, app_version: str | None = None
) -> User | None:
    """The account an API key belongs to, or ``None`` for unknown, revoked, and expired keys.

    ``app_version``, the native app's version when the request came from one, is recorded
    on the key when it changes, so Settings can show which version each device runs."""
    record = await session.scalar(
        select(ApiKeyRecord).where(
            ApiKeyRecord.key_hash == hash_api_key(key), ApiKeyRecord.revoked_at.is_(None)
        )
    )
    now = datetime.now(timezone.utc)
    if record is None or _expired(record, now):
        return None
    changed = False
    if record.last_used_at is None or now - as_utc(record.last_used_at) > LAST_USED_RESOLUTION:
        record.last_used_at = now
        changed = True
    if app_version is not None and record.app_version != app_version:
        record.app_version = app_version
        changed = True
    if changed:
        await session.commit()
    return await get_user(session, record.user_id)


async def list_api_keys(session: AsyncSession, user_id: str) -> list[ApiKeyInfo]:
    """The account's API keys, oldest first, revoked ones included."""
    records = await session.scalars(
        select(ApiKeyRecord)
        .where(ApiKeyRecord.user_id == user_id)
        .order_by(ApiKeyRecord.created_at, ApiKeyRecord.id)
    )
    return [_key_info(record) for record in records]


async def is_own_key(session: AsyncSession, key: str | None, key_id: UUID) -> bool:
    """Whether ``key_id`` names ``key`` itself."""
    if key is None:
        return False
    found = await session.scalar(
        select(ApiKeyRecord.id).where(ApiKeyRecord.key_hash == hash_api_key(key))
    )
    return found == str(key_id)


async def revoke_api_key(session: AsyncSession, user_id: str, key_id: UUID) -> bool:
    """Revoke one of the account's keys; return whether it had such a key."""
    record = await session.get(ApiKeyRecord, str(key_id))
    if record is None or record.user_id != user_id:
        return False
    if record.revoked_at is None:
        record.revoked_at = datetime.now(timezone.utc)
        await session.commit()
    return True


async def update_limits(session: AsyncSession, user_id: str, limits: AiLimits) -> User:
    """Replace the account's AI request limits."""
    record = await session.get(UserRecord, user_id)
    assert record is not None
    record.ai_requests_per_hour = limits.ai_requests_per_hour
    record.ai_requests_per_day = limits.ai_requests_per_day
    await session.commit()
    return _user(record)


async def update_own_restricted_sources(session: AsyncSession, user_id: str, enabled: bool) -> User:
    """Turn the account's own use of data sources not cleared for a paid product on or off;
    it applies only to the admin."""
    record = await session.get(UserRecord, user_id)
    assert record is not None
    record.own_restricted_sources = enabled
    await session.commit()
    return _user(record)


async def ai_usage(session: AsyncSession, user_id: str) -> AiUsage:
    """New AI requests made for the account in the last hour and day: stock analyses,
    portfolio reviews, lists of Claude's Picks, Claude checks of them, and coding assistant
    answers."""
    now = datetime.now(timezone.utc)

    async def since(window: timedelta) -> int:
        total = 0
        for table in (
            AnalysisRecord,
            PortfolioAnalysisRecord,
            PicksRecord,
            AssistantRequestRecord,
        ):
            count = await session.scalar(
                select(func.count())
                .select_from(table)
                .where(table.user_id == user_id, table.created_at >= now - window)
            )
            total += count or 0
        # Claude checks of picks runs count too; automatic checks use no AI.
        checks = await session.scalar(
            select(func.count())
            .select_from(PicksCheckRecord)
            .where(
                PicksCheckRecord.user_id == user_id,
                PicksCheckRecord.kind == "claude",
                PicksCheckRecord.created_at >= now - window,
            )
        )
        return total + (checks or 0)

    return AiUsage(
        last_hour=await since(timedelta(hours=1)), last_day=await since(timedelta(days=1))
    )


async def claim_unowned(session: AsyncSession, user_id: str) -> dict[str, int]:
    """Give the account every stored result that has no owner; return counts per table."""
    claimed: dict[str, int] = {}
    for table in (BacktestRecord, AnalysisRecord, SimulationRecord):
        result = await session.execute(
            update(table).where(table.user_id.is_(None)).values(user_id=user_id)
        )
        claimed[table.__tablename__] = int(result.rowcount)  # type: ignore[attr-defined]
    await session.commit()
    return claimed


async def delete_user(session: AsyncSession, user_id: str) -> bool:
    """Delete the account and everything it holds; return whether it existed.

    Its API keys, sign-ins waiting for the native app, sign-in identities, portfolios and
    their holdings, stored backtests, analyses, portfolio reviews, Claude's Picks, and
    simulations, the checks on its picks (and the keys stored for them), what it entered
    in the app (its saved state), its
    count of assistant answers, and its nightly screener refresh, with the encrypted keys
    it stored, its runs (with the progress and staged metrics of one in progress), and its
    own screened universe, the price history kept for it, its
    billing records, and its two-factor recovery codes, waiting sign-ins, recoveries
    by email, and wrong codes tried go with it. Rows are deleted
    explicitly rather than left to the foreign keys' cascades, which SQLite does not
    enforce by default.
    """
    record = await session.get(UserRecord, user_id)
    if record is None:
        return False
    for table in (
        ApiKeyRecord,
        AppSignInRecord,
        IdentityRecord,
        HoldingRecord,
        PortfolioRecord,
        BacktestRecord,
        AnalysisRecord,
        PortfolioAnalysisRecord,
        PicksCheckRecord,
        PicksCheckPromptRecord,
        PicksCheckSettingsRecord,
        PicksRecord,
        SavedStateRecord,
        AssistantRequestRecord,
        SimulationRecord,
        NightlyRefreshRecord,
        ScheduledPicksRecord,
        BackgroundPicksRecord,
        CheckCredentialsRecord,
        StagedMetricRecord,
        RefreshProgressRecord,
        UserScreenerRunRecord,
        UserScreenerStockRecord,
        StoredHistoryRecord,
        BillingEntryRecord,
        BillingAccountRecord,
        TwoFactorChallengeRecord,
        TwoFactorFailureRecord,
        TwoFactorRecoveryCodeRecord,
        TwoFactorRecoveryRecord,
        TwoFactorRecoveryCancelRecord,
    ):
        await session.execute(delete(table).where(table.user_id == user_id))
    await session.execute(delete(EmailLinkRecord).where(EmailLinkRecord.email == record.email))
    await session.delete(record)
    await session.commit()
    return True
