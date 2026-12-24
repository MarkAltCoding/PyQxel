"""What an ETF or mutual fund holds and costs, and the figures of the companies it holds.

Three sources are combined, every one the user can reach:

* **Alpha Vantage's** ``ETF_PROFILE``, which its free plan answers (tested November 5,
  2026) for one of its 25 requests a day, reused for a day: the expense ratio, yield,
  turnover, inception, leverage, sector weights, and current holdings with tickers. It
  answers nothing for mutual funds (an empty object for VFIAX and FXAIX, November 11).
* **The SEC's N-PORT filings** (:mod:`app.data.fund_filings`), public and needing no key:
  every holding of a mutual fund or ETF as of the latest published quarter end, the mix of
  stocks, bonds, and cash, and a bond fund's coupon, maturity, and issuers.
* **The companies' own figures**, to weight into the fund's (valuation, margins, growth,
  size, sectors): from the screener the user may see, which costs nothing, then Finnhub's
  free basic financials on the user's key for up to :data:`FINNHUB_LOOKUPS` of the largest
  holdings it lacks, each reused for a day.

* **A paid plan's fund profile**, where Alpha Vantage has no costs, as for every mutual
  fund: Finnhub's ETF and mutual fund profiles and holdings (the free plan refused them,
  December 9, 2026), then Financial Modeling Prep's (``etf/info`` and ``etf/holdings``,
  which cover mutual funds too; the free plan refused them, December 4, 2026), then EODHD's
  fundamentals (``ETF_Data`` or ``MutualFund_Data``, its Fundamentals plan): the expense
  ratio, net assets, inception, turnover, sectors, and holdings with tickers. Written from
  each provider's documentation and untested against paid keys.

Tiingo's fund fees are for its enterprise clients alone.
"""

import asyncio
import logging
import re
import time
from datetime import date
from collections.abc import Awaitable, Callable
from typing import Any

from app.core.clock import market_day, market_today
from app.core.credentials import current_provider_keys
from app.data.fetcher import (
    ask_order,
    DataFetchError,
    Provider,
    ProviderLimitError,
    ProviderNotConfiguredError,
    SymbolNotFoundError,
    _name_words,
    alpha_vantage_get,
    alpha_vantage_key,
    ProviderPlanError,
    alpha_vantage_number,
    eodhd_key,
    eodhd_symbol,
    finnhub_key,
    finnhub_symbol,
    fmp_key,
)
from app.data.finnhub import cached_get
from app.data.fund_filings import FundFiling, fetch_fund_filing
from app.data.kept import eodhd_json, fmp_json
from app.data.sec_edgar import edgar_client
from app.data.universe import fetch_listings
from app.db.screener import CompanyFigures, company_figures
from app.db.session import get_sessionmaker
from app.models.screener import ProviderScreenMetrics, ScreenedStock
from app.models.stock import FundHolding, FundProfile, FundWeight
from app.stats.fund_stats import HARMONIC_FIELDS, MEAN_FIELDS, HeldCompany, holdings_stats

logger = logging.getLogger(__name__)

FUND_PROVIDERS: tuple[Provider, ...] = ("alpha_vantage", "finnhub", "fmp", "eodhd")
"""The providers on the user's keys that can answer a fund's holdings and costs, cheapest
first, beside the SEC's public filings; Settings' list of what each key covers mirrors it
(``web/src/lib/keyCoverage.ts``)."""

TOP_HOLDINGS: int = 10
"""Largest holdings a profile lists."""

FINNHUB_LOOKUPS: int = 25
"""Most holdings whose figures are asked of Finnhub, largest first, when the screener the
user may see lacks them: the 25 largest hold about half of an S&P 500 fund."""

FINNHUB_FIGURES_TTL_SECONDS: float = 24 * 60 * 60
"""How long a company's figures from Finnhub are reused."""

LISTINGS_TTL_SECONDS: float = 24 * 60 * 60
"""How long the SEC's list of listed companies, read when the database has none, is
reused."""

