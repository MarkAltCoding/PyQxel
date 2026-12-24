"""Tests for a stock's signals from keys other than Finnhub's: Financial Modeling Prep,
Alpha Vantage, and EODHD fill each part Finnhub cannot give. Every provider is faked; the
paid plans' answers follow each provider's documentation."""

from datetime import date
from typing import Any

import pytest
from pydantic import SecretStr

from app.core.credentials import ProviderKeys, use_provider_keys
from app.data import finnhub, kept, signals
from app.data.fetcher import (
    ProviderLimitError,
    ProviderNotConfiguredError,
    ProviderPlanError,
    SymbolNotFoundError,
    _alpha_vantage_payload,
)
from app.models.signals import InsiderTrade, PriceTarget, RecommendationMonth

TODAY = date(2026, 12, 9)

FMP_GRADES = [
    {
        "symbol": "AAPL",
        "date": "2026-12-01",
        "analystRatingsStrongBuy": 6,
        "analystRatingsBuy": 20,
        "analystRatingsHold": 12,
        "analystRatingsSell": 3,
        "analystRatingsStrongSell": 3,
    },
    {
        "symbol": "AAPL",
        "date": "2026-11-01",
        "analystRatingsStrongBuy": 6,
        "analystRatingsBuy": 20,
        "analystRatingsHold": 14,
        "analystRatingsSell": 3,
        "analystRatingsStrongSell": 3,
    },
]
FMP_EARNINGS = [
    {"symbol": "AAPL", "date": "2027-02-04", "epsActual": None, "epsEstimated": 2.94,
     "revenueActual": None, "revenueEstimated": 156172600000},
    {"symbol": "AAPL", "date": "2026-11-02", "epsActual": 2.05, "epsEstimated": 1.99,
     "revenueActual": 114477000000, "revenueEstimated": 113404200000},
    {"symbol": "AAPL", "date": "2026-07-30", "epsActual": 1.60, "epsEstimated": 1.65},
]  # fmt: skip
FMP_TARGET = [
    {"symbol": "AAPL", "targetHigh": 400, "targetLow": 245, "targetConsensus": 341.03,
     "targetMedian": 352.5}
]  # fmt: skip
AV_INSIDERS = {
    "data": [
        # An open-market sale; Alpha Vantage's "acquisition_or_disposal" is the Form 4 code.
        {"transaction_date": "2026-12-01", "ticker": "AAPL", "executive": "NEWSTEAD, JENNIFER",
         "security_type": "Common Stock", "acquisition_or_disposal": "S", "shares": "2398.0",
         "share_price": "350.93"},
        # Options exercised, then the shares sold: only the sale is an open-market trade.
        {"transaction_date": "2026-11-27", "ticker": "AAPL", "executive": "KHAN, SABIH",
         "security_type": "Common Stock", "acquisition_or_disposal": "M", "shares": "1000.0",
         "share_price": "100.0"},
        {"transaction_date": "2026-11-27", "ticker": "AAPL", "executive": "KHAN, SABIH",
         "security_type": "Common Stock", "acquisition_or_disposal": "S", "shares": "1000.0",
         "share_price": "349.0"},
        # A grant, shares withheld for tax, and a gift.
        {"transaction_date": "2026-11-20", "ticker": "AAPL", "executive": "COOK, TIMOTHY",
         "security_type": "Common Stock", "acquisition_or_disposal": "A", "shares": "5000.0",
         "share_price": "0.0"},
        {"transaction_date": "2026-11-20", "ticker": "AAPL", "executive": "COOK, TIMOTHY",
         "security_type": "Common Stock", "acquisition_or_disposal": "F", "shares": "2000.0",
         "share_price": "348.0"},
        {"transaction_date": "2026-11-16", "ticker": "AAPL", "executive": "LEVINSON, ARTHUR",
         "security_type": "Common Stock", "acquisition_or_disposal": "G", "shares": "500.0",
         "share_price": "0.0"},
        # Restricted stock units, not shares.
        {"transaction_date": "2026-11-19", "ticker": "AAPL", "executive": "COOK, TIMOTHY",
         "security_type": "Restricted Stock Unit", "acquisition_or_disposal": "S",
         "shares": "5000.0", "share_price": "10.0"},
        # A purchase.
        {"transaction_date": "2026-10-15", "ticker": "AAPL", "executive": "LEVINSON, ARTHUR",
         "security_type": "Common Stock", "acquisition_or_disposal": "P", "shares": "100",
         "share_price": "300"},
        # Before the window.
        {"transaction_date": "2026-01-15", "ticker": "AAPL", "executive": "LEVINSON, ARTHUR",
         "security_type": "Common Stock", "acquisition_or_disposal": "P", "shares": "100",
         "share_price": "200"},
    ]
}  # fmt: skip
AV_EARNINGS = {
    "symbol": "MSFT",
    "quarterlyEarnings": [
        {"fiscalDateEnding": "2026-09-30", "reportedDate": "2026-10-28", "reportedEPS": "3.70",
         "estimatedEPS": "3.50", "surprise": "0.2", "surprisePercentage": "5.7",
         "reportTime": "post-market"},
        {"fiscalDateEnding": "2026-06-30", "reportedDate": "2026-07-29", "reportedEPS": "3.40",
         "estimatedEPS": "None", "surprise": "None", "surprisePercentage": "None"},
    ],
}  # fmt: skip
AV_CALENDAR = {
    "rows": [
        {"symbol": "MSFT", "name": "MICROSOFT CORP", "reportDate": "2027-01-27",
         "fiscalDateEnding": "2026-12-31", "estimate": "3.85", "currency": "USD",
         "timeOfTheDay": "post-market"}
    ]
}  # fmt: skip


