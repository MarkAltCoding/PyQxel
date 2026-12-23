"""Pacing requests to providers' limits, and how long the current run may wait for them.

A provider that limits requests a second refuses the ones past it, so they are spaced
evenly (:class:`RequestPacer`). A provider that limits requests a minute is waited out
within the current run's patience (:func:`patience`): a report the person chose to wait
for, or a run in the background, waits for the next minute rather than leave data out.
"""

import asyncio
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from weakref import WeakKeyDictionary


class RequestPacer:
    """Spaces request starts evenly so no more than ``per_minute`` start in any minute."""

    def __init__(self, per_minute: int) -> None:
        self._interval = 60.0 / per_minute
        self._next = 0.0
        self._lock = asyncio.Lock()

    @property
    def per_minute(self) -> float:
        """The requests a minute this pacer allows."""
        return 60.0 / self._interval

    def set_rate(self, per_minute: int) -> None:
        """Allow ``per_minute`` requests a minute from the next slot on."""
        self._interval = 60.0 / per_minute

    def hold(self, seconds: float) -> None:
        """Start nothing for ``seconds`` from now: a refusal says the provider's limit is
        reached, so every request waiting on this pacer waits it out, not only the one
        refused."""
        self._next = max(self._next, time.monotonic() + seconds)

    async def wait(self) -> None:
        """Wait for the next free slot."""
        async with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + self._interval
        if start > now:
            await asyncio.sleep(start - now)


_pacers: "WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, RequestPacer]]" = (
    WeakKeyDictionary()
)
"""Each event loop's pacers by name: a pacer's lock belongs to the loop it is used on."""


def shared_pacer(name: str, per_second: int) -> RequestPacer:
    """The pacer every request named ``name`` on this event loop waits on, starting no more
    than ``per_second`` a second."""
    pacers = _pacers.setdefault(asyncio.get_running_loop(), {})
    pacer = pacers.get(name)
    if pacer is None:
        pacer = pacers[name] = RequestPacer(per_second * 60)
    return pacer


_deadline: ContextVar[float | None] = ContextVar("patience", default=None)
"""When, on the event loop's clock, the current run stops waiting out providers' limits;
``None`` when it does not wait at all."""


@contextmanager
def patience(seconds: float) -> Iterator[None]:
    """Within the block, a request a provider's limit refuses for now waits and is asked
    again, as long as that is within ``seconds`` from now, rather than being left out: for
    a report the person chose to wait for, or a run in the background, so it gets more
    data. Nothing waits when ``seconds`` is zero."""
    token = _deadline.set(asyncio.get_running_loop().time() + seconds if seconds > 0 else None)
    try:
        yield
    finally:
        _deadline.reset(token)


def patience_left() -> float:
    """Seconds the current run may still wait; zero when it does not wait."""
    deadline = _deadline.get()
    if deadline is None:
        return 0.0
    return max(0.0, deadline - asyncio.get_running_loop().time())


async def wait_for(seconds: float) -> bool:
    """Wait ``seconds`` if the current run's patience allows it; whether it did."""
    deadline = _deadline.get()
    if deadline is None or asyncio.get_running_loop().time() + seconds > deadline:
        return False
    await asyncio.sleep(seconds)
    return True
