"""The earnings and IPO calendars, market holidays, and whether the market is open, for an
account without Finnhub, whose free plan gives them all (:mod:`app.data.markets`).

- Earnings reports: Alpha Vantage's earnings calendar (``EARNINGS_CALENDAR``, free, every
  US company for three months in one request, tested December 9, 2026), then Financial
  Modeling Prep's (``earnings-calendar``: its free plan lists only its sample of large
  companies; a paid plan every company, with revenue estimates), then EODHD's
  (``calendar/earnings``, a paid plan).
- IPOs: Alpha Vantage's IPO calendar (``IPO_CALENDAR``, free), then FMP's
  (``ipos-calendar``, a paid plan), then EODHD's (``calendar/ipos``, a paid plan).
- Market holidays and whether the market is open: worked out from the NYSE's rules
  (:mod:`app.stats.schedule`), with no key.

The paid plans' answers are written from each provider's documentation and untested
against paid keys. Answers are kept for :data:`CALENDAR_TTL_SECONDS`, under a hash of the
key, so they are served only to the key's owner.
"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime
from typing import Any

from app.core.text import listed, with_article
from app.data.fetcher import (
    ask_order,
    PROVIDER_NAMES,
    DataFetchError,
    Provider,
    ProviderNotConfiguredError,
    ProviderPlanError,
    alpha_vantage_get,
    alpha_vantage_key,
    alpha_vantage_number,
    eodhd_key,
    fmp_key,
)
from app.data.kept import eodhd_json, fmp_json
from app.models.markets import EarningsEvent, IpoEvent, MarketHoliday, MarketStatus
from app.stats.schedule import early_closes, market_session, nyse_holiday_names

logger = logging.getLogger(__name__)

CALENDAR_TTL_SECONDS: float = 6 * 60 * 60
"""How long a calendar is reused, as Finnhub's are."""
EARNINGS_PROVIDERS: tuple[Provider, ...] = ("alpha_vantage", "fmp", "eodhd")
"""The keys asked for the earnings calendar without Finnhub, in order on free plans."""
IPO_PROVIDERS: tuple[Provider, ...] = ("alpha_vantage", "fmp", "eodhd")
"""The keys asked for the IPO calendar without Finnhub, in order on free plans."""
AV_HOURS: dict[str, str] = {"pre-market": "bmo", "post-market": "amc"}
"""Alpha Vantage's time of day of a report, as Finnhub's hour codes."""
EODHD_HOURS: dict[str, str] = {"beforemarket": "bmo", "aftermarket": "amc"}
"""EODHD's time of day of a report, lowercased without spaces, as Finnhub's hour codes."""
EARLY_CLOSE_HOURS: str = "09:30-13:00"
"""The shortened session of an early close, as Finnhub writes it."""


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return alpha_vantage_number(value)


def _text(value: object) -> str | None:
    text = " ".join(str(value).split()) if isinstance(value, (str, int, float)) else ""
    return text or None


def _rows(payload: Any, key: str | None = None) -> list[dict[str, Any]]:
    rows = payload.get(key) if key is not None and isinstance(payload, dict) else payload
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _dollar_estimate(row: dict[str, Any]) -> float | None:
    """A row's estimate of earnings per share, unless the row says it is in a currency other
    than the dollar. Alpha Vantage and EODHD name it; Alpha Vantage's were all in dollars,
    for foreign companies too, on December 24, 2026."""
    currency = (_text(row.get("currency")) or "USD").upper()
    return _number(row.get("estimate")) if currency == "USD" else None


def _us_code(code: object) -> str | None:
    """An EODHD code's US ticker (``AAPL`` for ``AAPL.US``); ``None`` for one abroad."""
    text = str(code or "").upper()
    ticker, _, exchange = text.rpartition(".")
    if not ticker or exchange != "US":
        return None
    return ticker.replace(".", "-")


def _name(value: object) -> str | None:
    name = _text(value)
    return name.title() if name is not None and name.isupper() else name


# Earnings


async def _av_earnings(start: date, end: date, api_key: str) -> list[EarningsEvent]:
    payload = await alpha_vantage_get("EARNINGS_CALENDAR", {"horizon": "3month"}, api_key)
    events = []
    for row in _rows(payload, "rows"):
        symbol, day = _text(row.get("symbol")), _day(row.get("reportDate"))
        if symbol is None or day is None or not start <= day <= end:
            continue
        events.append(
            EarningsEvent(
                symbol=symbol.replace(".", "-"),
                name=_name(row.get("name")),
                date=day,
                hour=AV_HOURS.get(str(row.get("timeOfTheDay") or "").strip().lower()),
                eps_estimate=_dollar_estimate(row),
            )
        )
    return events


