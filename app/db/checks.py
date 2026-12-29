"""Storage of checks on lists of Claude's Picks: each run's automatic-check setting, the
checks themselves, and the market data keys automatic checks run on.

Automatic checks run each trading evening with no browser open, so they need stored keys.
They use the keys the nightly refresh already stores, else those scheduled picks store
(their market data keys only, never the Anthropic key), else keys stored for checks alone
(``check_credentials``) with the person's consent, deleted once no run has automatic
checks on (:func:`drop_unneeded_keys`) or with the account.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from uuid import UUID, uuid4

from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.credentials import ProviderKeys
from app.core.security import decrypt_secret, encrypt_secret
from app.db.picks import forget_outcome
from app.db.tables import (
    CheckCredentialsRecord,
    NightlyRefreshRecord,
    PicksCheckPromptRecord,
    PicksCheckRecord,
    PicksCheckSettingsRecord,
    ScheduledPicksRecord,
    as_utc,
)
from app.models.checks import (
    CheckAdvice,
    CheckBuy,
    CheckContext,
    CheckFlag,
    CheckKeys,
    CheckKind,
    KeySource,
    PicksCheck,
)
from app.models.nightly import STORED_PROVIDERS
from app.version import __version__

PRICE_PROVIDERS: frozenset[str] = frozenset({"tiingo", "fmp", "eodhd", "alpha_vantage", "finnhub"})
"""The keys that give a US stock's daily bars (``fetcher.PROVIDER_ORDER``), for stops and
targets."""


class RunEndedError(ValueError):
    """Raised when switching a run's automatic checks on after its holding period ended."""


def _plain(credentials: str) -> dict[str, str]:
    """The market data keys in stored ``credentials``, decrypted; never an Anthropic key.

    Raises:
        CredentialsUnavailableError: If they cannot be decrypted.
    """
    plain = json.loads(decrypt_secret(credentials).get_secret_value())
    if not isinstance(plain, dict):
        return {}
    return {
        name: value
        for name in STORED_PROVIDERS
        if isinstance(value := plain.get(name), str) and value
    }


def _keys(plain: dict[str, str], user_id: str) -> ProviderKeys:
    def secret(name: str) -> SecretStr | None:
        value = plain.get(name)
        return SecretStr(value) if value else None

    return ProviderKeys(
        finnhub=secret("finnhub"),
        tiingo=secret("tiingo"),
        fmp=secret("fmp"),
        eodhd=secret("eodhd"),
        alpha_vantage=secret("alpha_vantage"),
        user_id=user_id,
    )


@dataclass(frozen=True)
class StoredKeys:
    """The market data keys automatic checks may run on, and where they are stored."""

    source: KeySource | None
    providers: list[str]
    keys: ProviderKeys

    def status(self) -> CheckKeys:
        return CheckKeys(
            stored=bool(self.providers),
            source=self.source,
            providers=self.providers,
            prices=bool(PRICE_PROVIDERS & set(self.providers)),
        )


async def _sources(session: AsyncSession, user_id: str) -> list[tuple[KeySource, str, list[str]]]:
    """Each stored set of keys, in the order checks prefer them: its source, its encrypted
    keys, and which providers it may use."""
    found: list[tuple[KeySource, str, list[str]]] = []
    nightly = await session.get(NightlyRefreshRecord, user_id)
    if nightly is not None:
        found.append(("nightly_refresh", nightly.credentials, list(nightly.providers or [])))
    scheduled = await session.get(ScheduledPicksRecord, user_id)
    if scheduled is not None:
        found.append(("scheduled_picks", scheduled.credentials, list(scheduled.providers or [])))
    own = await session.get(CheckCredentialsRecord, user_id)
    if own is not None:
        found.append(("checks", own.credentials, list(own.providers or [])))
    return found


