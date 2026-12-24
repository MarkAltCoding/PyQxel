"""Limits on what one account may have going at once, or store in an hour, beyond the
requests it may make a minute.

A stream or a socket is one request however long it stays open, so without a limit of its
own a single account could hold as many as the server has room for.
"""

from collections import Counter
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager

from fastapi import HTTPException, status

from app.api.auth import CurrentUser
from app.core.rate_limit import RateLimitExceeded, check_rate_limit

STREAMS_PER_ACCOUNT: int = 10
"""Answers from Claude one account may have being written at once, on each instance."""

SOCKETS_PER_ACCOUNT: int = 10
"""Live quote connections one account may hold open at once, on each instance."""

IMPORTS_AN_HOUR: int = 60
"""Reports written outside the app one account may save an hour: each is stored with the
data it was written from, and costs its sender nothing."""

MAX_OFFSET: int = 1_000_000
"""Most saved rows a page may skip: far past anyone's, and within what a database counts to."""

_open: Counter[tuple[str, str]] = Counter()


class TooManyOpenError(Exception):
    """Raised when an account already has as many of something open as it may."""


@contextmanager
def held_open(kind: str, user_id: str, limit: int) -> Iterator[None]:
    """Count one more ``kind`` open for ``user_id`` until the block ends.

    Raises:
        TooManyOpenError: If ``limit`` are open already.
    """
    name = (kind, user_id)
    if _open[name] >= limit:
        raise TooManyOpenError
    _open[name] += 1
    try:
        yield
    finally:
        _open[name] -= 1
        if _open[name] <= 0:
            del _open[name]


async def one_stream(user: CurrentUser) -> AsyncIterator[None]:
    """A dependency for every streamed answer: counts it as open until its last event is
    sent or the client leaves, and answers 429 beyond :data:`STREAMS_PER_ACCOUNT`."""
    try:
        with held_open("stream", user.id, STREAMS_PER_ACCOUNT):
            yield
    except TooManyOpenError as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Claude is already writing {STREAMS_PER_ACCOUNT} answers for you; try again when "
            "one is finished.",
            headers={"Retry-After": "30"},
        ) from exc


async def one_import(user: CurrentUser) -> None:
    """A dependency for every route that saves a report written outside the app: answers 429
    beyond :data:`IMPORTS_AN_HOUR`."""
    try:
        await check_rate_limit(
            f"import:{user.id}", IMPORTS_AN_HOUR, window_seconds=3600.0, shared=True
        )
    except RateLimitExceeded as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"You saved {IMPORTS_AN_HOUR} answers this hour, the most allowed; try again later.",
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc
