"""A company's key metrics from FMP (its free plan for large companies), EODHD, or Alpha
Vantage (paid plans) where Finnhub cannot give them. FMP's answers follow its free plan's
of December 9, 2026; EODHD's and Alpha Vantage's paid ones follow their documentation."""

import asyncio
from collections.abc import Iterable
from typing import Any

import pytest
from pydantic import SecretStr

from app.core.credentials import ProviderKeys, use_provider_keys
from app.data import finnhub, keyed_metrics, kept
from app.data.fetcher import ProviderLimitError, ProviderNotConfiguredError, ProviderPlanError
from app.models.metrics import CompanyMetrics, KeyMetrics

FMP_KEY_METRICS = [
    {"symbol": "AAPL", "marketCap": 5145125410000, "enterpriseValueTTM": 5188931410000,
     "evToSalesTTM": 10.84, "evToEBITDATTM": 30.05, "returnOnEquityTTM": 1.276,
     "returnOnAssetsTTM": 0.327, "returnOnInvestedCapitalTTM": 0.532}
]  # fmt: skip
FMP_RATIOS = [
    {"symbol": "AAPL", "grossProfitMarginTTM": 0.4879, "operatingProfitMarginTTM": 0.3301,
     "netProfitMarginTTM": 0.276, "currentRatioTTM": 1.023, "quickRatioTTM": 0.938,
     "priceToEarningsRatioTTM": 39.3, "priceToEarningsGrowthRatioTTM": 1.92,
     "priceToBookRatioTTM": 46.0, "priceToSalesRatioTTM": 10.75,
     "priceToFreeCashFlowRatioTTM": 37.8, "debtToEquityRatioTTM": 0.715,
     "dividendYieldTTM": 0.0039, "dividendPayoutRatioTTM": 0.15,
     "interestCoverageRatioTTM": 0}
]  # fmt: skip


@pytest.fixture(autouse=True)
def _no_keys() -> None:
    use_provider_keys(ProviderKeys())


def _keys(**names: str) -> None:
    secrets: dict[str, Any] = {name: SecretStr(value) for name, value in names.items()}
    use_provider_keys(ProviderKeys(**secrets))