_listings: tuple[float, list[tuple[str, str]]] | None = None
"""(time read, (symbol, name) of every listed company), when the database has none."""


def _date(value: object) -> date | None:
    """An ISO date, or ``None``."""
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _title(name: str) -> str:
    """A sector Alpha Vantage writes in capitals, as "Information Technology"."""
    return " ".join(word if word in ("&",) else word.capitalize() for word in name.split())


def parse_etf_profile(symbol: str, payload: dict[str, Any]) -> FundProfile:
    """Read Alpha Vantage's ``ETF_PROFILE`` answer, with every holding it lists.

    Raises:
        SymbolNotFoundError: If it describes no fund.
    """
    sectors = [
        FundWeight(name=_title(str(row.get("sector") or "")), weight=weight)
        for row in payload.get("sectors") or []
        if isinstance(row, dict)
        and row.get("sector")
        and (weight := alpha_vantage_number(row.get("weight"))) is not None
    ]
    holdings = [
        FundHolding(
            symbol=str(row.get("symbol")) if row.get("symbol") not in (None, "", "n/a") else None,
            name=str(row.get("description") or row.get("symbol") or ""),
            weight=weight,
        )
        for row in payload.get("holdings") or []
        if isinstance(row, dict)
        and (row.get("description") or row.get("symbol"))
        and (weight := alpha_vantage_number(row.get("weight"))) is not None
    ]
    net_assets = alpha_vantage_number(payload.get("net_assets"))
    if net_assets is None and not sectors and not holdings:
        raise SymbolNotFoundError(f"Alpha Vantage has no fund profile for {symbol!r}.")
    leveraged = str(payload.get("leveraged") or "").upper()
    sectors.sort(key=lambda row: -row.weight)
    holdings.sort(key=lambda row: -row.weight)
    return FundProfile(
        symbol=symbol,
        net_assets=net_assets if net_assets is not None and net_assets >= 0 else None,
        expense_ratio=alpha_vantage_number(payload.get("net_expense_ratio")),
        dividend_yield=alpha_vantage_number(payload.get("dividend_yield")),
        portfolio_turnover=alpha_vantage_number(payload.get("portfolio_turnover")),
        inception_date=_date(payload.get("inception_date")),
        leveraged=True if leveraged == "YES" else False if leveraged == "NO" else None,
        sectors=sectors,
        holdings=holdings,
        holdings_count=len(holdings) or None,
        holdings_source="alpha_vantage" if holdings else None,
        source="alpha_vantage",
    )


AV_COST_NOTES: tuple[str, ...] = (
    "Add an Alpha Vantage key",
    "Alpha Vantage has no costs",
    "Your Alpha Vantage key has used",
)
"""How the notes on Alpha Vantage's missing costs begin, dropped when Finnhub gave them."""


SHARE_CLASS = re.compile(r"[\s,.\-]*\b(class|cl)[\s.\-]*[a-z]\b.*$", re.IGNORECASE)
"""A share class at the end of a holding's name: "Class A", "-CL C", "Cl. B"."""


def _company(name: str) -> str:
    """A holding's name without its share class, to tell two classes of one company."""
    return re.sub(r"[^a-z0-9]+", " ", SHARE_CLASS.sub("", name).lower()).strip()


def merge_share_classes(holdings: list[FundHolding]) -> list[FundHolding]:
    """A fund's holdings with a company's share classes as one, largest first.

    A fund that holds Alphabet's Class A and Class C lists them apart, so either alone
    understates the fund's stake in the company. The merged holding keeps the larger
    class's ticker, is named for the company with the classes it joins, and weighs their
    sum. Holdings with no share class in their names are left as they are.
    """
    groups: dict[str, list[FundHolding]] = {}
    order: list[str] = []
    for holding in holdings:
        key = _company(holding.name) if SHARE_CLASS.search(holding.name) else f"#{len(order)}"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(holding)
    merged: list[FundHolding] = []
    for key in order:
        group = groups[key]
        if len(group) == 1:
            merged.append(group[0])
            continue
        largest = max(group, key=lambda holding: holding.weight)
        base = SHARE_CLASS.sub("", largest.name).strip()
        tickers = [holding.symbol for holding in group if holding.symbol]
        merged.append(
            largest.model_copy(
                update={
                    "name": f"{base} ({', '.join(tickers) or 'all share classes'})",
                    "weight": sum(holding.weight for holding in group),
                }
            )
        )
    return sorted(merged, key=lambda holding: -holding.weight)


async def _alpha_vantage_profile(symbol: str, notes: list[str]) -> FundProfile | None:
    """The fund's profile from Alpha Vantage, or ``None``, saying why in ``notes``."""
    api_key = alpha_vantage_key()
    if api_key is None:
        notes.append(
            "Add an Alpha Vantage key in Settings for the fund's expense ratio, yield, and "
            "turnover: its free plan serves them."
        )
        return None
    try:
        payload = await alpha_vantage_get("ETF_PROFILE", {"symbol": symbol}, api_key)
        return parse_etf_profile(symbol, payload)
    except SymbolNotFoundError:
        notes.append(f"Alpha Vantage has no costs for {symbol}, as for most mutual funds.")
    except ProviderLimitError:
        notes.append(
            "Your Alpha Vantage key has used its 25 free requests for the day, so the fund's "
            "expense ratio, yield, and turnover are left out until it resets."
        )
    except DataFetchError as exc:
        notes.append(f"The fund's costs from Alpha Vantage are left out: {exc}")
    except (TypeError, ValueError) as exc:
        logger.warning("Alpha Vantage's fund profile of %s was unreadable: %s", symbol, exc)
        notes.append("Alpha Vantage's answer could not be read, so the fund's costs are left out.")
    return None


FINNHUB_FUND_TTL_SECONDS: float = 24 * 60 * 60
"""How long a fund's profile and holdings from Finnhub are reused."""

FINNHUB_FUND_REQUESTS: int = 3
"""The most requests a fund's profile from Finnhub sends: the ETF profile, then, for a
mutual fund, its own, and the holdings; a free plan's refusal stops at the first."""


def _percent(value: object) -> float | None:
    """A Finnhub percentage (0.0945 for 0.0945%) as a decimal, or ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) / 100


def parse_finnhub_fund(
    symbol: str, profile_payload: Any, holdings_payload: Any
) -> FundProfile | None:
    """Read Finnhub's ``etf/profile`` or ``mutual-fund/profile`` answer, with its holdings
    answer if any; ``None`` when neither describes a fund. Finnhub writes rates as
    percentages and net assets in dollars."""
    found = profile_payload.get("profile") if isinstance(profile_payload, dict) else None
    profile: dict[str, Any] = found if isinstance(found, dict) else {}
    rows = holdings_payload.get("holdings") if isinstance(holdings_payload, dict) else None
    holdings = [
        FundHolding(
            symbol=str(row.get("symbol")) if row.get("symbol") else None,
            name=str(row.get("name") or row.get("symbol")),
            weight=weight,
        )
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
        and (row.get("name") or row.get("symbol"))
        and (weight := _percent(row.get("percent"))) is not None
        and weight > 0
    ]
    holdings.sort(key=lambda row: -row.weight)
    assets = profile.get("aum", profile.get("totalNav"))
    net_assets = float(assets) if isinstance(assets, (int, float)) and assets > 0 else None
    expense = _percent(profile.get("expenseRatio"))
    if not holdings and net_assets is None and expense is None:
        return None
    count = holdings_payload.get("numberOfHoldings") if isinstance(holdings_payload, dict) else None
    return FundProfile(
        symbol=symbol,
        net_assets=net_assets,
        expense_ratio=expense,
        portfolio_turnover=_percent(profile.get("turnover")),
        inception_date=_date(profile.get("inceptionDate")),
        holdings=holdings,
        holdings_count=count if isinstance(count, int) and count > 0 else len(holdings) or None,
        holdings_as_of=_date(holdings_payload.get("atDate")) if holdings else None,
        holdings_source="finnhub" if holdings else None,
        source="finnhub",
    )


async def _finnhub_fund(symbol: str, notes: list[str]) -> FundProfile | None:
    """The fund's profile and holdings from a paid Finnhub plan: as an ETF, else as a
    mutual fund; ``None`` without a Finnhub key, on a plan that refuses them, or when
    Finnhub has neither. Each answer is reused for a day, and a free plan's refusal is
    remembered for the key, so it costs one request a day."""
    if finnhub_key() is None:
        return None
    params = {"symbol": finnhub_symbol(symbol)}
    for kind in ("etf", "mutual-fund"):
        try:
            profile = await cached_get(f"{kind}/profile", params, None, FINNHUB_FUND_TTL_SECONDS)
            if not (isinstance(profile, dict) and profile.get("profile")):
                continue
            try:
                holdings = await cached_get(
                    f"{kind}/holdings", params, None, FINNHUB_FUND_TTL_SECONDS
                )
            except ProviderPlanError:
                holdings = None
            return parse_finnhub_fund(symbol, profile, holdings)
        except ProviderPlanError:
            return None
        except DataFetchError as exc:
            notes.append(f"The fund's profile from Finnhub is left out. {exc}")
            return None
    return None


PAID_FUND_TTL_SECONDS: float = 24 * 60 * 60
"""How long a fund's profile from FMP or EODHD is reused."""
FMP_FUND_REQUESTS: int = 2
"""Requests a fund's profile from FMP sends: its information, then its holdings."""


def _ratio(value: object, percent: bool) -> float | None:
    """A rate as a decimal: from a percentage when ``percent``, else as given. A rate given
    as a decimal that reads above 5% is taken to be a percentage, since no fund charges or
    turns over so little that it would be confused (an expense ratio of 0.09 is 0.09%)."""
    number = alpha_vantage_number(value) if isinstance(value, str) else value
    if isinstance(number, bool) or not isinstance(number, (int, float)) or number < 0:
        return None
    rate = float(number) / 100 if percent or number > 0.05 else float(number)
    return rate


def _positive_number(value: object) -> float | None:
    number = alpha_vantage_number(value) if isinstance(value, str) else value
    if isinstance(number, bool) or not isinstance(number, (int, float)) or number <= 0:
        return None
    return float(number)


def parse_fmp_fund(symbol: str, info_payload: Any, holdings_payload: Any) -> FundProfile | None:
    """Read FMP's ``etf/info`` answer, with its ``etf/holdings`` answer if any; ``None``
    when neither describes a fund. FMP writes the expense ratio and weights as percentages
    (0.0945 for SPY's 0.0945%)."""
    rows = info_payload if isinstance(info_payload, list) else [info_payload]
    info: dict[str, Any] = next((row for row in rows if isinstance(row, dict)), {})
    sectors = [
        FundWeight(name=_title(str(row.get("industry") or "")), weight=weight)
        for row in info.get("sectorsList") or []
        if isinstance(row, dict)
        and row.get("industry")
        and (weight := _ratio(row.get("exposure"), percent=True))
    ]
    holdings = [
        FundHolding(
            symbol=str(row.get("asset") or row.get("symbol")).upper() or None,
            name=str(row.get("name") or row.get("asset") or ""),
            weight=weight,
        )
        for row in (holdings_payload if isinstance(holdings_payload, list) else [])
        if isinstance(row, dict)
        and (row.get("name") or row.get("asset"))
        and (weight := _ratio(row.get("weightPercentage"), percent=True))
    ]
    net_assets = _positive_number(info.get("assetsUnderManagement"))
    expense = _ratio(info.get("expenseRatio"), percent=True)
    if not holdings and net_assets is None and expense is None:
        return None
    sectors.sort(key=lambda row: -row.weight)
    holdings.sort(key=lambda row: -row.weight)
    count = info.get("holdingsCount")
    dated = [
        day
        for row in (holdings_payload if isinstance(holdings_payload, list) else [])
        if isinstance(row, dict) and (day := _date(row.get("updatedAt"))) is not None
    ]
    updated = max(dated, default=None) if holdings else None
    return FundProfile(
        symbol=symbol,
        net_assets=net_assets,
        expense_ratio=expense,
        inception_date=_date(info.get("inceptionDate")),
        sectors=sectors,
        holdings=holdings,
        holdings_count=count if isinstance(count, int) and count > 0 else len(holdings) or None,
        holdings_as_of=updated,
        holdings_source="fmp" if holdings else None,
        source="fmp",
    )


async def _fmp_fund(symbol: str, notes: list[str]) -> FundProfile | None:
    """The fund's profile and holdings from a paid FMP plan; ``None`` without an FMP key,
    on a plan that refuses them (remembered for the key for a day), or when FMP has none."""
    api_key = fmp_key()
    if api_key is None:
        return None
    params = {"symbol": symbol.replace("-", ".")}
    try:
        info = await fmp_json("etf/info", params, api_key, PAID_FUND_TTL_SECONDS)
        if not info:
            return None
        try:
            holdings = await fmp_json("etf/holdings", params, api_key, PAID_FUND_TTL_SECONDS)
        except ProviderPlanError:
            holdings = None
        return parse_fmp_fund(symbol, info, holdings)
    except ProviderPlanError, SymbolNotFoundError:
        return None
    except DataFetchError as exc:
        notes.append(f"The fund's profile from Financial Modeling Prep is left out. {exc}")
        return None


def parse_eodhd_fund(symbol: str, payload: Any) -> FundProfile | None:
    """Read EODHD's fundamentals of an ETF (``ETF_Data``) or a mutual fund
    (``MutualFund_Data``); ``None`` when neither describes a fund. EODHD writes an ETF's
    expense ratio as a decimal and its yield and weights as percentages."""
    data = payload if isinstance(payload, dict) else {}
    etf = data.get("ETF_Data")
    fund = data.get("MutualFund_Data")
    if isinstance(etf, dict) and etf:
        holdings = [
            FundHolding(
                symbol=str(row.get("Code") or "").upper() or None,
                name=str(row.get("Name") or row.get("Code") or ""),
                weight=weight,
            )
            for row in (etf.get("Holdings") or etf.get("Top_10_Holdings") or {}).values()
            if isinstance(row, dict)
            and (row.get("Name") or row.get("Code"))
            and (weight := _ratio(row.get("Assets_%"), percent=True))
        ]
        sectors = [
            FundWeight(name=_title(name), weight=weight)
            for name, row in (etf.get("Sector_Weights") or {}).items()
            if isinstance(row, dict) and (weight := _ratio(row.get("Equity_%"), percent=True))
        ]
        holdings.sort(key=lambda row: -row.weight)
        sectors.sort(key=lambda row: -row.weight)
        count = _positive_number(etf.get("Holdings_Count"))
        profile = FundProfile(
            symbol=symbol,
            net_assets=_positive_number(etf.get("TotalAssets")),
            expense_ratio=_ratio(etf.get("NetExpenseRatio"), percent=False),
            dividend_yield=_ratio(etf.get("Yield"), percent=True),
            portfolio_turnover=_ratio(etf.get("AnnualHoldingsTurnover"), percent=False),
            inception_date=_date(etf.get("Inception_Date")),
            sectors=sectors,
            holdings=holdings,
            holdings_count=int(count) if count is not None else len(holdings) or None,
            holdings_source="eodhd" if holdings else None,
            source="eodhd",
        )
    elif isinstance(fund, dict) and fund:
        profile = FundProfile(
            symbol=symbol,
            net_assets=_positive_number(
                fund.get("Portfolio_Net_Assets") or fund.get("Share_Class_Net_Assets")
            ),
            expense_ratio=_ratio(fund.get("Expense_Ratio"), percent=True),
            dividend_yield=_ratio(fund.get("Yield"), percent=True),
            inception_date=_date(fund.get("Inception_Date")),
            source="eodhd",
        )
    else:
        return None
    if profile.expense_ratio is None and profile.net_assets is None and not profile.holdings:
        return None
    return profile


