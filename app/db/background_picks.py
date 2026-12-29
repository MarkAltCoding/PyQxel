"""Storage of Claude's Picks made in the background: a run that gathers all the data,
which on a free Finnhub plan can take longer than a request to the app may last (an hour),
so the nightly job makes it instead, with no browser open.

Asking for one stores the user's Anthropic key and market data keys, encrypted together
(:func:`encrypt_secret`), until the run ends, when they are deleted. A run may instead
make the prompt for Claude outside the app, with the same data; it stores no Anthropic
key. Each user has at most one such run at a time; the row stays after it, to say how it
went.
"""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.credentials import ProviderKeys
from app.core.redact import redact
from app.core.security import encrypt_secret
from app.db.scheduled_picks import STORED_KEYS, MissingAnthropicKeyError, stored_keys
from app.db.tables import BackgroundPicksRecord, as_utc
from app.models.picks import (
    BackgroundKind,
    BackgroundPicksState,
    BackgroundPicksStatus,
    PicksRequest,
)

BACKGROUND_RUN_SECONDS: int = 7 * 3600
"""Longest a background run may take, inside the nightly job's eight-hour task timeout
(``--task-timeout`` in ``deploy/cloud-run.sh``), with room for its other work."""

STALE_AFTER: timedelta = timedelta(seconds=BACKGROUND_RUN_SECONDS) + timedelta(hours=1)
"""How long a run may stay unfinished before it is taken to have stopped."""


class BackgroundRunGoingError(ValueError):
    """Raised when asking for a background run while one is waiting or running."""


@dataclass(frozen=True)
class DueBackgroundPicks:
    """A user's background run waiting to start, and what it runs on."""

    user_id: str
    keys: ProviderKeys
    request: PicksRequest
    kind: BackgroundKind = "picks"


def _going(record: BackgroundPicksRecord, now: datetime) -> bool:
    """Whether ``record``'s run is waiting or running, and not stale."""
    if record.finished_at is not None or record.credentials is None:
        return False
    return record.started_at is None or now - as_utc(record.started_at) < STALE_AFTER


async def start_background(
    session: AsyncSession,
    user_id: str,
    request: PicksRequest,
    keys: ProviderKeys,
    estimated_seconds: int | None,
    now: datetime | None = None,
    kind: BackgroundKind = "picks",
) -> None:
    """Ask for a background run of ``request`` for ``user_id``, storing ``keys`` encrypted:
    a list of picks, or with ``kind`` ``prompt`` the prompt for Claude outside the app, for
    which the Anthropic key is left out.

    Raises:
        MissingAnthropicKeyError: If a list is asked for and ``keys`` has no Anthropic key.
        BackgroundRunGoingError: If one is already waiting or running.
        CredentialsUnavailableError: If the server has no encryption key.
    """
    now = now or datetime.now(timezone.utc)
    plain = {
        name: secret.get_secret_value()
        for name in STORED_KEYS
        if (secret := getattr(keys, name)) is not None
        and not (kind == "prompt" and name == "anthropic")
    }
    if kind == "picks" and "anthropic" not in plain:
        raise MissingAnthropicKeyError(
            "Picks are written on your Anthropic key: add it in Settings first."
        )
    record = await session.get(BackgroundPicksRecord, user_id)
    if record is not None and _going(record, now):
        raise BackgroundRunGoingError(
            "A list is already being made in the background: wait for it, or cancel it "
            "before it starts."
        )
    if record is None:
        record = BackgroundPicksRecord(user_id=user_id)
        session.add(record)
    record.request = request.model_dump(mode="json", exclude={"refresh"})
    record.credentials = encrypt_secret(json.dumps(plain))
    record.created_at = now
    record.estimated_seconds = estimated_seconds
    record.started_at = record.finished_at = None
    record.picks_id = record.error = None
    record.kind = None if kind == "picks" else kind
    record.prompt = None
    await session.commit()


async def background_status(
    session: AsyncSession, user_id: str, available: bool, now: datetime | None = None
) -> BackgroundPicksStatus:
    """Where ``user_id``'s latest background run stands."""
    now = now or datetime.now(timezone.utc)
    record = await session.get(BackgroundPicksRecord, user_id)
    if record is None:
        return BackgroundPicksStatus(available=available)
    state: BackgroundPicksState
    error: str | None
    if record.finished_at is None and record.started_at is not None and not _going(record, now):
        state, error = "failed", "The run stopped before it finished. Try again."
    elif record.finished_at is None:
        state, error = ("waiting" if record.started_at is None else "running"), None
    elif record.picks_id is not None or record.prompt is not None:
        state, error = "done", None
    else:
        state = "canceled" if record.error == CANCELED else "failed"
        error = None if state == "canceled" else record.error
    return BackgroundPicksStatus(
        available=available,
        state=state,
        created_at=as_utc(record.created_at),
        started_at=None if record.started_at is None else as_utc(record.started_at),
        finished_at=None if record.finished_at is None else as_utc(record.finished_at),
        estimated_seconds=record.estimated_seconds,
        picks_id=record.picks_id,
        error=error,
        kind=_kind(record),
        prompt_ready=record.prompt is not None,
        outside_articles=bool(record.request.get("outside_articles")),
        articles_pending=bool(((record.prompt or {}).get("outside_articles") or {}).get("pending")),
    )