def test_fmps_free_metrics_stand_in_without_finnhub(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    async def fake_fmp(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        asked.append(path)
        return {"key-metrics-ttm": FMP_KEY_METRICS, "ratios-ttm": FMP_RATIOS}[path]

    monkeypatch.setattr(kept, "fmp_get", fake_fmp)
    _keys(fmp="f")

    found = asyncio.run(keyed_metrics.fetch_company_metrics("AAPL"))

    assert found.source == "fmp" and found.peers == []
    assert sorted(asked) == ["key-metrics-ttm", "ratios-ttm"]
    metrics = found.metrics
    assert metrics.market_cap == 5145125410000 and metrics.pe_ttm == 39.3
    assert metrics.gross_margin_ttm == 0.4879 and metrics.roe_ttm == 1.276
    assert metrics.dividend_yield == 0.0039 and metrics.debt_to_equity == 0.715
    # A company with no interest expense gets no coverage, not a coverage of zero.
    assert metrics.interest_coverage_ttm is None


def test_fmps_per_share_figures_of_a_foreign_company_are_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FMP reads a foreign company's statements in the currency it reports in, which its
    answer does not name: the ratios stand, and the amounts are left out."""

    async def fake_fmp(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        return {"key-metrics-ttm": FMP_KEY_METRICS, "ratios-ttm": FMP_RATIOS}[path]

    async def foreign(symbols: Iterable[str]) -> dict[str, str]:
        return {symbol: "TWD" for symbol in symbols}

    monkeypatch.setattr(kept, "fmp_get", fake_fmp)
    _keys(fmp="f")
    ours = asyncio.run(keyed_metrics.fetch_company_metrics("TSM")).metrics
    monkeypatch.setattr(keyed_metrics, "foreign_currencies", foreign)

    metrics = asyncio.run(keyed_metrics.fetch_company_metrics("TSM")).metrics

    left_out = {*finnhub.HOME_SHARE_FIELDS, "enterprise_value"}
    assert ours.enterprise_value is not None
    assert metrics == ours.model_copy(update=dict.fromkeys(left_out))


def test_a_paid_eodhd_plan_stands_in_after_fmps_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refused(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        raise ProviderPlanError("Special Endpoint: this symbol is not available")

    async def fake_eodhd(
        path: str, params: dict[str, str], api_key: str, client: Any = None
    ) -> Any:
        assert path == "fundamentals/AEHR.US"
        assert params == {"filter": "Highlights,Valuation,Technicals"}
        return {
            "Highlights": {"MarketCapitalization": 900000000, "PERatio": 30.1,
                           "ProfitMargin": 0.12, "DividendYield": 0, "EarningsShare": 0.5,
                           "QuarterlyRevenueGrowthYOY": -0.2},
            "Valuation": {"TrailingPE": 31.0, "ForwardPE": 25.0, "PriceBookMRQ": 4.2,
                          "EnterpriseValue": 850000000},
            "Technicals": {"Beta": 1.9, "52WeekHigh": 40.0, "52WeekLow": 10.0},
        }  # fmt: skip

    monkeypatch.setattr(kept, "fmp_get", refused)
    monkeypatch.setattr(kept, "eodhd_get", fake_eodhd)
    _keys(fmp="f", eodhd="e")

    found = asyncio.run(keyed_metrics.fetch_company_metrics("AEHR"))

    assert found.source == "eodhd"
    metrics = found.metrics
    assert (metrics.pe_ttm, metrics.forward_pe, metrics.beta) == (31.0, 25.0, 1.9)
    assert (metrics.week_52_high, metrics.week_52_low) == (40.0, 10.0)
    assert metrics.revenue_growth_ttm == -0.2 and metrics.dividend_yield == 0


def test_alpha_vantages_paid_overview_reads_its_strings() -> None:
    metrics = keyed_metrics.alpha_vantage_metrics(
        {"MarketCapitalization": "3000000000", "PERatio": "None", "TrailingPE": "25.5",
         "Beta": "1.1", "52WeekHigh": "200", "52WeekLow": "-", "DividendYield": "0.012",
         "ProfitMargin": "0.2"}  # fmt: skip
    )
    assert metrics == KeyMetrics(
        market_cap=3e9, pe_ttm=25.5, beta=1.1, week_52_high=200.0, dividend_yield=0.012,
        net_margin_ttm=0.2,
    )  # fmt: skip


def test_finnhubs_answer_comes_first_and_its_refusal_is_kept_when_no_key_stands_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def finnhub_metrics(symbol: str, client: Any = None) -> CompanyMetrics:
        return CompanyMetrics(symbol=symbol, metrics=KeyMetrics(pe_ttm=20.0), peers=["MSFT"])

    monkeypatch.setattr(finnhub, "fetch_company_metrics", finnhub_metrics)
    _keys(finnhub="fh", fmp="f")
    assert asyncio.run(keyed_metrics.fetch_company_metrics("AAPL")).source == "finnhub"

    _keys(tiingo="t")

    async def no_key(symbol: str, client: Any = None) -> CompanyMetrics:
        raise ProviderNotConfiguredError("Add a Finnhub key.")

    monkeypatch.setattr(finnhub, "fetch_company_metrics", no_key)
    with pytest.raises(ProviderNotConfiguredError):
        asyncio.run(keyed_metrics.fetch_company_metrics("AAPL"))


def test_a_used_up_limit_is_not_called_a_plan_that_lacks_the_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def used_up(*args: Any, **kwargs: Any) -> Any:
        raise ProviderLimitError("Your Financial Modeling Prep plan's limit was reached.", "fmp")

    monkeypatch.setattr(keyed_metrics, "_fmp", used_up)
    _keys(fmp="fmp-key-1234")

    with pytest.raises(ProviderLimitError, match="limit was reached"):
        asyncio.run(keyed_metrics.fetch_company_metrics("AAPL"))