async def _fmp_earnings(start: date, end: date, api_key: str) -> list[EarningsEvent]:
    payload = await fmp_json(
        "earnings-calendar",
        {"from": start.isoformat(), "to": end.isoformat()},
        api_key,
        CALENDAR_TTL_SECONDS,
    )
    events = []
    for row in _rows(payload):
        symbol, day = _text(row.get("symbol")), _day(row.get("date"))
        if symbol is None or day is None or not start <= day <= end or "." in symbol:
            # A symbol with a suffix is a listing abroad (FMP's SAP.DE).
            continue
        events.append(
            EarningsEvent(
                symbol=symbol,
                date=day,
                eps_estimate=_number(row.get("epsEstimated")),
                revenue_estimate=_number(row.get("revenueEstimated")),
            )
        )
    return events


async def _eodhd_earnings(start: date, end: date, api_key: str) -> list[EarningsEvent]:
    payload = await eodhd_json(
        "calendar/earnings",
        {"from": start.isoformat(), "to": end.isoformat()},
        api_key,
        CALENDAR_TTL_SECONDS,
    )
    events = []
    for row in _rows(payload, "earnings"):
        symbol, day = _us_code(row.get("code")), _day(row.get("report_date"))
        if symbol is None or day is None or not start <= day <= end:
            continue
        hour = str(row.get("before_after_market") or "").replace(" ", "").lower()
        events.append(
            EarningsEvent(
                symbol=symbol,
                date=day,
                hour=EODHD_HOURS.get(hour),
                eps_estimate=_dollar_estimate(row),
            )
        )
    return events


# IPOs


def _price_range(low: float | None, high: float | None) -> str | None:
    if low is None and high is None:
        return None
    if low is None or high is None or low == high:
        return f"{low if low is not None else high:.2f}"
    return f"{low:.2f}-{high:.2f}"


async def _av_ipos(start: date, end: date, api_key: str) -> list[IpoEvent]:
    payload = await alpha_vantage_get("IPO_CALENDAR", {}, api_key)
    ipos = []
    for row in _rows(payload, "rows"):
        day, name = _day(row.get("ipoDate")), _name(row.get("name"))
        if day is None or name is None or not start <= day <= end:
            continue
        ipos.append(
            IpoEvent(
                date=day,
                symbol=_text(row.get("symbol")),
                name=name,
                exchange=_text(row.get("exchange")),
                price=_price_range(
                    _number(row.get("priceRangeLow")), _number(row.get("priceRangeHigh"))
                ),
                status="expected",
            )
        )
    return ipos


async def _fmp_ipos(start: date, end: date, api_key: str) -> list[IpoEvent]:
    payload = await fmp_json(
        "ipos-calendar",
        {"from": start.isoformat(), "to": end.isoformat()},
        api_key,
        CALENDAR_TTL_SECONDS,
    )
    ipos = []
    for row in _rows(payload):
        day, name = _day(row.get("date")), _name(row.get("company"))
        if day is None or name is None or not start <= day <= end:
            continue
        shares = _number(row.get("shares"))
        ipos.append(
            IpoEvent(
                date=day,
                symbol=_text(row.get("symbol")),
                name=name,
                exchange=_text(row.get("exchange")),
                shares=shares,
                price=_text(row.get("priceRange")),
                status=(_text(row.get("actions")) or "").lower() or None,
                value=_number(row.get("marketCap")) or None,
            )
        )
    return ipos


async def _eodhd_ipos(start: date, end: date, api_key: str) -> list[IpoEvent]:
    payload = await eodhd_json(
        "calendar/ipos",
        {"from": start.isoformat(), "to": end.isoformat()},
        api_key,
        CALENDAR_TTL_SECONDS,
    )
    ipos = []
    for row in _rows(payload, "ipos"):
        day = _day(row.get("start_date") or row.get("filing_date"))
        name = _name(row.get("name"))
        if day is None or name is None or not start <= day <= end:
            continue
        code = str(row.get("code") or "")
        if (_text(row.get("currency")) or "USD").upper() != "USD":
            continue  # An offering abroad, whose price and value are not in dollars.
        offer = _number(row.get("offer_price"))
        shares = _number(row.get("shares"))
        price = (
            f"{offer:.2f}"
            if offer
            else _price_range(_number(row.get("price_from")), _number(row.get("price_to")))
        )
        ipos.append(
            IpoEvent(
                date=day,
                symbol=code.rpartition(".")[0] or code or None,
                name=name,
                exchange=_text(row.get("exchange")),
                shares=shares or None,
                price=price,
                status=(_text(row.get("deal_type")) or "").lower() or None,
                value=offer * shares if offer and shares else None,
            )
        )
    return ipos