def _kind(record: BackgroundPicksRecord) -> BackgroundKind:
    return "prompt" if record.kind == "prompt" else "picks"


async def background_request(session: AsyncSession, user_id: str) -> PicksRequest | None:
    """What ``user_id``'s latest background run was asked for, if there was one, reading
    that column alone: the prompt beside it can be megabytes."""
    asked = await session.scalar(
        select(BackgroundPicksRecord.request).where(BackgroundPicksRecord.user_id == user_id)
    )
    return None if asked is None else PicksRequest.model_validate(asked)


async def background_prompt(session: AsyncSession, user_id: str) -> dict[str, Any] | None:
    """The prompt ``user_id``'s latest background run made, if it made one."""
    record = await session.get(BackgroundPicksRecord, user_id)
    return None if record is None else record.prompt


async def background_export(
    session: AsyncSession, user_id: str
) -> tuple[PicksRequest, dict[str, Any]] | None:
    """The request and the prompt of ``user_id``'s own latest background run, if it made
    a prompt: read by the user's id alone, so no one completes another's."""
    record = await session.get(BackgroundPicksRecord, user_id)
    if record is None or record.prompt is None:
        return None
    return PicksRequest.model_validate(record.request), record.prompt


async def keep_background_prompt(
    session: AsyncSession, user_id: str, prompt: dict[str, Any]
) -> bool:
    """Replace ``user_id``'s background prompt with ``prompt`` (the same prompt with its
    news articles written up outside the app); false when it has none any more."""
    record = await session.get(BackgroundPicksRecord, user_id)
    if record is None or record.prompt is None:
        return False
    record.prompt = prompt
    await session.commit()
    return True


CANCELED: str = "Canceled before it started."


async def cancel_background(session: AsyncSession, user_id: str) -> bool:
    """Cancel ``user_id``'s run if it has not started, deleting the stored keys; return
    whether one was canceled."""
    record = await session.get(BackgroundPicksRecord, user_id)
    if record is None or record.started_at is not None or record.finished_at is not None:
        return False
    record.credentials = None
    record.finished_at = datetime.now(timezone.utc)
    record.error = CANCELED
    await session.commit()
    return True


async def due_background(session: AsyncSession) -> list[DueBackgroundPicks]:
    """The background runs waiting to start, with their keys. Keys that cannot be read
    end their run with that error."""
    found: list[DueBackgroundPicks] = []
    waiting = await session.scalars(
        select(BackgroundPicksRecord).where(
            BackgroundPicksRecord.started_at.is_(None),
            BackgroundPicksRecord.finished_at.is_(None),
            BackgroundPicksRecord.credentials.is_not(None),
        )
    )
    for record in list(waiting):
        try:
            keys = stored_keys(record.credentials or "")
        except ValueError as exc:
            await finish_background(
                session, record.user_id, None, f"Your stored keys could not be read ({exc})."
            )
            continue
        found.append(
            DueBackgroundPicks(
                user_id=record.user_id,
                keys=keys,
                request=PicksRequest.model_validate(record.request),
                kind=_kind(record),
            )
        )
    return found


async def any_background_due(session: AsyncSession) -> bool:
    """Whether any background run is waiting to start, changing nothing."""
    found = await session.scalar(
        select(BackgroundPicksRecord.user_id)
        .where(
            BackgroundPicksRecord.started_at.is_(None),
            BackgroundPicksRecord.finished_at.is_(None),
            BackgroundPicksRecord.credentials.is_not(None),
        )
        .limit(1)
    )
    return found is not None


async def claim_background(session: AsyncSession, user_id: str, now: datetime) -> bool:
    """Mark ``user_id``'s waiting run as started at ``now``; false when another job took
    it first or it was canceled."""
    record = await session.get(BackgroundPicksRecord, user_id)
    if record is None or record.started_at is not None or record.finished_at is not None:
        return False
    record.started_at = now
    await session.commit()
    return True


async def finish_background(
    session: AsyncSession,
    user_id: str,
    picks_id: str | None,
    error: str | None,
    prompt: dict[str, Any] | None = None,
) -> None:
    """Record how ``user_id``'s run ended (the list or prompt it made, or why it made
    none), and delete the stored keys."""
    record = await session.get(BackgroundPicksRecord, user_id)
    if record is None:
        return
    record.credentials = None
    record.finished_at = datetime.now(timezone.utc)
    record.picks_id = picks_id
    record.prompt = prompt
    # An error can quote a request's address, and some providers take the key in it.
    record.error = redact(error) if error else None
    await session.commit()
