"""Company and market news from Financial Modeling Prep and EODHD, on the user's own keys,
where Finnhub and Tiingo cannot give it.

- FMP's news needs a paid plan: its free plan answered "Restricted Endpoint" for both
  ``news/stock`` and ``news/general-latest`` (December 9, 2026), a refusal remembered for
  the key for a day, so a free key spends one request a day finding out. Company news is
  ``news/stock`` (each article's ``symbol``, ``publishedDate`` in New York time,
  ``publisher``, ``site``, ``title``, ``text``, and ``url``), and the market's is
  ``news/general-latest``, ``news/forex-latest``, or ``news/crypto-latest``. Written from
  FMP's documentation; untested against a paid key.
- EODHD's free plan gives company news (``news`` with ``s=AAPL.US``, tested December 9,
  2026): each article's ``date``, ``title``, ``content`` (the whole article), ``link``,
  ``symbols``, and a ``sentiment`` whose ``polarity`` runs from -1 to 1. Each request costs
  five of the free plan's 20 calls a day, so it comes after the paid plans' news.

Answers are kept for :data:`FRESH_SECONDS`, under a hash of the key, so they are served only
to the key's owner.
"""

import html
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from app.core.clock import MARKET_ZONE, market_day
from app.data.fetcher import DataFetchError, eodhd_key, eodhd_symbol, fmp_key
from app.data.kept import eodhd_json, fmp_json
from app.models.markets import MarketNews, MarketNewsCategory
from app.models.news import CompanyNews, NewsArticle

logger = logging.getLogger(__name__)

FRESH_SECONDS: float = 10 * 60
"""How long an answer is reused, as Finnhub's company news is."""
SUMMARY_MAX_CHARS: int = 600
"""Length a publisher's summary, or EODHD's whole article, is cut to."""
FMP_COMPANY_LIMIT: int = 250
"""Most articles asked of FMP about one company."""
FMP_MARKET_LIMIT: int = 200
"""Most articles asked of FMP across the market."""
EODHD_COMPANY_LIMIT: int = 500
"""Most articles asked of EODHD about one company, as many as a company's news keeps."""
FMP_MARKET_PATHS: dict[MarketNewsCategory, str] = {
    "general": "news/general-latest",
    "forex": "news/forex-latest",
    "crypto": "news/crypto-latest",
}
"""FMP's latest news for each market category it has; it has no feed of deal news."""

_SPACE = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]*>")
_WORD = re.compile(r"[a-z0-9]+")


def _clean(text: object) -> str:
    if not isinstance(text, str):
        return ""
    return _SPACE.sub(" ", html.unescape(_TAG.sub(" ", text))).strip()