async def _eodhd_fund(symbol: str, notes: list[str]) -> FundProfile | None:
    """The fund's profile from EODHD's fundamentals (a paid plan's); ``None`` without an
    EODHD key, on a plan that refuses them (remembered for the key for a day), or when
    EODHD has none."""
    api_key = eodhd_key()
    if api_key is None:
        return None
    try:
        payload = await eodhd_json(
            f"fundamentals/{eodhd_symbol(symbol)}",
            {"filter": "ETF_Data,MutualFund_Data"},
            api_key,
            PAID_FUND_TTL_SECONDS,
        )
    except ProviderPlanError, SymbolNotFoundError:
        return None
    except DataFetchError as exc:
        notes.append(f"The fund's profile from EODHD is left out. {exc}")
        return None
    return parse_eodhd_fund(symbol, payload)


PAID_FUNDS: tuple[tuple[Provider, Callable[[str, list[str]], Awaitable[FundProfile | None]]], ...]
PAID_FUNDS = (("finnhub", _finnhub_fund), ("fmp", _fmp_fund), ("eodhd", _eodhd_fund))
"""The keys whose paid plans describe funds, in the order they are asked on free plans."""


def _paid_plan_first() -> bool:
    """Whether a paid plan of the user's describes funds with more room than Alpha
    Vantage's, whose free plan allows 25 requests a day."""
    keys = current_provider_keys()
    held = [("alpha_vantage",), *((provider,) for provider, _ in PAID_FUNDS)]
    asked = ask_order([entry for entry in held if getattr(keys, entry[0]) is not None], "funds")
    return bool(asked) and asked[0][0] != "alpha_vantage" and keys.alpha_vantage is not None


async def _keyed_profiles(
    symbol: str, notes: list[str]
) -> tuple[FundProfile | None, FundProfile | None]:
    """The fund's profile from Alpha Vantage and from a paid plan, each ``None`` where it
    was not needed or not had. Alpha Vantage's free one is asked first, and a paid plan
    stands in where it has no costs, as for every mutual fund; a paid plan with more room
    is asked first instead, and Alpha Vantage only for what that one lacks."""
    if _paid_plan_first():
        paid = await _paid_fund(symbol, notes)
        if paid is not None and paid.expense_ratio is not None and paid.holdings:
            return None, paid
        return await _alpha_vantage_profile(symbol, notes), paid
    av = await _alpha_vantage_profile(symbol, notes)
    paid = await _paid_fund(symbol, notes) if av is None or av.expense_ratio is None else None
    return av, paid


async def _paid_fund(symbol: str, notes: list[str]) -> FundProfile | None:
    """The first paid plan's fund profile among Finnhub's, FMP's, and EODHD's, the one with
    the most room first."""
    for _, fetch in ask_order(PAID_FUNDS, "funds"):
        found = await fetch(symbol, notes)
        if found is not None:
            return found
    return None


async def _filing(symbol: str, notes: list[str]) -> FundFiling | None:
    """The fund's latest SEC filing, or ``None``, saying why in ``notes`` when it failed."""
    try:
        return await fetch_fund_filing(symbol)
    except SymbolNotFoundError:
        return None
    except DataFetchError as exc:
        notes.append(f"The fund's holdings from the SEC are left out: {exc}")
        return None


async def _listed_names(known: CompanyFigures) -> list[tuple[str, str]]:
    """(symbol, name) of listed companies: the database's copy of the SEC's list, else the
    list read from the SEC itself, kept for a day."""
    global _listings
    if known.listings:
        return known.listings
    if _listings is None or time.monotonic() - _listings[0] > LISTINGS_TTL_SECONDS:
        try:
            async with edgar_client() as client:
                read = await fetch_listings(client)
        except Exception as exc:  # The names only help match holdings to tickers.
            logger.info("The SEC's list of companies could not be read: %s", exc)
            return [(stock.symbol, stock.name) for stock in known.stocks]
        _listings = (time.monotonic(), [(listing.symbol, listing.name) for listing in read])
    return _listings[1]


