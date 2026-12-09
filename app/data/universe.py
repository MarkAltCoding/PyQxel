"""Raw data for the screened universe: listed companies, their prices, and their size.

The universe starts from the SEC's list of companies with exchange-listed tickers, which
covers every US-listed stock whose issuer files with the SEC. Index memberships such as
the S&P 500 or the Russell indices are licensed, so size and liquidity filters stand in
for them.

Market data comes from Financial Modeling Prep through an :class:`FmpSession` on the
screener's own key, since every account sees the universe it builds: market caps, sectors,
and industries from FMP's company screener, a few requests in all, and dividend-adjusted
daily prices one stock at a time, paced to the plan's rate limit. Market caps the company
screener lacks come from shares outstanding reported to the SEC, or from FMP company
profiles. Without that key no shared universe is built; each user's own nightly refresh
builds theirs on their own keys (:mod:`app.data.screener_metrics`).

All of this is fetched by the refresh job, not while serving requests.
"""

import asyncio
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date
from types import TracebackType
from typing import Any, Self, TypeVar

import httpx2
import pandas as pd

from app.core.clock import market_today
from app.core.text import tidy_name
from app.data.fetcher import (
    FMP_BASE_URL,
    DataFetchError,
    ProviderNotConfiguredError,
    ProviderPlanError,
)
from app.data.sec_edgar import edgar_get

logger = logging.getLogger(__name__)

LISTINGS_URL: str = "https://www.sec.gov/files/company_tickers_exchange.json"
SCREENER_EXCHANGES: tuple[str, ...] = ("NYSE", "NASDAQ", "AMEX")
"""Exchanges whose listings are read from FMP's company screener, one request each."""
SCREENER_LIMIT: int = 10_000
"""Rows asked of the company screener per exchange, more than any exchange lists."""
FRAMES_URL: str = "https://data.sec.gov/api/xbrl/frames/{taxonomy}/{concept}/shares/{period}.json"

EXCHANGES: frozenset[str] = frozenset({"NYSE", "Nasdaq", "CBOE"})
"""Exchanges whose listings are screened; over-the-counter quotes are not."""

COMMON_STOCK: re.Pattern[str] = re.compile(r"[A-Z]{1,5}(?:-[A-Z])?")
"""Tickers of common shares: up to five letters, or a share class such as BRK-B."""

NON_COMMON_SUFFIXES: frozenset[str] = frozenset({"W", "U", "R"})
"""Fifth letters Nasdaq gives warrants, units, and rights."""

PREFERRED_SUFFIXES: frozenset[str] = frozenset({"M", "N", "O", "P"})
"""Fifth letters Nasdaq gives a company's preferred shares (fourth to first class). They
mark a preferred only beside the company's own four-letter ticker, as GOOGM and GOOGN
beside GOOG, since other five-letter tickers end in these letters too."""

NON_COMMON_NAME: re.Pattern[str] = re.compile(
    r"\bpreferred\b|\bnotes?\b|debentures?|\bwarrants?\b|\bunits?\b|\brights?\b|%",
    re.IGNORECASE,
)
"""Words in a security's name that mark it as something other than common shares, such
as Alphabet's convertible preferred depositary shares GOOGN, whose ticker looks common."""

FMP_TIMEOUT_SECONDS: float = 60.0
FMP_CONCURRENCY: int = 8
"""FMP requests in flight at once; the pacer bounds how many start each minute."""
FMP_RETRIES: int = 3
"""Retries of an FMP request that was throttled, failed on FMP's side, or timed out."""
FMP_RETRY_PAUSE_SECONDS: float = 15.0
"""Wait before the first retry; later retries wait longer."""
PROGRESS_EVERY: int = 1_000
"""Per-stock requests between progress messages."""


T = TypeVar("T")


@dataclass(frozen=True)
class Profile:
    """A security's name, market cap, and classification from a stock screener."""

    name: str
    market_cap: float | None
    sector: str | None
    industry: str | None


