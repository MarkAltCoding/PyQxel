"""Tests for the earnings and IPO calendars, holidays, and market status without Finnhub:
Alpha Vantage's free calendars, FMP's and EODHD's (paid plans, from their documentation),
and the NYSE's rules. Every provider is faked."""

from datetime import date, datetime, timezone
from typing import Any

import pytest
from pydantic import SecretStr

from app.core.credentials import ProviderKeys, use_provider_keys
from app.data import calendars, kept
from app.data.fetcher import ProviderNotConfiguredError, ProviderPlanError

START, END = date(2026, 12, 9), date(2027, 1, 7)

AV_EARNINGS = {
    "rows": [
        {"symbol": "ADBE", "name": "ADOBE INC", "reportDate": "2026-12-10",
         "fiscalDateEnding": "2026-11-30", "estimate": "6.33", "currency": "USD",
         "timeOfTheDay": "post-market"},
        {"symbol": "BRK.B", "name": "BERKSHIRE HATHAWAY INC", "reportDate": "2026-12-20",
         "fiscalDateEnding": "2026-12-31", "estimate": "", "currency": "USD",
         "timeOfTheDay": ""},
        {"symbol": "LATE", "name": "LATER CO", "reportDate": "2027-02-20",
         "fiscalDateEnding": "2026-12-31", "estimate": "1", "currency": "USD",
         "timeOfTheDay": ""},
    ]
}  # fmt: skip
AV_IPOS = {
    "rows": [
        {"symbol": "NEWCO", "name": "NEW CO INC", "ipoDate": "2026-12-15",
         "priceRangeLow": "18", "priceRangeHigh": "20", "currency": "USD", "exchange": "NASDAQ"},
    ]
}  # fmt: skip


@pytest.fixture(autouse=True)
def _no_keys() -> None:
    use_provider_keys(ProviderKeys())


def _keys(**names: str) -> None:
    secrets: dict[str, Any] = {name: SecretStr(value) for name, value in names.items()}
    use_provider_keys(ProviderKeys(**secrets))


def _alpha_vantage(answers: dict[str, Any], asked: list[str]) -> Any:
    async def fake(
        function: str,
        params: dict[str, str],
        api_key: str,
        client: Any = None,
        *,
        keep: bool = True,
    ) -> Any:
        asked.append(function)
        answer = answers.get(function)
        if answer is None:
            raise ProviderPlanError("This is a premium endpoint.")
        return answer

    return fake


