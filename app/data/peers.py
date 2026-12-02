"""The companies providers list as a stock's competitors.

Finnhub's peers come with its key metrics (:func:`app.data.finnhub.fetch_company_metrics`),
so this module adds Financial Modeling Prep's ``stock-peers``, which its free plan answers
for any US stock (checked against a free key in December 2026), with each peer's name and
market cap. Only US listings are kept: the figures beside each peer come from the screener
and Finnhub's free plan, which cover US listings alone. The list changes rarely, so it is
kept for :data:`FMP_PEERS_TTL_SECONDS`, under the key that asked.
"""

import json
import logging
from typing import Any

import httpx2

from app.core.cache import cache_get, cache_set
from app.core.credentials import current_provider_keys
from app.data.fetcher import DataFetchError, ProviderNotConfiguredError, fmp_get, key_scope
from app.models.peers import ListedPeer, us_peer_symbol

logger = logging.getLogger(__name__)

FMP_PEERS_TTL_SECONDS: float = 24 * 60 * 60
"""How long FMP's list of a stock's peers is reused."""


def _listed(payload: Any) -> list[ListedPeer]:
    """The US listings in FMP's answer, in its order, each named once."""
    peers: list[ListedPeer] = []
    seen: set[str] = set()
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("symbol"), str):
            continue
        # FMP writes share classes with a dash, so a dot always means a listing abroad.
        if "." in row["symbol"]:
            continue
        symbol = us_peer_symbol(row["symbol"])
        if symbol is None or symbol in seen:
            continue
        seen.add(symbol)
        name = row.get("companyName")
        cap = row.get("mktCap")
        peers.append(
            ListedPeer(
                symbol=symbol,
                name=name.strip() or None if isinstance(name, str) else None,
                market_cap=float(cap) if isinstance(cap, int | float) and cap > 0 else None,
            )
        )
    return peers


async def fetch_fmp_peers(symbol: str) -> list[ListedPeer]:
    """The US companies Financial Modeling Prep lists as ``symbol``'s peers.

    Raises:
        ProviderNotConfiguredError: If the user has no FMP key, or it is rejected.
        DataFetchError: If FMP refuses the request or fails.
    """
    key = current_provider_keys().fmp
    if key is None:
        raise ProviderNotConfiguredError("Financial Modeling Prep's peers need an FMP key.")
    api_key = key.get_secret_value()
    symbol = symbol.strip().upper()
    cache_key = f"fmp:stock-peers:{symbol}{key_scope(api_key)}"
    cached = await cache_get(cache_key)
    if cached is not None:
        try:
            return _listed(json.loads(cached))
        except ValueError:
            logger.warning("Ignoring an unreadable cached FMP peers answer.")
    try:
        payload = await fmp_get("stock-peers", {"symbol": symbol}, api_key, None)
    except (httpx2.HTTPError, ValueError) as exc:
        raise DataFetchError("Financial Modeling Prep's peers could not be fetched.") from exc
    await cache_set(cache_key, json.dumps(payload), FMP_PEERS_TTL_SECONDS)
    return _listed(payload)