def _key(name: str) -> str:
    """A company name reduced for matching: "APPLE INC" and "Apple Inc." alike."""
    return " ".join(_name_words(name))


def _figures(stock: ScreenedStock) -> dict[str, float | None]:
    """A screened stock's figures, by the names :func:`holdings_stats` reads."""
    return {
        field: getattr(stock, field) for field in (*MEAN_FIELDS, *HARMONIC_FIELDS, "market_cap")
    }


async def _finnhub_figures(symbols: list[str]) -> dict[str, dict[str, float | None]]:
    """Figures of ``symbols`` from Finnhub's free basic financials on the user's key, each
    reused for a day; those it fails on are left out."""
    if not symbols or current_provider_keys().finnhub is None:
        return {}
    from app.data.finnhub import cached_get  # It imports this module's neighbors.
    from app.data.screener_metrics import all_in_dollars, parse_screen_metrics

    async def one(symbol: str) -> tuple[str, ProviderScreenMetrics | None]:
        try:
            payload = await cached_get(
                "stock/metric",
                {"symbol": finnhub_symbol(symbol), "metric": "all"},
                None,
                ttl=FINNHUB_FIGURES_TTL_SECONDS,
            )
        except DataFetchError as exc:
            logger.info("No Finnhub figures for %s: %s", symbol, exc)
            return symbol, None
        return symbol, parse_screen_metrics(payload)

    found = await asyncio.gather(*(one(symbol) for symbol in symbols))
    # A foreign company's figures come in its home currency; the market cap is converted.
    converted = await all_in_dollars({symbol: m for symbol, m in found if m is not None})
    return {
        symbol: metrics.model_dump(exclude={"home_listing"})
        for symbol, metrics in converted.items()
    }


async def _weighted(
    profile: FundProfile, stocks: list[tuple[str | None, str, float]], lookups: int
) -> FundProfile:
    """``profile`` with figures weighted from ``stocks``, the fund's stock holdings as
    (ticker or ``None``, name, weight)."""
    try:
        async with get_sessionmaker()() as session:
            known = await company_figures(session)
    except Exception as exc:  # A database outage leaves the figures to Finnhub.
        logger.warning("The screener's figures could not be read: %s", exc)
        known = CompanyFigures(stocks=[], refreshed_at=None, own=False, listings=[])
    screened = {stock.symbol: stock for stock in known.stocks}
    by_name: dict[str, str] = {}
    for symbol, name in [
        *(await _listed_names(known)),
        *((s.symbol, s.name) for s in known.stocks),
    ]:
        by_name.setdefault(_key(name), symbol)
    tickers = [(symbol or by_name.get(_key(name)), weight) for symbol, name, weight in stocks]
    missing = sorted(
        {symbol for symbol, _ in tickers if symbol and symbol not in screened},
        key=lambda symbol: -max(w for s, w in tickers if s == symbol),
    )[:lookups]
    fetched = await _finnhub_figures(missing)
    companies = [
        HeldCompany(
            weight=weight,
            figures=(
                _figures(screened[symbol])
                if symbol in screened
                else fetched.get(symbol) if symbol else None
            ),
            sector=screened[symbol].sector if symbol in screened else None,
        )
        for symbol, weight in tickers
    ]
    stats = holdings_stats(companies)
    if stats is None:
        return profile.model_copy(
            update={
                "notes": [
                    *profile.notes,
                    "The figures of the companies it holds could not be looked up: "
                    + (
                        "add a Finnhub key in Settings, or turn on the nightly screener refresh."
                        if current_provider_keys().finnhub is None
                        else "none were found in your screener or on Finnhub."
                    ),
                ]
            }
        )
    sources = ([] if not any(s in screened for s, _ in tickers) else ["your screener"]) + (
        ["Finnhub"] if fetched else []
    )
    as_of = (
        market_today() if fetched or known.refreshed_at is None else market_day(known.refreshed_at)
    )
    update: dict[str, Any] = {"stats": stats, "stats_as_of": as_of, "stats_sources": sources}
    if not profile.sectors and stats.sectors:
        update["sectors"] = [FundWeight(name=n, weight=w) for n, w in stats.sectors.items()]
    return profile.model_copy(update=update)