@pytest.fixture(autouse=True)
def _no_keys() -> None:
    use_provider_keys(ProviderKeys())


def _keys(**names: str) -> None:
    secrets: dict[str, Any] = {name: SecretStr(value) for name, value in names.items()}
    use_provider_keys(ProviderKeys(**secrets))


def _fmp(answers: dict[str, Any], asked: list[str]) -> Any:
    async def fake(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        asked.append(path)
        answer = answers.get(path)
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            raise ProviderPlanError("Restricted Endpoint")
        return answer

    return fake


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
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            raise ProviderPlanError("This is a premium endpoint.")
        return answer

    return fake


@pytest.mark.asyncio
async def test_without_any_key_that_gives_signals_the_route_says_which_to_add() -> None:
    _keys(tiingo="t")
    with pytest.raises(ProviderNotConfiguredError, match="Finnhub key"):
        await signals.fetch_signals("AAPL", TODAY)


@pytest.mark.asyncio
async def test_fmp_and_alpha_vantage_give_every_part_but_insider_sentiment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A free FMP key answers for a large company: monthly ratings, the last reports and
    the next, and the price target, in one request each (the next report comes from the
    same answer as the results). Its insider trades need a paid plan, so Alpha Vantage's
    free ones stand in: open-market purchases and sales alone."""
    fmp_asked: list[str] = []
    av_asked: list[str] = []
    monkeypatch.setattr(
        kept,
        "fmp_get",
        _fmp(
            {
                "grades-historical": FMP_GRADES,
                "earnings": FMP_EARNINGS,
                "price-target-consensus": FMP_TARGET,
            },
            fmp_asked,
        ),
    )
    monkeypatch.setattr(
        signals,
        "alpha_vantage_get",
        _alpha_vantage({"INSIDER_TRANSACTIONS": AV_INSIDERS}, av_asked),
    )
    _keys(fmp="f", alpha_vantage="a")

    found = await signals.fetch_signals("AAPL", TODAY)

    assert found.sources == ["fmp", "alpha_vantage"]
    assert [month.period for month in found.recommendations] == [
        date(2026, 12, 1),
        date(2026, 11, 1),
    ]
    assert found.recommendations[0].buy == 20
    latest = found.earnings[0]
    assert latest.period == date(2026, 11, 2) and latest.actual == 2.05
    assert latest.surprise == pytest.approx(0.06)
    assert latest.surprise_percent == pytest.approx(0.06 / 1.99)
    assert found.next_earnings is not None and found.next_earnings.date == date(2027, 2, 4)
    assert found.next_earnings.eps_estimate == 2.94
    assert found.price_target == PriceTarget(mean=341.03, median=352.5, high=400, low=245)
    assert [(trade.name, trade.code, trade.shares) for trade in found.insider_trades] == [
        ("Newstead, Jennifer", "S", -2398.0),
        ("Khan, Sabih", "S", -1000.0),
        ("Levinson, Arthur", "P", 100.0),
    ]
    assert found.insider_window is not None
    assert sorted(fmp_asked) == [
        "earnings",
        "grades-historical",
        "insider-trading/search",
        "price-target-consensus",
    ]
    assert av_asked == ["INSIDER_TRANSACTIONS"]
    assert found.notice is not None
    assert "insider sentiment, which a Finnhub key would give" in found.notice


@pytest.mark.asyncio
async def test_alpha_vantage_alone_gives_earnings_and_the_next_report_for_any_company(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A free FMP plan refuses a company outside its sample; Alpha Vantage's free
    earnings and earnings calendar answer instead, and its paid overview is not had."""
    fmp_asked: list[str] = []
    av_asked: list[str] = []
    refused = ProviderPlanError("Special Endpoint: this symbol is not available")
    monkeypatch.setattr(
        kept,
        "fmp_get",
        _fmp(
            {
                "grades-historical": refused,
                "earnings": refused,
                "price-target-consensus": refused,
            },
            fmp_asked,
        ),
    )
    monkeypatch.setattr(
        signals,
        "alpha_vantage_get",
        _alpha_vantage(
            {
                "EARNINGS": AV_EARNINGS,
                "EARNINGS_CALENDAR": AV_CALENDAR,
                "INSIDER_TRANSACTIONS": {"data": []},
            },
            av_asked,
        ),
    )
    _keys(fmp="f", alpha_vantage="a")

    found = await signals.fetch_signals("MSFT", TODAY)

    assert found.sources == ["alpha_vantage"]
    assert [quarter.period for quarter in found.earnings] == [
        date(2026, 9, 30),
        date(2026, 6, 30),
    ]
    assert found.earnings[0].surprise == pytest.approx(0.2)
    assert found.earnings[1].estimate is None and found.earnings[1].surprise is None
    assert found.next_earnings is not None
    assert (found.next_earnings.date, found.next_earnings.hour) == (date(2027, 1, 27), "amc")
    assert found.recommendations == [] and found.price_target is None
    # No trades in the window is an answer, so nothing is said to be missing for them.
    assert found.insider_trades == [] and found.insider_window is not None
    assert found.notice is not None
    assert "analyst ratings, which your keys' plans do not give for this stock" in found.notice
    assert "insider trades" not in found.notice


@pytest.mark.asyncio
async def test_a_free_finnhub_plans_missing_price_target_comes_from_fmp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finnhub's answers stand, even empty ones; only what it cannot give is asked of the
    others."""
    fmp_asked: list[str] = []

    async def fake_parts(symbol: str, today: date, client: Any = None) -> finnhub.SignalParts:
        return finnhub.SignalParts(
            recommendations=[],
            earnings=[],
            next_earnings=None,
            next_earnings_known=True,
            insider_trades=[],
            insider_sentiment=[],
            price_target=None,
            reasons={},
        )

    monkeypatch.setattr(finnhub, "fetch_signal_parts", fake_parts)
    monkeypatch.setattr(kept, "fmp_get", _fmp({"price-target-consensus": FMP_TARGET}, fmp_asked))
    _keys(finnhub="fh", fmp="f")

    found = await signals.fetch_signals("AAPL", TODAY)

    assert fmp_asked == ["price-target-consensus"]
    assert found.sources == ["finnhub", "fmp"]
    assert found.price_target is not None and found.price_target.mean == 341.03
    assert found.notice is None


@pytest.mark.asyncio
async def test_a_part_finnhubs_plan_refuses_comes_from_another_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fmp_asked: list[str] = []

    async def fake_parts(symbol: str, today: date, client: Any = None) -> finnhub.SignalParts:
        return finnhub.SignalParts(
            recommendations=None,
            earnings=[],
            next_earnings=None,
            next_earnings_known=True,
            insider_trades=[],
            insider_sentiment=[],
            price_target=None,
            reasons={"analyst ratings": "your Finnhub plan does not cover analyst ratings"},
        )

    monkeypatch.setattr(finnhub, "fetch_signal_parts", fake_parts)
    monkeypatch.setattr(kept, "fmp_get", _fmp({"grades-historical": FMP_GRADES}, fmp_asked))
    _keys(finnhub="fh", fmp="f")

    found = await signals.fetch_signals("AAPL", TODAY)

    assert sorted(fmp_asked) == ["grades-historical", "price-target-consensus"]
    assert len(found.recommendations) == 2
    assert found.notice is None


@pytest.mark.asyncio
async def test_a_paid_eodhd_plan_gives_ratings_target_earnings_and_insiders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Written from EODHD's documentation: the fundamentals' ``AnalystRatings``, the
    earnings calendar for the company, and its insider transactions."""
    asked: list[str] = []

    async def fake_eodhd(
        path: str, params: dict[str, str], api_key: str, client: Any = None
    ) -> Any:
        asked.append(path)
        if path == "fundamentals/AAPL.US":
            assert params == {"filter": "AnalystRatings"}
            return {"Rating": 4.1, "TargetPrice": 330.5, "StrongBuy": 20, "Buy": 9, "Hold": 10,
                    "Sell": 1, "StrongSell": 2}  # fmt: skip
        if path == "calendar/earnings":
            assert params["symbols"] == "AAPL.US"
            return {
                "type": "Earnings",
                "earnings": [
                    {"code": "AAPL.US", "report_date": "2027-01-29", "date": "2026-12-31",
                     "before_after_market": "AfterMarket", "currency": "USD", "actual": None,
                     "estimate": 2.9},
                    {"code": "AAPL.US", "report_date": "2026-10-30", "date": "2026-09-30",
                     "before_after_market": "AfterMarket", "currency": "USD", "actual": 2.05,
                     "estimate": 2.0, "difference": 0.05, "percent": 2.5},
                ],
            }  # fmt: skip
        if path == "insider-transactions":
            assert params["code"] == "AAPL.US"
            return [
                {"code": "AAPL", "date": "2026-12-03", "reportDate": "2026-12-03",
                 "ownerName": "Jennifer Newstead", "transactionDate": "2026-12-01",
                 "transactionCode": "S", "transactionAmount": 2398, "transactionPrice": 350.93,
                 "transactionAcquiredDisposed": "D"},
                {"code": "AAPL", "date": "2026-11-21", "ownerName": "Tim Cook",
                 "transactionDate": "2026-11-20", "transactionCode": "A",
                 "transactionAmount": 5000, "transactionPrice": 0,
                 "transactionAcquiredDisposed": "A"},
            ]  # fmt: skip
        raise SymbolNotFoundError(path)

    monkeypatch.setattr(kept, "eodhd_get", fake_eodhd)
    _keys(eodhd="e")

    found = await signals.fetch_signals("AAPL", TODAY)

    assert found.sources == ["eodhd"]
    assert found.recommendations == [
        RecommendationMonth(
            period=date(2026, 12, 1), strong_buy=20, buy=9, hold=10, sell=1, strong_sell=2
        )
    ]
    assert found.price_target == PriceTarget(mean=330.5)
    assert [quarter.period for quarter in found.earnings] == [date(2026, 9, 30)]
    assert found.next_earnings is not None
    assert (found.next_earnings.date, found.next_earnings.hour) == (date(2027, 1, 29), "amc")
    assert found.insider_trades == [
        InsiderTrade(
            name="Jennifer Newstead",
            transaction_date=date(2026, 12, 1),
            filing_date=date(2026, 12, 3),
            code="S",
            shares=-2398.0,
            price=350.93,
            value=-2398.0 * 350.93,
        )
    ]
    # The ratings and the target share one fundamentals request.
    assert asked.count("fundamentals/AAPL.US") == 1


def test_alpha_vantages_csv_answers_become_rows() -> None:
    text = "symbol,name,reportDate\nMSFT,MICROSOFT CORP,2027-01-27\n"
    assert _alpha_vantage_payload(text) == {
        "rows": [{"symbol": "MSFT", "name": "MICROSOFT CORP", "reportDate": "2027-01-27"}]
    }
    assert _alpha_vantage_payload('{"Information": "x"}') == {"Information": "x"}
    with pytest.raises(ValueError):
        _alpha_vantage_payload("not an answer")


def test_the_estimate_counts_the_first_key_for_each_part_and_shared_answers_once() -> None:
    _keys(fmp="f", alpha_vantage="a")
    # Ratings, earnings (which also give the next report), insider trades, the target.
    assert signals.stand_in_requests("AAPL", None) == {"fmp": 4}
    _keys(eodhd="e")
    # Fundamentals (ratings and target), the earnings calendar, insider trades.
    assert signals.stand_in_requests("AAPL", None) == {"eodhd": 3}
    _keys(finnhub="fh", fmp="f")
    assert signals.stand_in_requests("AAPL", True) == {"fmp": 1}
    assert signals.stand_in_requests("AAPL", False) == {}


@pytest.mark.asyncio
async def test_a_part_left_out_for_a_used_up_limit_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    async def used_up(*args: Any, **kwargs: Any) -> Any:
        raise ProviderLimitError("Your Financial Modeling Prep plan's limit was reached.", "fmp")

    monkeypatch.setattr(signals, "fmp_recommendations", used_up)
    monkeypatch.setattr(signals, "fmp_earnings", used_up)
    monkeypatch.setattr(signals, "fmp_next_earnings", used_up)
    monkeypatch.setattr(signals, "fmp_insider_trades", used_up)
    monkeypatch.setattr(signals, "fmp_price_target", used_up)
    _keys(fmp="fmp-key-1234")

    notice = (await signals.fetch_signals("AAPL", date(2026, 12, 24))).notice

    assert notice is not None and "do not give" not in notice
    assert "analyst ratings, since your Financial Modeling Prep plan's limit was reached" in notice