Fetch = Callable[[date, date, str], Awaitable[list[Any]]]

EARNINGS_FETCHES: dict[Provider, Fetch] = {
    "alpha_vantage": _av_earnings,
    "fmp": _fmp_earnings,
    "eodhd": _eodhd_earnings,
}
IPO_FETCHES: dict[Provider, Fetch] = {
    "alpha_vantage": _av_ipos,
    "fmp": _fmp_ipos,
    "eodhd": _eodhd_ipos,
}


def _keys() -> dict[Provider, str | None]:
    return {"alpha_vantage": alpha_vantage_key(), "fmp": fmp_key(), "eodhd": eodhd_key()}


def asked_first(order: Sequence[Provider]) -> list[Provider]:
    """Those of ``order`` the user has a key for, in the order to ask them."""
    keys = _keys()
    held = [(provider,) for provider in order if keys.get(provider)]
    return [provider for (provider,) in ask_order(held, "calendar")]


async def _first(
    what: str, order: tuple[Provider, ...], fetches: dict[Provider, Fetch], start: date, end: date
) -> tuple[list[Any], Provider]:
    """The first of the user's keys in ``order`` to answer ``what``, and which it was.

    Raises:
        ProviderNotConfiguredError: If the user has none of the keys.
        DataFetchError: If every key's plan refused or failed.
    """
    keys = _keys()
    tried = asked_first(order)
    if not tried:
        names = [PROVIDER_NAMES[provider] for provider in ("finnhub", *order)]
        raise ProviderNotConfiguredError(f"{what} need {with_article(listed(names, 'or'))} key.")
    failure: DataFetchError | None = None
    for provider in tried:
        api_key = keys[provider]
        assert api_key is not None
        try:
            return await fetches[provider](start, end, api_key), provider
        except ProviderNotConfiguredError, ProviderPlanError:
            continue
        except DataFetchError as exc:
            logger.info("%s from %s could not be fetched: %s", what, provider, exc)
            failure = exc
    if failure is not None:
        raise failure
    raise ProviderPlanError(f"Your keys' plans do not give {what.lower()}.")


async def fetch_earnings_stand_in(start: date, end: date) -> tuple[list[EarningsEvent], Provider]:
    """Every US company's earnings reports from ``start`` to ``end``, by date, from the
    first key that gives them, and which it was.

    Raises:
        ProviderNotConfiguredError: Without any of the keys.
        DataFetchError: If none of the keys' plans gives them.
    """
    events, provider = await _first(
        "Earnings reports", EARNINGS_PROVIDERS, EARNINGS_FETCHES, start, end
    )
    unique = {(event.symbol, event.date): event for event in events}
    return sorted(unique.values(), key=lambda event: (event.date, event.symbol)), provider


async def fetch_ipos_stand_in(start: date, end: date) -> tuple[list[IpoEvent], Provider]:
    """IPOs from ``start`` to ``end``, by date, from the first key that gives them, and
    which it was.

    Raises:
        ProviderNotConfiguredError: Without any of the keys.
        DataFetchError: If none of the keys' plans gives them.
    """
    ipos, provider = await _first("IPOs", IPO_PROVIDERS, IPO_FETCHES, start, end)
    return sorted(ipos, key=lambda ipo: ipo.date), provider


def _early_close_name(day: date) -> str:
    """The day an early close falls on, named as the calendar shows it beside "early
    close": the day before Independence Day, the day after Thanksgiving, or Christmas Eve."""
    if day.month == 7:
        return "Day before Independence Day"
    if day.month == 11:
        return "Day after Thanksgiving"
    return "Christmas Eve"


def rule_holidays(start: date, end: date) -> list[MarketHoliday]:
    """The NYSE's holidays and early closes from ``start`` to ``end``, from its rules."""
    holidays = []
    for year in range(start.year, end.year + 1):
        holidays += [
            MarketHoliday(date=day, name=name) for day, name in nyse_holiday_names(year).items()
        ]
        holidays += [
            MarketHoliday(date=day, name=_early_close_name(day), trading_hours=EARLY_CLOSE_HOURS)
            for day in early_closes(year)
        ]
    return sorted(
        (holiday for holiday in holidays if start <= holiday.date <= end),
        key=lambda holiday: holiday.date,
    )


def rule_status(now: datetime) -> MarketStatus:
    """Whether US exchanges are trading at ``now``, from the NYSE's rules and hours."""
    is_open, session, holiday = market_session(now)
    return MarketStatus(is_open=is_open, session=session, holiday=holiday, as_of=now)