async def fetch_fund_profile(symbol: str, lookups: int = FINNHUB_LOOKUPS) -> FundProfile:
    """What the ETF or mutual fund ``symbol`` holds and costs, and the figures weighted
    from the companies it holds; ``lookups`` caps the companies asked of Finnhub.

    Raises:
        ProviderNotConfiguredError: If nothing is found and an Alpha Vantage key would help.
        SymbolNotFoundError: If no source describes ``symbol`` as a fund.
    """
    symbol = symbol.strip().upper()
    notes: list[str] = []
    (av, paid), filing = await asyncio.gather(
        _keyed_profiles(symbol, notes), _filing(symbol, notes)
    )
    if paid is not None:
        notes[:] = [note for note in notes if not note.startswith(AV_COST_NOTES)]
    if av is None and paid is None and filing is None:
        if alpha_vantage_key() is None:
            raise ProviderNotConfiguredError(
                f"The SEC has no holdings filing for {symbol}. Alpha Vantage, whose free plan "
                "serves ETFs' holdings and costs, may: add an Alpha Vantage key in Settings."
            )
        raise SymbolNotFoundError(f"No holdings or costs could be found for {symbol}.")
    profile = av or paid or FundProfile(symbol=symbol, source="sec")
    if av is not None and paid is not None:
        profile = av.model_copy(
            update={
                field: getattr(paid, field)
                for field in (
                    "expense_ratio",
                    "portfolio_turnover",
                    "inception_date",
                    "dividend_yield",
                    "net_assets",
                )
                if getattr(av, field) is None and getattr(paid, field) is not None
            }
            | {"source": f"alpha_vantage, {paid.source}"}
        )
        if not av.sectors and paid.sectors:
            profile = profile.model_copy(update={"sectors": paid.sectors})
        if not av.holdings and paid.holdings:
            profile = profile.model_copy(
                update={
                    field: getattr(paid, field)
                    for field in ("holdings", "holdings_count", "holdings_as_of", "holdings_source")
                }
            )
    stocks: list[tuple[str | None, str, float]]
    if profile.holdings and profile.holdings_source != "sec":
        stocks = [(h.symbol, h.name, h.weight) for h in profile.holdings if h.symbol]
    else:
        stocks = [(None, h.name, h.weight) for h in (filing.stocks if filing else [])]
    if filing is not None:
        update: dict[str, Any] = {
            "net_assets": profile.net_assets or filing.net_assets,
            "asset_mix": [FundWeight(name=n, weight=w) for n, w in filing.asset_mix.items()],
            "bonds": filing.bonds,
            "source": f"{profile.source}, sec" if profile.source != "sec" else "sec",
        }
        if not profile.holdings:
            update |= {
                "holdings": [
                    FundHolding(name=h.name, weight=h.weight, asset_class=h.asset_class)
                    for h in filing.top_holdings
                ],
                "holdings_count": filing.holdings_count,
                "holdings_as_of": filing.as_of,
                "holdings_source": "sec",
            }
        profile = profile.model_copy(update=update)
    profile = profile.model_copy(update={"notes": notes})
    if stocks:
        profile = await _weighted(profile, stocks, lookups)
    elif filing is not None and filing.bonds is not None:
        profile = profile.model_copy(
            update={
                "notes": [
                    *profile.notes,
                    "It holds bonds, not companies, so a company's figures such as P/E do not "
                    "apply: its bonds' coupon, maturity, and issuers are shown instead.",
                ]
            }
        )
    holdings = merge_share_classes(profile.holdings)
    return profile.model_copy(update={"holdings": holdings[:TOP_HOLDINGS]})
