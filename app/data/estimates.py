"""About how many requests a page would send on each of the user's keys, before it loads.

Pages ask before calling providers. To say what loading would cost, each thing a page
would fetch is walked through the same order of keys the fetch itself would try
(:data:`app.data.fetcher.PROVIDER_ORDER`): a key whose limit is reached or whose plan
refused is passed over, as the fetch would pass it, and a price history the user's stored
prices already hold costs nothing. Caches can make the real count lower, and a provider
failing on the day can pass a request on, so the figures are "about".
"""

from collections import Counter
from datetime import UTC, datetime

from app.core.clock import market_today
from app.core.cache import cache_get
from app.core.credentials import current_provider_keys
from app.data import alpha_vantage_news, calendars, fetcher, signals, usage
from app.data.fetcher import (
    INTRADAY_INTERVALS,
    STORE_INTERVALS,
    Provider,
    ProviderNotConfiguredError,
    ProviderPlanError,
    available_providers,
)

FINNHUB_COSTS: dict[str, int] = {
    "news": 1,
    "metrics": 2,
    "signals": 5,
    "alternative": 3,
    "market_news": 1,
    "calendar": 4,
}
"""Finnhub requests each Finnhub-backed section sends per symbol (or once, for the Markets
page's), before its own caches, which keep answers for minutes to a day. Signals send one
more, for the price target, on a key not known to be on the free plan."""

FREE_PER_MINUTE: int = fetcher.FINNHUB_FREE_PER_MINUTE

FEED_KINDS: frozenset[str] = frozenset({"news", "market_news"})
"""Sections that, without a Finnhub key, read Alpha Vantage's one shared news feed
(:mod:`app.data.alpha_vantage_news`): a single request however many there are."""


async def _feed_would_be_asked() -> bool:
    """Whether reading Alpha Vantage's news feed would send a request: the user has a key
    not known to be refused it or paused, and the feed is not cached."""
    keys = current_provider_keys()
    if keys.alpha_vantage is None:
        return False
    api_key = keys.alpha_vantage.get_secret_value()
    if await alpha_vantage_news.news_refused(api_key) or await paused("alpha_vantage", api_key):
        return False
    return not await alpha_vantage_news.feed_cached()


PAUSE_PREFIXES: dict[Provider, str] = {
    "tiingo": "tiingo",
    "fmp": "fmp",
    "eodhd": "eodhd",
    "finnhub": "finnhub",
    "alpha_vantage": "alphavantage",
}
"""The prefix of each provider's remembered pauses, as :mod:`app.data.fetcher` keeps them."""


async def paused_until(provider: str, api_key: str) -> datetime | None:
    """When PyQxel will ask ``provider`` again on ``api_key``, if it answered that the key's
    limit was reached; ``None`` when it did not."""
    prefix = PAUSE_PREFIXES.get(provider)  # type: ignore[call-overload]
    if prefix is None:
        return None
    return await fetcher._recall(f"{prefix}:paused:{fetcher._key_digest(api_key)}")


async def paused(provider: Provider, api_key: str) -> bool:
    """Whether ``provider`` is left out for ``api_key`` because its limit was reached."""
    return await paused_until(provider, api_key) is not None


async def _first_open(kind: fetcher.DataKind, symbol: str) -> tuple[Provider, str] | None:
    """The first of the user's keys that would be asked for ``kind`` of ``symbol``."""
    try:
        providers = available_providers(kind, symbol)
    except ProviderNotConfiguredError, ProviderPlanError:
        return None
    for provider, api_key in providers:
        if not await paused(provider, api_key):
            return provider, api_key
    return None


async def _history_cost(symbol: str, period: str, interval: str) -> tuple[Provider | None, bool]:
    """The provider a history would be asked of, or ``None``, and whether the user's
    stored prices would serve it with no request."""
    keys = current_provider_keys()
    intraday = interval in INTRADAY_INTERVALS
    if not intraday and interval in STORE_INTERVALS and keys.user_id is not None:
        try:
            providers = [p for p, _ in available_providers("history", symbol)]
        except ProviderNotConfiguredError, ProviderPlanError:
            return None, False
        stored = await fetcher._load_stored(keys.user_id, symbol, providers)
        ready = fetcher._daily_ready(symbol, datetime.now(UTC))
        start = fetcher._window_start(period, market_today())
        for provider in providers:
            kept = stored.get(provider)
            if kept is None or kept.fetched_at < ready:
                continue
            if kept.notice is not None or fetcher._covers(kept, start):
                return None, True
    found = await _first_open("intraday" if intraday else "history", symbol)
    return (None if found is None else found[0]), False