async def stored_keys(session: AsyncSession, user_id: str, decrypt: bool = True) -> StoredKeys:
    """The keys automatic checks run on for ``user_id``: the first stored set with a market
    data key, decrypted when ``decrypt`` (else only named). A set that cannot be decrypted
    is passed over."""
    for source, credentials, allowed in await _sources(session, user_id):
        named: list[str] = [name for name in STORED_PROVIDERS if name in allowed]
        if not decrypt:
            if named:
                return StoredKeys(source, named, ProviderKeys(user_id=user_id))
            continue
        try:
            plain = _plain(credentials)
        except Exception:  # An unreadable set (a changed encryption key) is passed over.
            continue
        plain = {name: value for name, value in plain.items() if name in allowed}
        if plain:
            return StoredKeys(source, list(plain), _keys(plain, user_id))
    return StoredKeys(None, [], ProviderKeys(user_id=user_id))


async def store_keys(session: AsyncSession, user_id: str, keys: ProviderKeys) -> bool:
    """Store ``keys``' market data keys, encrypted, for automatic checks alone (never the
    Anthropic key); return whether there were any to store.

    Raises:
        CredentialsUnavailableError: If the server has no encryption key.
    """
    plain = {
        name: secret.get_secret_value()
        for name in STORED_PROVIDERS
        if (secret := getattr(keys, name)) is not None
    }
    if not plain:
        return False
    now = datetime.now(timezone.utc)
    record = await session.get(CheckCredentialsRecord, user_id)
    if record is None:
        record = CheckCredentialsRecord(user_id=user_id, created_at=now)
        session.add(record)
    record.credentials = encrypt_secret(json.dumps(plain))
    record.providers = list(plain)
    record.keys_updated_at = now
    await session.commit()
    return True


async def active_runs(session: AsyncSession, user_id: str, today: date) -> int:
    """How many of ``user_id``'s runs have automatic checks on with time left."""
    rows = await session.scalars(
        select(PicksCheckSettingsRecord).where(
            PicksCheckSettingsRecord.user_id == user_id,
            PicksCheckSettingsRecord.automatic.is_(True),
            PicksCheckSettingsRecord.ends_on >= today,
        )
    )
    return len(list(rows))


async def drop_unneeded_keys(session: AsyncSession, user_id: str, today: date) -> bool:
    """Delete the keys stored for checks alone once no run of ``user_id`` has automatic
    checks on with time left; return whether they were deleted."""
    record = await session.get(CheckCredentialsRecord, user_id)
    if record is None or await active_runs(session, user_id, today) > 0:
        return False
    await session.delete(record)
    await session.commit()
    return True


async def settings_of(
    session: AsyncSession, user_id: str, picks_id: UUID
) -> PicksCheckSettingsRecord | None:
    """The automatic-check setting of ``user_id``'s run ``picks_id``, if it ever had one."""
    record = await session.get(PicksCheckSettingsRecord, str(picks_id))
    return None if record is None or record.user_id != user_id else record


async def set_automatic(
    session: AsyncSession,
    user_id: str,
    picks_id: UUID,
    ends_on: date,
    enabled: bool,
    today: date,
) -> PicksCheckSettingsRecord:
    """Switch the run's automatic checks on or off; turning the last one off deletes the
    keys stored for checks alone.

    Raises:
        RunEndedError: If turning them on after the run's last day.
    """
    if enabled and today > ends_on:
        raise RunEndedError("This list’s holding period is over, so there is nothing to check.")
    now = datetime.now(timezone.utc)
    record = await session.get(PicksCheckSettingsRecord, str(picks_id))
    if record is None:
        record = PicksCheckSettingsRecord(
            picks_id=str(picks_id), user_id=user_id, created_at=now, ends_on=ends_on
        )
        session.add(record)
    record.automatic = enabled
    record.ends_on = ends_on
    record.updated_at = now
    await session.commit()
    if not enabled:
        await drop_unneeded_keys(session, user_id, today)
    return record


async def start_for_new_list(
    session: AsyncSession,
    user_id: str,
    picks_id: UUID,
    ends_on: date,
    today: date,
    keys: ProviderKeys | None,
) -> None:
    """Turn automatic checks on for a list just made, storing ``keys``' market data keys
    for them when no keys are stored yet (``None`` when the caller's are stored already,
    as a schedule's are). A list whose period is already over is left off.

    Raises:
        CredentialsUnavailableError: If keys must be stored and the server cannot.
    """
    if today > ends_on:
        return
    if keys is not None and not (await stored_keys(session, user_id, decrypt=False)).providers:
        await store_keys(session, user_id, keys)
    await set_automatic(session, user_id, picks_id, ends_on, True, today)