@dataclass(frozen=True)
class Listing:
    """An exchange-listed ticker and the SEC registrant behind it."""

    symbol: str
    cik: int
    name: str
    exchange: str


def is_common_stock(symbol: str) -> bool:
    """Whether ``symbol`` looks like common shares rather than preferreds, units, or warrants.

    EDGAR writes preferred series as ``JPM-PC``, and Nasdaq ends warrant, unit, and right
    tickers with W, U, or R as a fifth letter.
    """
    if not COMMON_STOCK.fullmatch(symbol):
        return False
    return not (len(symbol) == 5 and symbol[-1] in NON_COMMON_SUFFIXES)


def is_common_name(name: str) -> bool:
    """Whether a security's name describes common shares; ADRs of common shares count."""
    return not NON_COMMON_NAME.search(name)


def parse_listings(payload: dict[str, Any]) -> list[Listing]:
    """Read listed common stocks from the SEC's ticker and exchange file."""
    fields: list[str] = payload["fields"]
    index = {name: fields.index(name) for name in ("cik", "name", "ticker", "exchange")}
    listings: dict[str, Listing] = {}
    for row in payload["data"]:
        symbol = str(row[index["ticker"]] or "").upper()
        exchange = row[index["exchange"]]
        if exchange not in EXCHANGES or not is_common_stock(symbol) or symbol in listings:
            continue
        listings[symbol] = Listing(
            symbol=symbol,
            cik=int(row[index["cik"]]),
            name=tidy_name(str(row[index["name"]])),
            exchange=str(exchange),
        )
    # A company's preferreds take its ticker and a fifth letter, so the same company's
    # four-letter ticker beside one marks it: Alphabet's GOOGM and GOOGN beside GOOG.
    preferreds = {
        symbol
        for symbol, listing in listings.items()
        if len(symbol) == 5
        and listing.exchange == "Nasdaq"
        and symbol[-1] in PREFERRED_SUFFIXES
        and (root := listings.get(symbol[:4])) is not None
        and root.cik == listing.cik
    }
    return sorted(
        (listing for symbol, listing in listings.items() if symbol not in preferreds),
        key=lambda listing: listing.symbol,
    )


def _number(value: object) -> float | None:
    """``value`` as a positive, finite float, mapping blanks and other values to None."""
    try:
        number = float(str(value).replace("$", "").replace(",", ""))
    except ValueError:
        return None
    return number if math.isfinite(number) and number > 0 else None


def _text(value: object) -> str | None:
    """``value`` stripped, or ``None`` when blank or missing."""
    if value is None:
        return None
    return str(value).strip() or None


def parse_profiles(rows: object) -> dict[str, Profile]:
    """Read FMP company screener rows, keyed by ticker as EDGAR writes it (BRK-B)."""
    profiles: dict[str, Profile] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not row.get("symbol"):
            continue
        symbol = str(row["symbol"]).strip().upper().replace(".", "-").replace("/", "-")
        profiles[symbol] = Profile(
            name=_text(row.get("companyName")) or "",
            market_cap=_number(row.get("marketCap")),
            sector=_text(row.get("sector")),
            industry=_text(row.get("industry")),
        )
    return profiles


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

    async def wait(self) -> None:
        """Wait for the next free slot."""
        async with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + self._interval
        if start > now:
            await asyncio.sleep(start - now)


