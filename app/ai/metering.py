"""Counting what Claude reads and writes for one piece of work, such as a list of picks.

Every request to Claude reports its token use (:func:`note_usage`, called by
:mod:`app.ai.claude` and :mod:`app.ai.web`). The reports go to a :class:`UsageMeter` only
while one is switched on with :func:`metered`, so work that keeps no count costs nothing
extra. Requests made from tasks started inside it, such as the first pass's parts, count
too, since a new task starts with a copy of the context that holds the meter."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from app.ai.pricing import CACHE_READ_PRICE, CACHE_WRITE_PRICE, WEB_SEARCH_DOLLARS, dollars
from app.models.picks import ModelUsage, PicksUsage


def _count(value: Any) -> int:
    """A token count from a response's usage, or 0 when it has none."""
    return value if isinstance(value, int) and value > 0 else 0


@dataclass
class _Tokens:
    requests: int = 0
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    searches: int = 0


@dataclass
class UsageMeter:
    """What each model read and wrote while the meter was on."""

    models: dict[str, _Tokens] = field(default_factory=dict)

    def add(self, model: str, usage: Any) -> None:
        """Count one response's ``usage``, as the Anthropic API reports it, for ``model``."""
        tokens = self.models.setdefault(model, _Tokens())
        tokens.requests += 1
        tokens.input += _count(getattr(usage, "input_tokens", 0))
        tokens.output += _count(getattr(usage, "output_tokens", 0))
        tokens.cache_read += _count(getattr(usage, "cache_read_input_tokens", 0))
        tokens.cache_write += _count(getattr(usage, "cache_creation_input_tokens", 0))
        tools = getattr(usage, "server_tool_use", None)
        tokens.searches += _count(getattr(tools, "web_search_requests", 0))

    def summary(self) -> PicksUsage | None:
        """Each model's use with what it cost, the costliest first; ``None`` when nothing
        was asked."""
        models = [
            ModelUsage(
                model=model,
                requests=tokens.requests,
                input_tokens=tokens.input,
                output_tokens=tokens.output,
                cache_read_tokens=tokens.cache_read,
                cache_write_tokens=tokens.cache_write,
                web_searches=tokens.searches,
                dollars=round(
                    dollars(
                        model,
                        tokens.input
                        + tokens.cache_write * CACHE_WRITE_PRICE
                        + tokens.cache_read * CACHE_READ_PRICE,
                        tokens.output,
                    )
                    + tokens.searches * WEB_SEARCH_DOLLARS,
                    4,
                ),
            )
            for model, tokens in self.models.items()
        ]
        if not models:
            return None
        models.sort(key=lambda used: (-used.dollars, used.model))
        return PicksUsage(models=models, dollars=round(sum(used.dollars for used in models), 4))


_meter: ContextVar[UsageMeter | None] = ContextVar("usage_meter", default=None)


def note_usage(response: Any) -> None:
    """Count ``response``'s token use on the meter that is on, if any."""
    meter = _meter.get()
    if meter is not None:
        meter.add(
            str(getattr(response, "model", "") or "unknown"), getattr(response, "usage", None)
        )


@contextmanager
def metered(meter: UsageMeter) -> Iterator[UsageMeter]:
    """Count every request to Claude made inside the block on ``meter``."""
    token = _meter.set(meter)
    try:
        yield meter
    finally:
        try:
            _meter.reset(token)
        except ValueError:
            # A stream closed from another context (a client that left) cannot reset it
            # here; that context ends with the stream anyway.
            pass