async def _info_cost(symbol: str) -> Counter[Provider]:
    """The requests a company profile would send: the first open key's profile, and the
    Tiingo lookup that fills in a missing sector, unless they are cached."""
    cost: Counter[Provider] = Counter()
    found = await _first_open("info", symbol)
    if found is None:
        return cost
    provider, api_key = found
    scope = fetcher.key_scope(api_key)
    if await cache_get(f"info:{provider}:{symbol}{scope}") is not None:
        return cost
    if provider == "finnhub":
        cached = await cache_get(f"finnhub:profile:{symbol}{scope}") is not None
        cost["finnhub"] += 1 if cached else 2
    elif provider == "tiingo":
        # Its listing and its company meta (or, once a week, what kind of listing it is),
        # and a quote for the price Tiingo's profile lacks.
        cost["tiingo"] += 2
        quote = await _first_open("quote", symbol)
        if quote is not None:
            cost[quote[0]] += 1
    else:
        cost[provider] += 1
    keys = current_provider_keys()
    if keys.tiingo is not None and provider != "tiingo" and fetcher.symbol_kind(symbol) == "us":
        secret = keys.tiingo.get_secret_value()
        meta = f"tiingo:meta:{symbol}{fetcher.key_scope(secret)}"
        withheld = f"tiingo:withheld:{fetcher._key_digest(secret)}"
        if meta not in fetcher._tiingo_meta_memory and await cache_get(meta) is None:
            if not await paused("tiingo", secret) and await fetcher._recall(withheld) is None:
                cost["tiingo"] += 1
    return cost


async def _fund_cost(symbol: str) -> Counter[Provider]:
    """The requests a fund's holdings and costs would send: only for a symbol already known
    to be a fund, as the page asks for them only then. Alpha Vantage's profile, unless
    cached, and Finnhub's figures for up to :data:`app.data.funds.FINNHUB_LOOKUPS` of its
    largest holdings, fewer when the user's screener or the cache has them, and at most
    :data:`app.data.funds.FINNHUB_FUND_REQUESTS` for a paid Finnhub plan's fund profile, and
    FMP's and EODHD's, as many as each sends; the SEC's filings need no key."""
    from app.data.funds import (  # It imports the database.
        FINNHUB_FUND_REQUESTS,
        FINNHUB_LOOKUPS,
        FMP_FUND_REQUESTS,
    )

    cost: Counter[Provider] = Counter()
    keys = current_provider_keys()
    if fetcher.symbol_kind(symbol) != "us":
        return cost
    type_key = (
        None
        if keys.tiingo is None
        else f"tiingo:type:{symbol}{fetcher.key_scope(keys.tiingo.get_secret_value())}"
    )
    known = None if type_key is None else fetcher._tiingo_meta_memory.get(type_key)
    quote_type = (
        known[1].get("type")
        if known is not None
        else None if type_key is None else await cache_get(type_key)
    )
    if quote_type not in fetcher.FUND_TYPES or quote_type == fetcher.MONEY_MARKET_TYPE:
        return cost
    if keys.alpha_vantage is not None:
        secret = keys.alpha_vantage.get_secret_value()
        cached = f"alphavantage:ETF_PROFILE:symbol={symbol}{fetcher.key_scope(secret)}"
        if (
            not await paused("alpha_vantage", secret)
            and cached not in fetcher._alpha_vantage_memory
            and await cache_get(cached) is None
        ):
            cost["alpha_vantage"] += 1
    if keys.finnhub is not None and not await paused("finnhub", keys.finnhub.get_secret_value()):
        cost["finnhub"] += FINNHUB_LOOKUPS + FINNHUB_FUND_REQUESTS
    # A paid FMP or EODHD plan's profile, where the ones before give no costs; a free
    # plan's refusal is remembered for a day, so it costs one request a day at most.
    if keys.fmp is not None:
        cost["fmp"] += FMP_FUND_REQUESTS
    if keys.eodhd is not None:
        cost["eodhd"] += 1
    return cost