class FmpSession:
    """FMP requests for one refresh, on the screener's key.

    Requests share one HTTP client, are paced to the plan's rate limit, and are retried
    when FMP throttles them, fails on its side, or times out. Once FMP rejects the key,
    every later request fails at once rather than calling FMP again.
    """

    def __init__(
        self,
        api_key: str,
        requests_per_minute: int,
        client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._pacer = RequestPacer(requests_per_minute)
        self._slots = asyncio.Semaphore(FMP_CONCURRENCY)
        self._client = client or httpx2.AsyncClient(timeout=FMP_TIMEOUT_SECONDS)
        self._owns_client = client is None
        self._rejected: ProviderNotConfiguredError | None = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def get(self, path: str, params: dict[str, str]) -> Any:
        """GET an FMP endpoint and return its JSON.

        Raises:
            ProviderNotConfiguredError: If FMP rejects the key.
            ProviderPlanError: If the plan does not cover the request.
            DataFetchError: If the request keeps failing.
        """
        what = f"{path} {params.get('symbol', '')}".strip()
        problem = "no response"
        for attempt in range(FMP_RETRIES + 1):
            if attempt:
                await asyncio.sleep(FMP_RETRY_PAUSE_SECONDS * attempt)
            if self._rejected is not None:
                raise self._rejected
            await self._pacer.wait()
            try:
                async with self._slots:
                    response = await self._client.get(
                        f"{FMP_BASE_URL}/{path}", params=params | {"apikey": self._api_key}
                    )
            except httpx2.TransportError as exc:
                problem = f"{type(exc).__name__}: {exc}"
                continue
            status = response.status_code
            if status in (401, 403):
                self._rejected = ProviderNotConfiguredError(
                    "Financial Modeling Prep rejected SCREENER_FMP_API_KEY."
                )
                raise self._rejected
            if status == 402:
                raise ProviderPlanError(f"The screener's FMP plan does not cover {what}.")
            if status == 429 or status >= 500:
                problem = f"HTTP {status}"
                continue
            if status >= 400:
                raise DataFetchError(f"FMP answered {what} with HTTP {status}.")
            try:
                return response.json()
            except ValueError as exc:
                raise DataFetchError(f"FMP answered {what} with unreadable JSON.") from exc
        raise DataFetchError(f"FMP {what} failed after {FMP_RETRIES + 1} attempts: {problem}.")


async def fetch_profiles(session: FmpSession) -> dict[str, Profile]:
    """Every US-listed stock's name, market cap, sector, and industry from FMP.

    Raises:
        DataFetchError: If the screener cannot be read.
    """
    profiles: dict[str, Profile] = {}
    for exchange in SCREENER_EXCHANGES:
        rows = await session.get(
            "company-screener",
            {
                "exchange": exchange,
                "isEtf": "false",
                "isFund": "false",
                "limit": str(SCREENER_LIMIT),
            },
        )
        if isinstance(rows, list) and len(rows) >= SCREENER_LIMIT:
            logger.warning("FMP's company screener cut %s off at %d rows.", exchange, len(rows))
        for symbol, profile in parse_profiles(rows).items():
            profiles.setdefault(symbol, profile)
    return profiles


async def _each_symbol(
    symbols: Iterable[str],
    fetch: Callable[[str], Awaitable[T | None]],
    what: str,
) -> dict[str, T]:
    """Run ``fetch`` for every symbol, concurrently, keeping the values it finds.

    A symbol whose request fails is left out and counted, so one bad symbol does not end
    the refresh; a rejected key does.

    Raises:
        ProviderNotConfiguredError: If FMP rejects the key.
    """
    pending = list(symbols)
    found: dict[str, T] = {}
    failures: list[DataFetchError] = []
    done = 0

    async def one(symbol: str) -> None:
        nonlocal done
        try:
            value = await fetch(symbol)
        except ProviderNotConfiguredError:
            raise
        except DataFetchError as exc:
            failures.append(exc)
            logger.debug("No %s for %s: %s", what, symbol, exc)
        else:
            if value is not None:
                found[symbol] = value
        done += 1
        if done % PROGRESS_EVERY == 0:
            logger.info("Fetched %s for %d of %d symbols.", what, done, len(pending))

    results = await asyncio.gather(*(one(symbol) for symbol in pending), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    if failures:
        logger.warning(
            "No %s for %d symbols whose requests failed, e.g. %s", what, len(failures), failures[0]
        )
    return found


def price_frame(rows: object) -> pd.DataFrame | None:
    """Daily adjusted closes and volumes from FMP's dividend-adjusted bars, oldest first."""
    if not isinstance(rows, list) or not rows:
        return None
    table = pd.DataFrame([row for row in rows if isinstance(row, dict)])
    if not {"date", "adjClose", "volume"} <= set(table.columns):
        return None
    frame = pd.DataFrame(
        {
            "Close": pd.to_numeric(table["adjClose"], errors="coerce").to_numpy(),
            "Volume": pd.to_numeric(table["volume"], errors="coerce").to_numpy(),
        },
        index=pd.DatetimeIndex(pd.to_datetime(table["date"])),
    ).sort_index()
    frame = frame[~frame.index.duplicated(keep="last")].dropna(subset=["Close"])
    return None if frame.empty else frame


async def fetch_listings(client: httpx2.AsyncClient) -> list[Listing]:
    """Fetch the common stocks listed on US exchanges whose issuers file with the SEC."""
    payload: Any = (await edgar_get(client, LISTINGS_URL)).json()
    return parse_listings(payload)


def _quarters_back(today: date, count: int) -> list[str]:
    """Frame names of the latest ``count`` calendar quarters, newest first, e.g. CY2026Q3I."""
    year, quarter = today.year, (today.month - 1) // 3 + 1
    names: list[str] = []
    for _ in range(count):
        names.append(f"CY{year}Q{quarter}I")
        year, quarter = (year, quarter - 1) if quarter > 1 else (year - 1, 4)
    return names


async def fetch_share_counts(
    client: httpx2.AsyncClient, today: date | None = None
) -> dict[int, float]:
    """Shares outstanding per CIK, from the latest quarters' SEC frames.

    Cover-page counts are preferred, then balance sheet counts. Companies with several
    share classes report each class separately, so they are missing from the frames and
    rely on the market data provider's market cap instead.
    """
    counts: dict[int, float] = {}
    sources = [
        ("dei", "EntityCommonStockSharesOutstanding"),
        ("us-gaap", "CommonStockSharesOutstanding"),
    ]
    # Earlier sources and newer quarters win, so they are applied last.
    for taxonomy, concept in reversed(sources):
        for period in reversed(_quarters_back(today or market_today(), 3)):
            url = FRAMES_URL.format(taxonomy=taxonomy, concept=concept, period=period)
            try:
                payload: Any = (await edgar_get(client, url)).json()
            except httpx2.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    continue  # The quarter has no filings yet.
                raise
            for row in payload.get("data", []):
                try:
                    cik, value = int(row["cik"]), float(row["val"])
                except KeyError, TypeError, ValueError:
                    continue
                if value > 0:
                    counts[cik] = value
    return counts


async def download_prices(
    symbols: Iterable[str], start: date, session: FmpSession
) -> dict[str, pd.DataFrame]:
    """Download daily adjusted closes and volumes since ``start`` for every symbol.

    From FMP one symbol at a time. Symbols whose requests keep failing are left out, so
    they do not end the refresh.

    Returns:
        A frame with ``Close`` and ``Volume`` columns per symbol that has data.

    Raises:
        ProviderNotConfiguredError: If FMP rejects the key.
    """
    window = {"from": start.isoformat()}

    async def fetch(symbol: str) -> pd.DataFrame | None:
        rows = await session.get(
            "historical-price-eod/dividend-adjusted", window | {"symbol": symbol}
        )
        return price_frame(rows)

    return await _each_symbol(symbols, fetch, "prices")


async def fetch_market_caps(symbols: Iterable[str], session: FmpSession) -> dict[str, float]:
    """Market caps, counting every share class, from FMP company profiles. Symbols whose
    lookups keep failing, or without a market cap, are left out.

    Raises:
        ProviderNotConfiguredError: If FMP rejects the key.
    """

    async def fetch(symbol: str) -> float | None:
        payload = await session.get("profile", {"symbol": symbol})
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
            return None
        return _number(payload[0].get("marketCap"))

    return await _each_symbol(symbols, fetch, "market caps")
