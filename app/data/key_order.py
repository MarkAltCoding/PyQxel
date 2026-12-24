"""Which of a user's keys to ask first, given the plan each is on.

The documented orders (:data:`app.data.fetcher.PROVIDER_ORDER` and the lists beside each
other kind of data) are cheapest first for keys on free plans. A paid plan changes what is
cheapest: a key allowed 100,000 requests a day spends nothing that matters on a request
that would take one of another key's 25. So a paid plan that gives a kind of data in full
goes ahead of every key with less room for that kind of request, and the rest keep their
places. Public sources that need no key are asked before any of this.

A plan is known from what the provider reports (Finnhub's limit) or from what the user
says in Settings, which the browser sends with each request. It only orders the user's own
keys: a plan that turns out not to cover a request refuses it, the refusal is remembered,
and the next key is asked, as before.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from app.data import usage

DAY_WINDOWS: dict[str, int] = {"minute": 24 * 60, "hour": 24, "day": 1}
"""How many of each window a day holds, to compare limits set over different ones."""

_FMP_STARTER: dict[str, int] = {
    "quote:us": 1,
    "info:us": 1,
    "metrics": 1,
    "signals": 1,
    "news": 1,
    "calendar": 1,
}
_FMP_PREMIUM: dict[str, int] = _FMP_STARTER | {
    "history:us": 1,
    "history:index": 1,
    "quote:index": 1,
    "intraday:us": 1,
    "funds": 2,
}
_FMP_ULTIMATE: dict[str, int] = _FMP_PREMIUM | {
    "history:international": 1,
    "quote:international": 1,
    "info:international": 1,
    "intraday:index": 1,
    "intraday:international": 1,
    "fx:us": 1,
}
_EODHD_PAID: dict[str, int] = {
    "history:us": 1,
    "history:index": 1,
    "history:international": 1,
    "quote:index": 1,
    "quote:international": 1,
    "intraday:us": 5,
    "intraday:index": 5,
    "intraday:international": 5,
    "fx:us": 1,
    "news": 5,
    "calendar": 1,
    "info:international": 10,
    "metrics": 10,
    "signals": 10,
    "funds": 10,
}
_FINNHUB_PAID: dict[str, int] = {"quote:us": 1, "funds": 2}
_ALPHA_VANTAGE_PREMIUM: dict[str, int] = {
    "history:us": 1,
    "history:international": 1,
    "intraday:us": 1,
    "intraday:international": 1,
    "fx:us": 1,
    "calendar": 1,
    "metrics": 1,
    "signals": 1,
    "funds": 1,
}

PAID_GIVES: dict[tuple[str, str], dict[str, int]] = {
    ("tiingo", "power"): {"history:us": 1, "quote:us": 1, "fx:us": 1, "news": 1},
    ("fmp", "starter"): _FMP_STARTER,
    ("fmp", "premium"): _FMP_PREMIUM,
    ("fmp", "ultimate"): _FMP_ULTIMATE,
    ("eodhd", "paid"): _EODHD_PAID,
    **{("finnhub", plan): _FINNHUB_PAID for plan in ("basic", "standard", "professional")},
    **{
        ("alpha_vantage", plan.id): _ALPHA_VANTAGE_PREMIUM
        for plan in usage.PLANS["alpha_vantage"][1:]
    },
}
"""What each paid plan gives as fully as any other key would, by kind of data, with how
many of the plan's calls one request takes. Left out, so that a fuller answer keeps its
place, are FMP Starter's price history (five years), Tiingo's intraday bars (one
exchange's volume), Finnhub's candles (not adjusted for dividends), EODHD's US quotes
(delayed), and Alpha Vantage's quotes (the day's close)."""


def plan_room(provider: str, plan: usage.Plan | None, calls: int = 1) -> int:
    """How many requests a day ``plan`` allows, each taking ``calls`` of its calls: the
    tightest of its limits by the minute, hour, and day."""
    allowed = [
        limit.limit * DAY_WINDOWS[limit.window]
        for limit in (() if plan is None else plan.limits)
        if limit.window in DAY_WINDOWS and limit.unit in ("requests", "calls")
    ]
    return min(allowed, default=0) // max(1, calls)


def cheapest_first[T: Sequence[Any]](
    attempts: Sequence[T], call: str, plans: Mapping[str, str]
) -> list[T]:
    """``attempts``, each starting with its provider's name and in their documented order,
    with each paid plan that gives ``call`` in full moved ahead of the keys with less room
    for it.

    Args:
        attempts: The keys to ask, such as (provider, key) pairs.
        call: The kind of data, as :data:`PAID_GIVES` names it, such as ``history:us``.
        plans: The plan each key is known to be on; one not named is on its free plan.
    """
    room: dict[str, int] = {}
    paid: list[T] = []
    for attempt in attempts:
        provider = attempt[0]
        plan_id = plans.get(provider)
        plan = usage.plan_for(provider, plan_id)
        gives = PAID_GIVES.get((provider, plan.id)) if plan is not None else None
        if gives is not None and call in gives:
            room[provider] = plan_room(provider, plan, gives[call])
            paid.append(attempt)
        elif gives is not None:
            room[provider] = 0  # Its paid plan gives less of this than another's would.
        else:
            room[provider] = plan_room(provider, plan)
    ordered = list(attempts)
    # The roomiest is placed last, and so ends up first; equals keep their order.
    for attempt in sorted(reversed(paid), key=lambda found: room[found[0]]):
        at = ordered.index(attempt)
        ahead = next(
            (i for i, other in enumerate(ordered[:at]) if room[other[0]] < room[attempt[0]]), at
        )
        ordered.insert(ahead, ordered.pop(at))
    return ordered