@pytest.mark.asyncio
async def test_alpha_vantages_free_calendars_come_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """One request gives every US company's reports for three months: those in the window
    are kept, with Finnhub's hour codes and its hyphenated share classes."""
    asked: list[str] = []
    fmp_asked: list[str] = []

    async def fmp(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        fmp_asked.append(path)
        return []

    monkeypatch.setattr(
        calendars,
        "alpha_vantage_get",
        _alpha_vantage({"EARNINGS_CALENDAR": AV_EARNINGS, "IPO_CALENDAR": AV_IPOS}, asked),
    )
    monkeypatch.setattr(kept, "fmp_get", fmp)
    _keys(alpha_vantage="a", fmp="f")

    events, provider = await calendars.fetch_earnings_stand_in(START, END)
    ipos, ipo_provider = await calendars.fetch_ipos_stand_in(START, END)

    assert provider == ipo_provider == "alpha_vantage"
    assert [(event.symbol, event.hour, event.eps_estimate) for event in events] == [
        ("ADBE", "amc", 6.33),
        ("BRK-B", None, None),
    ]
    assert events[0].name == "Adobe Inc"
    assert [(ipo.symbol, ipo.name, ipo.price, ipo.status) for ipo in ipos] == [
        ("NEWCO", "New Co Inc", "18.00-20.00", "expected")
    ]
    assert asked == ["EARNINGS_CALENDAR", "IPO_CALENDAR"] and fmp_asked == []


@pytest.mark.asyncio
async def test_an_estimate_in_another_currency_is_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alpha Vantage names each estimate's currency: only one in dollars is kept."""
    rows = [
        {"symbol": "TSM", "reportDate": "2026-12-10", "estimate": "5.17", "currency": "USD"},
        {"symbol": "YEN", "reportDate": "2026-12-11", "estimate": "74.1", "currency": "JPY"},
    ]
    monkeypatch.setattr(
        calendars, "alpha_vantage_get", _alpha_vantage({"EARNINGS_CALENDAR": {"rows": rows}}, [])
    )
    _keys(alpha_vantage="a")

    events, _ = await calendars.fetch_earnings_stand_in(START, END)

    assert [(event.symbol, event.eps_estimate) for event in events] == [
        ("TSM", 5.17),
        ("YEN", None),
    ]


@pytest.mark.asyncio
async def test_fmp_and_eodhd_stand_in_when_alpha_vantage_has_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Written from FMP's and EODHD's documentation: FMP's calendar keeps US listings and
    their revenue estimates; EODHD's IPOs give the offer price and the deal's stage."""

    async def fmp(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        if path == "earnings-calendar":
            return [
                {"symbol": "COST", "date": "2026-12-10", "epsActual": None, "epsEstimated": 4.95,
                 "revenueEstimated": 74897050000},
                {"symbol": "SAP.DE", "date": "2026-12-11", "epsEstimated": 1.0},
            ]  # fmt: skip
        raise ProviderPlanError("Restricted Endpoint")

    async def eodhd(path: str, params: dict[str, str], api_key: str, client: Any = None) -> Any:
        assert path == "calendar/ipos" and params == {"from": "2026-12-09", "to": "2027-01-07"}
        return {
            "type": "IPOs",
            "ipos": [
                {"code": "NEWCO.US", "name": "New Co", "exchange": "NASDAQ", "currency": "USD",
                 "start_date": "2026-12-16", "filing_date": "2026-10-01", "price_from": 18,
                 "price_to": 20, "offer_price": 21, "shares": 1000000, "deal_type": "Priced"},
                {"code": "TOKYO.TSE", "name": "Tokyo Co", "exchange": "TSE", "currency": "JPY",
                 "start_date": "2026-12-17", "offer_price": 2100, "shares": 1000000},
            ],
        }  # fmt: skip

    monkeypatch.setattr(calendars, "alpha_vantage_get", _alpha_vantage({}, []))
    monkeypatch.setattr(kept, "fmp_get", fmp)
    monkeypatch.setattr(kept, "eodhd_get", eodhd)
    _keys(alpha_vantage="a", fmp="f", eodhd="e")

    events, provider = await calendars.fetch_earnings_stand_in(START, END)
    ipos, ipo_provider = await calendars.fetch_ipos_stand_in(START, END)

    assert provider == "fmp"
    assert [(event.symbol, event.revenue_estimate) for event in events] == [("COST", 74897050000)]
    assert ipo_provider == "eodhd"
    assert [(ipo.symbol, ipo.price, ipo.status, ipo.value) for ipo in ipos] == [
        ("NEWCO", "21.00", "priced", 21_000_000)
    ]


@pytest.mark.asyncio
async def test_eodhds_earnings_calendar_keeps_us_listings(monkeypatch: pytest.MonkeyPatch) -> None:
    async def eodhd(path: str, params: dict[str, str], api_key: str, client: Any = None) -> Any:
        return {
            "type": "Earnings",
            "earnings": [
                {"code": "ORCL.US", "report_date": "2026-12-15", "date": "2026-11-30",
                 "before_after_market": "AfterMarket", "currency": "USD", "actual": None,
                 "estimate": 1.6},
                {"code": "SAP.XETRA", "report_date": "2026-12-15", "date": "2026-11-30"},
            ],
        }  # fmt: skip

    monkeypatch.setattr(kept, "eodhd_get", eodhd)
    _keys(eodhd="e")

    events, provider = await calendars.fetch_earnings_stand_in(START, END)

    assert provider == "eodhd"
    assert [(event.symbol, event.hour, event.eps_estimate) for event in events] == [
        ("ORCL", "amc", 1.6)
    ]


@pytest.mark.asyncio
async def test_without_any_calendar_key_it_says_which_would_give_them() -> None:
    _keys(tiingo="t")
    with pytest.raises(ProviderNotConfiguredError, match="Finnhub, Alpha Vantage"):
        await calendars.fetch_earnings_stand_in(START, END)


@pytest.mark.asyncio
async def test_when_every_plan_refuses_the_refusal_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(calendars, "alpha_vantage_get", _alpha_vantage({}, []))
    _keys(alpha_vantage="a", fmp="f")
    with pytest.raises(ProviderPlanError):
        await calendars.fetch_ipos_stand_in(START, END)


def test_holidays_and_early_closes_come_from_the_exchanges_rules() -> None:
    holidays = calendars.rule_holidays(date(2026, 11, 20), date(2027, 1, 5))
    assert [(holiday.date, holiday.name, holiday.trading_hours) for holiday in holidays] == [
        (date(2026, 11, 26), "Thanksgiving Day", None),
        (date(2026, 11, 27), "Day after Thanksgiving", "09:30-13:00"),
        (date(2026, 12, 24), "Christmas Eve", "09:30-13:00"),
        (date(2026, 12, 25), "Christmas Day", None),
        (date(2027, 1, 1), "New Year's Day", None),
    ]


@pytest.mark.parametrize(
    ("moment", "is_open", "session", "holiday"),
    [
        (datetime(2026, 12, 9, 15, tzinfo=timezone.utc), True, "regular", None),
        (datetime(2026, 12, 9, 12, tzinfo=timezone.utc), False, "pre-market", None),
        (datetime(2026, 12, 9, 22, tzinfo=timezone.utc), False, "post-market", None),
        (datetime(2026, 12, 10, 3, tzinfo=timezone.utc), False, None, None),
        (datetime(2026, 12, 12, 15, tzinfo=timezone.utc), False, None, None),
        (datetime(2026, 12, 25, 15, tzinfo=timezone.utc), False, None, "Christmas Day"),
        # An early close: the regular session ends at 1 p.m. in New York.
        (datetime(2026, 11, 27, 19, tzinfo=timezone.utc), False, "post-market", None),
    ],
)
def test_the_market_status_comes_from_the_exchanges_hours(
    moment: datetime, is_open: bool, session: str | None, holiday: str | None
) -> None:
    status = calendars.rule_status(moment)
    assert (status.is_open, status.session, status.holiday) == (is_open, session, holiday)
    assert status.as_of == moment


@pytest.mark.parametrize(
    ("moment", "closes", "opens"),
    [
        # Open on a Wednesday: closes at 4 p.m. and next opens Thursday morning.
        (datetime(2026, 12, 9, 16, tzinfo=timezone.utc), "2026-12-09T16:00", "2026-12-10T09:30"),
        # Before the open: the same day's session is the next one.
        (datetime(2026, 12, 9, 13, tzinfo=timezone.utc), None, "2026-12-09T09:30"),
        # Friday evening: the next session is Monday's.
        (datetime(2026, 12, 11, 23, tzinfo=timezone.utc), None, "2026-12-14T09:30"),
        # Christmas Eve closes early, and Christmas Day is a holiday.
        (datetime(2026, 12, 24, 15, tzinfo=timezone.utc), "2026-12-24T13:00", "2026-12-28T09:30"),
    ],
)
def test_regular_hours_give_the_close_and_the_next_open(
    moment: datetime, closes: str | None, opens: str
) -> None:
    from app.stats.schedule import regular_hours

    close, next_open = regular_hours(moment)
    assert (close.strftime("%Y-%m-%dT%H:%M") if close else None) == closes
    assert next_open.strftime("%Y-%m-%dT%H:%M") == opens