async def _peers_cost(symbol: str) -> Counter[Provider]:
    """The requests a stock's peer table would send: FMP's list of its peers unless
    cached, and Finnhub's key metrics of each peer, at most, as if the screener held none
    of them (its metrics and Finnhub's list come with the stock's own key metrics)."""
    from app.api.v1.endpoints.peers import PEER_FINNHUB_REQUESTS  # It imports the database.

    cost: Counter[Provider] = Counter()
    if fetcher.symbol_kind(symbol) != "us":
        return cost
    keys = current_provider_keys()
    if keys.fmp is not None:
        secret = keys.fmp.get_secret_value()
        cached = await cache_get(f"fmp:stock-peers:{symbol}{fetcher.key_scope(secret)}")
        if cached is None and not await paused("fmp", secret):
            cost["fmp"] += 1
    if keys.finnhub is not None and not await paused("finnhub", keys.finnhub.get_secret_value()):
        cost["finnhub"] += PEER_FINNHUB_REQUESTS
    return cost


async def estimate(
    fetches: list[tuple[str, list[str], str, str]],
) -> tuple[Counter[Provider], dict[Provider, set[str]], int]:
    """About how many requests ``fetches`` would send on each key.

    Args:
        fetches: Each thing a page would fetch: its kind, symbols, period, and interval.

    Returns:
        The requests per provider, the symbols asked of each provider, and how many
        histories the user's stored prices would serve free.
    """
    requests: Counter[Provider] = Counter()
    symbols: dict[Provider, set[str]] = {}
    from_store = 0
    keys = current_provider_keys()
    feed_counted = False
    for kind, names, period, interval in fetches:
        cleaned = [name.strip().upper() for name in names if name.strip()]
        if kind in FEED_KINDS and keys.finnhub is None and not feed_counted:
            # News without Finnhub comes from Alpha Vantage's one shared feed, once.
            feed_counted = True
            if await _feed_would_be_asked():
                requests["alpha_vantage"] += 1
            continue
        if kind == "signals":
            # Each part Finnhub cannot give is asked of the other keys (app.data.signals).
            free = (
                None
                if keys.finnhub is None
                else fetcher.finnhub_minute_limit(keys.finnhub.get_secret_value())
                == FREE_PER_MINUTE
            )
            for name in cleaned:
                for stand_in, count in signals.stand_in_requests(name, free).items():
                    requests[stand_in] += count
                    symbols.setdefault(stand_in, set()).add(name)
        if kind == "calendar" and keys.finnhub is None:
            # The earnings and IPO calendars come from the first other key that has them
            # (app.data.calendars), a request each, kept six hours.
            for calendar_key in calendars.EARNINGS_PROVIDERS:
                if getattr(keys, calendar_key, None) is not None:
                    requests[calendar_key] += 2
                    break
            continue
        if kind in FINNHUB_COSTS:
            if keys.finnhub is None:
                continue
            cost = FINNHUB_COSTS[kind]
            secret = keys.finnhub.get_secret_value()
            if kind == "signals" and fetcher.finnhub_minute_limit(secret) != FREE_PER_MINUTE:
                # A plan not known to be the free one is asked for the price target too.
                cost += 1
            requests["finnhub"] += cost * max(1, len(cleaned))
            continue
        for symbol in cleaned:
            if kind == "history":
                provider, stored = await _history_cost(symbol, period, interval)
                if stored:
                    from_store += 1
                elif provider is not None:
                    requests[provider] += 1
                    symbols.setdefault(provider, set()).add(symbol)
            elif kind == "quote":
                found = await _first_open("quote", symbol)
                if found is not None:
                    requests[found[0]] += 1
                    symbols.setdefault(found[0], set()).add(symbol)
            elif kind in ("fund", "peers"):
                costs = await (_fund_cost if kind == "fund" else _peers_cost)(symbol)
                requests.update(costs)
                for provider in costs:
                    symbols.setdefault(provider, set()).add(symbol)
            elif kind == "info":
                costs = await _info_cost(symbol)
                requests.update(costs)
                for provider in costs:
                    symbols.setdefault(provider, set()).add(symbol)
    return requests, symbols, from_store


async def new_symbols(provider: usage.UsageProvider, api_key: str, asked: set[str]) -> int:
    """How many of ``asked`` have not been asked of ``provider`` on this key this month."""
    seen = await usage.symbols_counted(
        provider, api_key, usage.month_of(provider, datetime.now(UTC))
    )
    return len({fetcher.tiingo_symbol(name).upper() for name in asked} - seen)
