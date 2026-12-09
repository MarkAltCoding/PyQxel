"""Company and market news from Tiingo's News API, on the user's own Tiingo key.

Tiingo's news is a paid plan's: its free plan answered "You do not have permission to
access the News API" (December 9, 2026), which is remembered for the key for a day, so a
free key spends one request a day finding out. It is written from Tiingo's documentation
(``/tiingo/news`` with ``tickers``, ``startDate``, ``limit``, and ``sortBy``; each article's
``title``, ``url``, ``description``, ``publishedDate``, ``source``, ``tickers``, and
``tags``) and is untested against a paid key. Its history reaches three months back.

It stands in after Finnhub, whose free plan gives news, and before Alpha Vantage's
market-wide feed: one request per company, where Alpha Vantage's one feed reaches only the
most talked-about companies. Answers are kept for :data:`FRESH_SECONDS`, under a hash of
the key, so they are served only to the key's owner.
"""

import html
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.core.cache import cache_get, cache_set
from app.core.clock import MARKET_ZONE, market_day
from app.core.credentials import current_provider_keys
from app.data.fetcher import DataFetchError, key_scope, tiingo_get, tiingo_symbol
from app.models.markets import MarketNews, MarketNewsCategory
from app.models.news import CompanyNews, NewsArticle

logger = logging.getLogger(__name__)

PATH: str = "tiingo/news"
COMPANY_LIMIT: int = 500
"""Most articles asked for about one company: as many as a company's news keeps."""
MARKET_LIMIT: int = 200
"""Most articles asked for across the market."""
MARKET_DAYS: int = 7
"""Days of market news asked for, as Alpha Vantage's feed gives."""
FRESH_SECONDS: float = 10 * 60
"""How long an answer is reused, as Finnhub's company news is."""
SUMMARY_MAX_CHARS: int = 600
"""Length a publisher's summary is cut to."""
MARKET_CATEGORIES: frozenset[MarketNewsCategory] = frozenset({"general"})
"""The market news categories Tiingo can stand in for: its feed is not sorted into
currencies, crypto, or deals, so only the general market's news is taken from it."""

_SPACE = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]*>")
_WORD = re.compile(r"[a-z0-9]+")


def _clean(text: object) -> str:
    if not isinstance(text, str):
        return ""
    return _SPACE.sub(" ", html.unescape(_TAG.sub(" ", text))).strip()


def _shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


def _published(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def parse_articles(payload: Any, start: datetime) -> list[NewsArticle]:
    """Tiingo's articles published from ``start``, newest first, keeping the earliest copy
    of a headline published more than once."""
    earliest: dict[str, NewsArticle] = {}
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            continue
        headline, url = _clean(row.get("title")), _clean(row.get("url"))
        published = _published(row.get("publishedDate"))
        if not headline or not url.startswith(("https://", "http://")):
            continue
        if published is None or published < start:
            continue
        summary = _clean(row.get("description"))
        tickers = [
            ticker.strip().upper().replace(".", "-")
            for ticker in row.get("tickers") or []
            if isinstance(ticker, str) and ticker.strip()
        ]
        article = NewsArticle(
            published_at=published,
            headline=headline,
            summary=_shorten(summary, SUMMARY_MAX_CHARS) or None,
            source=_clean(row.get("source")) or "Unknown",
            url=url,
            tickers=tickers or None,
        )
        key = " ".join(_WORD.findall(headline.lower()))
        kept = earliest.get(key)
        if kept is None or article.published_at < kept.published_at:
            earliest[key] = article
    return sorted(earliest.values(), key=lambda article: article.published_at, reverse=True)


def _key() -> str | None:
    secret = current_provider_keys().tiingo
    return None if secret is None else secret.get_secret_value()


async def _get(params: dict[str, str], api_key: str, cache_key: str) -> Any:
    """Tiingo's news for ``params``, reused for :data:`FRESH_SECONDS`."""
    cached = await cache_get(cache_key)
    if cached is not None:
        try:
            return json.loads(cached)
        except ValueError:
            logger.warning("Ignoring unreadable cached Tiingo news.")
    payload = await tiingo_get(PATH, params, api_key)
    await cache_set(cache_key, json.dumps(payload), FRESH_SECONDS)
    return payload


async def fetch_company_news(symbol: str, days: int, now: datetime) -> CompanyNews | None:
    """The last ``days`` days of news about the US company ``symbol`` from Tiingo, or
    ``None`` without a Tiingo key, for an index or a listing abroad, or when Tiingo cannot
    give it, as on a free plan."""
    api_key = _key()
    if api_key is None or symbol.startswith("^") or "." in symbol:
        return None
    end: date = market_day(now)
    start = end - timedelta(days=days - 1)
    params = {
        "tickers": tiingo_symbol(symbol),
        "startDate": start.isoformat(),
        "limit": str(COMPANY_LIMIT),
        "sortBy": "publishedDate",
    }
    cache_key = f"news:tiingo:{symbol}:{days}d{key_scope(api_key)}"
    try:
        payload = await _get(params, api_key, cache_key)
    except DataFetchError as exc:
        logger.info("No Tiingo news for %s: %s", symbol, exc)
        return None
    window = datetime.combine(start, datetime.min.time(), MARKET_ZONE)
    articles = parse_articles(payload, window)
    return CompanyNews(
        symbol=symbol,
        start=start,
        end=end,
        articles=articles,
        fetched_at=now,
        provider="tiingo",
        counted_from=articles[-1].published_at if len(articles) >= COMPANY_LIMIT else None,
    )


async def fetch_market_news(category: MarketNewsCategory, now: datetime) -> MarketNews | None:
    """The market's latest news from Tiingo, for the categories it can stand in for
    (:data:`MARKET_CATEGORIES`); ``None`` without a Tiingo key, for another category, or
    when Tiingo cannot give it."""
    api_key = _key()
    if api_key is None or category not in MARKET_CATEGORIES:
        return None
    start = market_day(now) - timedelta(days=MARKET_DAYS - 1)
    params = {"startDate": start.isoformat(), "limit": str(MARKET_LIMIT)}
    try:
        payload = await _get(params, api_key, f"news:tiingo:market{key_scope(api_key)}")
    except DataFetchError as exc:
        logger.info("No Tiingo market news: %s", exc)
        return None
    window = datetime.combine(start, datetime.min.time(), MARKET_ZONE)
    return MarketNews(
        category=category,
        articles=parse_articles(payload, window),
        fetched_at=now,
        provider="tiingo",
    )
