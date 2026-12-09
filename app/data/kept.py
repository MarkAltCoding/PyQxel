"""Answers from Financial Modeling Prep and EODHD kept for a while, under a hash of the key
that fetched them, and shared by callers asking for the same one at once.

FMP's and EODHD's request helpers (:func:`app.data.fetcher.fmp_get`, ``eodhd_get``) keep no
answers, since their price histories go to the stored history instead; the signals and
calendars that stand in for Finnhub's keep theirs here, so a page loaded again spends no
request. Kept in Redis (and the cache's memory tier) for the time the caller gives, under
the key's hash (:func:`app.data.fetcher.key_scope`), so an answer is served only to the
key's owner.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from app.core.cache import cache_get, cache_set
from app.data.fetcher import eodhd_get, fmp_get, key_scope

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_TTL_SECONDS: float = 6 * 60 * 60
"""How long an answer is kept unless the caller says otherwise, as Finnhub's signals are."""

_pending: dict[str, "asyncio.Future[Any]"] = {}
"""Requests in flight by cache key, so callers asking for the same answer at once (FMP's
earnings for the results and the next report, EODHD's fundamentals for the ratings and the
target) share one request."""


async def kept(
    name: str,
    api_key: str,
    fetch: Callable[[], Awaitable[T]],
    dump: Callable[[T], Any],
    load: Callable[[Any], T],
    ttl: float = DEFAULT_TTL_SECONDS,
) -> T:
    """``fetch()``'s answer, kept for ``ttl`` seconds under ``name`` and the key's hash,
    and shared with any caller asking for it while it is fetched."""
    key = f"kept:{name}{key_scope(api_key)}"
    text = await cache_get(key)
    if text is not None:
        try:
            return load(json.loads(text))
        except ValueError, TypeError:
            logger.warning("Ignoring an unreadable cached %s answer.", name)
    pending = _pending.get(key)
    if pending is None:

        async def fetch_and_keep() -> T:
            found = await fetch()
            await cache_set(key, json.dumps(dump(found)), ttl)
            return found

        pending = asyncio.ensure_future(fetch_and_keep())
        _pending[key] = pending
        pending.add_done_callback(lambda _: _pending.pop(key, None))
    result: T = await asyncio.shield(pending)
    return result


def _same(found: Any) -> Any:
    return found


def _query(params: dict[str, str]) -> str:
    return ":".join(f"{name}={value}" for name, value in sorted(params.items()))


async def fmp_json(
    path: str, params: dict[str, str], api_key: str, ttl: float = DEFAULT_TTL_SECONDS
) -> Any:
    """An FMP answer, kept for ``ttl`` seconds.

    Raises:
        DataFetchError: As :func:`app.data.fetcher.fmp_get` raises it.
    """

    async def fetch() -> Any:
        return await fmp_get(path, params, api_key, None)

    return await kept(f"fmp:{path}:{_query(params)}", api_key, fetch, _same, _same, ttl)


async def eodhd_json(
    path: str, params: dict[str, str], api_key: str, ttl: float = DEFAULT_TTL_SECONDS
) -> Any:
    """An EODHD answer, kept for ``ttl`` seconds.

    Raises:
        DataFetchError: As :func:`app.data.fetcher.eodhd_get` raises it.
    """

    async def fetch() -> Any:
        return await eodhd_get(path, params, api_key)

    return await kept(f"eodhd:{path}:{_query(params)}", api_key, fetch, _same, _same, ttl)