async def due_settings(session: AsyncSession, day: date) -> list[PicksCheckSettingsRecord]:
    """Every run with automatic checks on that has not yet been checked through ``day``
    (or through its own last day, when that came first)."""
    rows = await session.scalars(
        select(PicksCheckSettingsRecord).where(
            PicksCheckSettingsRecord.automatic.is_(True),
            (PicksCheckSettingsRecord.checked_through.is_(None))
            | (PicksCheckSettingsRecord.checked_through < day),
        )
    )
    return [
        record
        for record in rows
        if record.checked_through is None or record.checked_through < min(day, record.ends_on)
    ]


async def key_holders(session: AsyncSession) -> list[str]:
    """Users holding keys stored for checks alone, to see whether they are still needed."""
    return list(await session.scalars(select(CheckCredentialsRecord.user_id)))


def _check(record: PicksCheckRecord) -> PicksCheck:
    return PicksCheck(
        id=UUID(record.id),
        picks_id=UUID(record.picks_id),
        created_at=as_utc(record.created_at),
        market_day=record.market_day,
        kind="claude" if record.kind == "claude" else "automatic",
        model=record.model,
        effort=record.effort,
        flags=[CheckFlag.model_validate(flag) for flag in record.flags or []],
        advice=[CheckAdvice.model_validate(item) for item in record.advice or []],
        buys=[CheckBuy.model_validate(item) for item in record.buys or []],
        summary=record.summary,
        next_picks_note=record.next_picks_note,
        notice=record.notice,
        seen=record.seen_at is not None,
        app_version=record.app_version,
    )


async def save_check(
    session: AsyncSession,
    user_id: str,
    picks_id: str,
    market_day: date,
    kind: CheckKind,
    flags: list[CheckFlag],
    summary: str | None = None,
    notice: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    advice: list[CheckAdvice] | None = None,
    buys: list[CheckBuy] | None = None,
    next_picks_note: str | None = None,
) -> PicksCheck:
    """Store a check of the run ``picks_id``; return it."""
    record = PicksCheckRecord(
        id=str(uuid4()),
        picks_id=picks_id,
        user_id=user_id,
        created_at=datetime.now(timezone.utc),
        market_day=market_day,
        kind=kind,
        model=model,
        effort=effort,
        flags=[flag.model_dump(mode="json") for flag in flags],
        advice=[item.model_dump(mode="json") for item in advice or []],
        buys=[item.model_dump(mode="json") for item in buys or []],
        summary=summary,
        next_picks_note=next_picks_note,
        notice=notice,
        app_version=__version__,
    )
    session.add(record)
    await session.commit()
    return _check(record)


async def checks_of(session: AsyncSession, user_id: str, picks_id: UUID) -> list[PicksCheck]:
    """The run's checks, newest first."""
    rows = await session.scalars(
        select(PicksCheckRecord)
        .where(PicksCheckRecord.picks_id == str(picks_id), PicksCheckRecord.user_id == user_id)
        .order_by(PicksCheckRecord.created_at.desc())
    )
    return [_check(record) for record in rows]


async def claude_checks_of(
    session: AsyncSession, user_id: str, picks_ids: list[UUID]
) -> dict[str, list[PicksCheck]]:
    """Each run's Claude checks, oldest first, by the run's ID, for the performance
    adjusted by checks; automatic checks give no advice, so they are left out."""
    found: dict[str, list[PicksCheck]] = {str(picks_id): [] for picks_id in picks_ids}
    if not picks_ids:
        return found
    rows = await session.scalars(
        select(PicksCheckRecord)
        .where(
            PicksCheckRecord.picks_id.in_(list(found)),
            PicksCheckRecord.user_id == user_id,
            PicksCheckRecord.kind == "claude",
        )
        .order_by(PicksCheckRecord.created_at)
    )
    for record in rows:
        found[record.picks_id].append(_check(record))
    return found