def _shorten(text: str, limit: int = SUMMARY_MAX_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


def _published(value: object, zone: Any = timezone.utc) -> datetime | None:
    """A moment from an ISO time, read in ``zone`` when it carries no offset."""
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    return moment.astimezone(timezone.utc)


def _ticker(code: object) -> str | None:
    """A provider's ticker as PyQxel writes it: ``BRK-B`` for ``BRK.B``, and a US listing's
    without EODHD's ``.US``."""
    text = str(code or "").strip().upper()
    if text.endswith(".US"):
        text = text[: -len(".US")]
    return text.replace(".", "-") or None


def _host(url: str) -> str:
    host = urlparse(url).hostname or ""
    return host.removeprefix("www.") or "Unknown"


def _newest_unique(articles: list[NewsArticle]) -> list[NewsArticle]:
    """``articles`` newest first, keeping the earliest copy of a headline published more
    than once."""
    earliest: dict[str, NewsArticle] = {}
    for article in articles:
        key = " ".join(_WORD.findall(article.headline.lower()))
        kept = earliest.get(key)
        if kept is None or article.published_at < kept.published_at:
            earliest[key] = article
    return sorted(earliest.values(), key=lambda article: article.published_at, reverse=True)


def parse_fmp(payload: Any, start: datetime) -> list[NewsArticle]:
    """FMP's articles published from ``start``, newest first."""
    articles = []
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            continue
        headline, url = _clean(row.get("title")), _clean(row.get("url"))
        published = _published(row.get("publishedDate"), MARKET_ZONE)
        if not headline or not url.startswith(("https://", "http://")):
            continue
        if published is None or published < start:
            continue
        ticker = _ticker(row.get("symbol"))
        articles.append(
            NewsArticle(
                published_at=published,
                headline=headline,
                summary=_shorten(_clean(row.get("text"))) or None,
                source=_clean(row.get("publisher")) or _clean(row.get("site")) or _host(url),
                url=url,
                tickers=[ticker] if ticker else None,
            )
        )
    return _newest_unique(articles)


def parse_eodhd(payload: Any, start: datetime) -> list[NewsArticle]:
    """EODHD's articles published from ``start``, newest first, with its sentiment."""
    articles = []
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            continue
        headline, url = _clean(row.get("title")), _clean(row.get("link"))
        published = _published(row.get("date"))
        if not headline or not url.startswith(("https://", "http://")):
            continue
        if published is None or published < start:
            continue
        tickers = [ticker for code in row.get("symbols") or [] if (ticker := _ticker(code))]
        sentiment = row.get("sentiment")
        polarity = sentiment.get("polarity") if isinstance(sentiment, dict) else None
        score = (
            max(-1.0, min(1.0, float(polarity)))
            if isinstance(polarity, (int, float)) and not isinstance(polarity, bool)
            else None
        )
        articles.append(
            NewsArticle(
                published_at=published,
                headline=headline,
                summary=_shorten(_clean(row.get("content"))) or None,
                source=_host(url),
                url=url,
                tickers=tickers or None,
                sentiment=score,
            )
        )
    return _newest_unique(articles)


def _window(days: int, now: datetime) -> tuple[date, date, datetime]:
    end = market_day(now)
    start = end - timedelta(days=days - 1)
    return start, end, datetime.combine(start, datetime.min.time(), MARKET_ZONE)


def _us_company(symbol: str) -> bool:
    return not symbol.startswith("^") and "." not in symbol


async def fetch_fmp_company_news(symbol: str, days: int, now: datetime) -> CompanyNews | None:
    """The last ``days`` days of news about the US company ``symbol`` from FMP (a paid
    plan), or ``None`` without an FMP key, for an index or a listing abroad, or when FMP
    cannot give it."""
    api_key = fmp_key()
    if api_key is None or not _us_company(symbol):
        return None
    start, end, window = _window(days, now)
    params = {
        "symbols": symbol.replace("-", "."),
        "from": start.isoformat(),
        "to": end.isoformat(),
        "limit": str(FMP_COMPANY_LIMIT),
        "page": "0",
    }
    try:
        payload = await fmp_json("news/stock", params, api_key, FRESH_SECONDS)
    except DataFetchError as exc:
        logger.info("No FMP news for %s: %s", symbol, exc)
        return None
    articles = parse_fmp(payload, window)
    return CompanyNews(
        symbol=symbol,
        start=start,
        end=end,
        articles=articles,
        fetched_at=now,
        provider="fmp",
        counted_from=articles[-1].published_at if len(articles) >= FMP_COMPANY_LIMIT else None,
    )


async def fetch_eodhd_company_news(symbol: str, days: int, now: datetime) -> CompanyNews | None:
    """The last ``days`` days of news about the US company ``symbol`` from EODHD (its free
    plan too), or ``None`` without an EODHD key, for an index or a listing abroad, or when
    EODHD cannot give it."""
    api_key = eodhd_key()
    if api_key is None or not _us_company(symbol):
        return None
    start, end, window = _window(days, now)
    params = {
        "s": eodhd_symbol(symbol),
        "from": start.isoformat(),
        "to": end.isoformat(),
        "limit": str(EODHD_COMPANY_LIMIT),
        "offset": "0",
    }
    try:
        payload = await eodhd_json("news", params, api_key, FRESH_SECONDS)
    except DataFetchError as exc:
        logger.info("No EODHD news for %s: %s", symbol, exc)
        return None
    articles = parse_eodhd(payload, window)
    return CompanyNews(
        symbol=symbol,
        start=start,
        end=end,
        articles=articles,
        fetched_at=now,
        provider="eodhd",
        counted_from=(articles[-1].published_at if len(articles) >= EODHD_COMPANY_LIMIT else None),
    )


async def fetch_fmp_market_news(category: MarketNewsCategory, now: datetime) -> MarketNews | None:
    """The market's latest news in ``category`` from FMP (a paid plan), or ``None`` without
    an FMP key, for deal news, which FMP has no feed of, or when FMP cannot give it."""
    api_key = fmp_key()
    path = FMP_MARKET_PATHS.get(category)
    if api_key is None or path is None:
        return None
    params = {"page": "0", "limit": str(FMP_MARKET_LIMIT)}
    try:
        payload = await fmp_json(path, params, api_key, FRESH_SECONDS)
    except DataFetchError as exc:
        logger.info("No FMP market news: %s", exc)
        return None
    _, _, window = _window(7, now)
    return MarketNews(
        category=category, articles=parse_fmp(payload, window), fetched_at=now, provider="fmp"
    )
