"""Fund costs and holdings from a paid Financial Modeling Prep or EODHD plan, where Alpha
Vantage has none and Finnhub's plan gives none. The answers follow each provider's
documentation; untested against paid keys."""

import asyncio
from typing import Any

import pytest

from app.data import funds, kept
from app.data.fetcher import ProviderPlanError

FMP_INFO = [
    {
        "symbol": "VFIAX",
        "name": "Vanguard 500 Index Fund Admiral Shares",
        "expenseRatio": 0.04,
        "assetsUnderManagement": 1.4e12,
        "inceptionDate": "2000-11-13",
        "holdingsCount": 504,
        "sectorsList": [
            {"industry": "Technology", "exposure": 33.5},
            {"industry": "Healthcare", "exposure": 9.25},
        ],
    }
]
FMP_HOLDINGS = [
    {"symbol": "VFIAX", "asset": "MSFT", "name": "MICROSOFT CORP", "weightPercentage": 6.5,
     "updatedAt": "2026-11-30 05:00:00"},
    {"symbol": "VFIAX", "asset": "NVDA", "name": "NVIDIA CORP", "weightPercentage": 7.25,
     "updatedAt": "2026-11-30 05:00:00"},
]  # fmt: skip
EODHD_ETF = {
    "ETF_Data": {
        "Inception_Date": "2010-09-07",
        "NetExpenseRatio": "0.00030",
        "TotalAssets": "1189032000000",
        "Yield": "1.21",
        "Holdings_Count": 504,
        "Sector_Weights": {
            "Technology": {"Equity_%": "33.10", "Relative_to_Category": "30"},
            "Healthcare": {"Equity_%": "9.50"},
        },
        "Holdings": {
            "AAPL.US": {"Code": "AAPL", "Exchange": "US", "Name": "Apple Inc", "Assets_%": 6.8},
            "NVDA.US": {"Code": "NVDA", "Exchange": "US", "Name": "NVIDIA Corp", "Assets_%": 7.3},
        },
    },
    "MutualFund_Data": None,
}
EODHD_MUTUAL = {
    "ETF_Data": None,
    "MutualFund_Data": {
        "Inception_Date": "2000-11-13",
        "Expense_Ratio": "0.04",
        "Portfolio_Net_Assets": "1400000000000",
        "Yield": "1.2",
    },
}


def test_a_paid_fmp_plan_gives_a_mutual_funds_costs_sectors_and_holdings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    async def fake_fmp(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        asked.append(path)
        assert params == {"symbol": "VFIAX"}
        return {"etf/info": FMP_INFO, "etf/holdings": FMP_HOLDINGS}[path]

    monkeypatch.setattr(funds, "finnhub_key", lambda: None)
    monkeypatch.setattr(funds, "fmp_key", lambda: "fmp-key")
    monkeypatch.setattr(kept, "fmp_get", fake_fmp)

    found = asyncio.run(funds._paid_fund("VFIAX", []))

    assert found is not None and asked == ["etf/info", "etf/holdings"]
    assert found.source == "fmp" and found.holdings_source == "fmp"
    assert found.expense_ratio == pytest.approx(0.0004)
    assert found.net_assets == 1.4e12 and found.holdings_count == 504
    assert [(h.symbol, h.weight) for h in found.holdings] == [("NVDA", 0.0725), ("MSFT", 0.065)]
    assert [w.name for w in found.sectors] == ["Technology", "Healthcare"]
    assert [w.weight for w in found.sectors] == pytest.approx([0.335, 0.0925])
    assert str(found.holdings_as_of) == "2026-11-30"


def test_eodhds_fundamentals_stand_in_after_fmps_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    async def refused(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        asked.append(path)
        raise ProviderPlanError("Restricted Endpoint")

    async def fake_eodhd(
        path: str, params: dict[str, str], api_key: str, client: Any = None
    ) -> Any:
        asked.append(path)
        assert params == {"filter": "ETF_Data,MutualFund_Data"}
        return EODHD_ETF

    monkeypatch.setattr(funds, "finnhub_key", lambda: None)
    monkeypatch.setattr(funds, "fmp_key", lambda: "fmp-key")
    monkeypatch.setattr(funds, "eodhd_key", lambda: "eodhd-key")
    monkeypatch.setattr(kept, "fmp_get", refused)
    monkeypatch.setattr(kept, "eodhd_get", fake_eodhd)

    found = asyncio.run(funds._paid_fund("VOO", []))

    assert asked == ["etf/info", "fundamentals/VOO.US"]
    assert found is not None and found.source == "eodhd"
    assert found.expense_ratio == pytest.approx(0.0003)
    assert found.dividend_yield == pytest.approx(0.0121)
    assert found.net_assets == 1189032000000 and found.holdings_count == 504
    assert [h.symbol for h in found.holdings] == ["NVDA", "AAPL"]
    assert found.sectors[0].name == "Technology"
    assert found.sectors[0].weight == pytest.approx(0.331)


def test_eodhds_mutual_fund_data_gives_its_costs() -> None:
    found = funds.parse_eodhd_fund("VFIAX", EODHD_MUTUAL)
    assert found is not None
    assert found.expense_ratio == pytest.approx(0.0004)
    assert found.net_assets == 1.4e12 and str(found.inception_date) == "2000-11-13"
    assert funds.parse_eodhd_fund("NONE", {"ETF_Data": {}, "MutualFund_Data": {}}) is None


@pytest.mark.parametrize(
    ("value", "percent", "expected"),
    [
        (0.0945, True, 0.000945),
        ("0.00030", False, 0.0003),
        (0.09, False, 0.0009),
        (None, True, None),
    ],
)
def test_rates_are_read_as_decimals(value: object, percent: bool, expected: float | None) -> None:
    assert funds._ratio(value, percent) == (None if expected is None else pytest.approx(expected))