async def delete_check(
    session: AsyncSession, user_id: str, picks_id: UUID, check_id: UUID
) -> int | None:
    """Delete the check from the run. A Claude check takes every later Claude check on the
    run with it, since each was made on the state that assumed its advice was followed;
    automatic checks give no advice, so they are kept. Return how many checks were
    deleted, or ``None`` when the check is unknown or another account's."""
    record = await session.get(PicksCheckRecord, str(check_id))
    if record is None or record.user_id != user_id or record.picks_id != str(picks_id):
        return None
    doomed = [record]
    if record.kind == "claude":
        doomed += list(
            await session.scalars(
                select(PicksCheckRecord).where(
                    PicksCheckRecord.picks_id == record.picks_id,
                    PicksCheckRecord.user_id == user_id,
                    PicksCheckRecord.kind == "claude",
                    PicksCheckRecord.created_at > record.created_at,
                )
            )
        )
    for found in doomed:
        await session.delete(found)
    if record.kind == "claude":
        # The list's measurement adjusted by its checks changes, even after its period.
        await forget_outcome(session, record.picks_id)
    await session.commit()
    return len(doomed)


async def flagged_keys(session: AsyncSession, picks_id: str) -> set[str]:
    """Every flag already raised on the run, so the same event is raised once."""
    rows = await session.scalars(
        select(PicksCheckRecord.flags).where(PicksCheckRecord.picks_id == picks_id)
    )
    return {
        flag["key"]
        for flags in rows
        for flag in flags or []
        if isinstance(flag, dict) and isinstance(flag.get("key"), str)
    }


async def mark_seen(session: AsyncSession, user_id: str, picks_id: UUID, check_id: UUID) -> bool:
    """Dismiss the check's notice on the run; return whether the check exists."""
    record = await session.get(PicksCheckRecord, str(check_id))
    if record is None or record.user_id != user_id or record.picks_id != str(picks_id):
        return False
    if record.seen_at is None:
        record.seen_at = datetime.now(timezone.utc)
        await session.commit()
    return True


async def mark_emailed(session: AsyncSession, check_ids: list[str]) -> None:
    """Record that the checks' flags were emailed."""
    now = datetime.now(timezone.utc)
    for check_id in check_ids:
        record = await session.get(PicksCheckRecord, check_id)
        if record is not None:
            record.emailed_at = now
    await session.commit()


CHECK_PROMPTS_KEPT: int = 5
"""Prompts kept for each list: an answer comes back within minutes, or a day at most, so
the last few cover a prompt fetched again before its first answer is saved."""


async def keep_check_prompt(session: AsyncSession, user_id: str, context: CheckContext) -> UUID:
    """Store what a check's prompt was made from, under its list and day; return the ID its
    answer is saved with. The list's oldest beyond :data:`CHECK_PROMPTS_KEPT` are deleted."""
    kept = uuid4()
    session.add(
        PicksCheckPromptRecord(
            id=str(kept),
            picks_id=str(context.picks_id),
            user_id=user_id,
            day=context.today,
            created_at=datetime.now(timezone.utc),
            context=context.model_dump(mode="json"),
        )
    )
    await session.flush()
    mine = (
        PicksCheckPromptRecord.picks_id == str(context.picks_id),
        PicksCheckPromptRecord.user_id == user_id,
    )
    newest = (
        select(PicksCheckPromptRecord.id)
        .where(*mine)
        .order_by(PicksCheckPromptRecord.created_at.desc())
        .limit(CHECK_PROMPTS_KEPT)
    )
    ids = list(await session.scalars(newest))
    await session.execute(
        delete(PicksCheckPromptRecord).where(*mine, PicksCheckPromptRecord.id.not_in(ids))
    )
    await session.commit()
    return kept


async def kept_check_prompt(
    session: AsyncSession, user_id: str, picks_id: UUID, prompt_id: UUID | None = None
) -> CheckContext | None:
    """What the prompt ``prompt_id`` of the user's list was made from, or the list's newest
    prompt with none named; ``None`` when it is not kept."""
    asked = select(PicksCheckPromptRecord.context).where(
        PicksCheckPromptRecord.picks_id == str(picks_id),
        PicksCheckPromptRecord.user_id == user_id,
    )
    if prompt_id is not None:
        asked = asked.where(PicksCheckPromptRecord.id == str(prompt_id))
    row = await session.scalar(asked.order_by(PicksCheckPromptRecord.created_at.desc()).limit(1))
    return None if row is None else CheckContext.model_validate(row)
