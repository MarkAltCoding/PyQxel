"""The screener's quality and steadiness figures from a company's financial statements."""

from datetime import date

import pytest

from app.models.fundamentals import AnnualValue, BalanceItem, Financials, FlowItem
from app.stats.quality import (
    STATUTORY_TAX_RATE,
    average_eps,
    average_pe,
    earnings_variability,
    f_score,
    f_score_tests,
    net_debt_to_ebitda,
    piotroski_f_score,
    quality_metrics,
    return_on_invested_capital,
)

AS_OF = date(2026, 9, 30)


def flow(years: list[float], ttm: float | None = None) -> FlowItem:
    """A period item with ``years`` of history, the latest ending in 2025."""
    return FlowItem(
        concept="test",
        ttm=years[-1] if ttm is None else ttm,
        ttm_end=AS_OF,
        fiscal_years=[
            AnnualValue(fiscal_year_end=date(2025 - len(years) + 1 + i, 12, 31), value=value)
            for i, value in enumerate(years)
        ],
    )


def balance(value: float, year_ago: float | None = None) -> BalanceItem:
    """A balance sheet item now and a year earlier."""
    return BalanceItem(concept="test", value=value, as_of=AS_OF, year_ago=year_ago)


def company(**items: object) -> Financials:
    """A company whose statements hold ``items``."""
    return Financials.model_validate({"entity_name": "Test", "latest_period_end": AS_OF, **items})


def test_average_eps_uses_today_s_shares_and_the_dollar_rate() -> None:
    steady = company(net_income=flow([80, 90, 100, 110, 120]), shares_outstanding=balance(50))

    assert average_eps(steady, 1.0) == pytest.approx(2.0)
    # Statements in euros at $1.10 a euro.
    assert average_eps(steady, 1.1) == pytest.approx(2.2)
    assert average_eps(steady, None) is None
    assert average_pe(steady, 2_000, 1.0) == pytest.approx(20.0)


def test_averages_need_three_years_and_a_profit() -> None:
    short = company(net_income=flow([100, 120]), shares_outstanding=balance(10))
    losing = company(net_income=flow([-50, -40, 10]), shares_outstanding=balance(10))

    assert average_eps(short, 1.0) is None
    assert average_pe(losing, 1_000, 1.0) is None
    assert average_eps(losing, 1.0) == pytest.approx(-80 / 3 / 10)


def test_earnings_variability_is_the_swing_around_the_average() -> None:
    flat = company(net_income=flow([100, 100, 100, 100, 100]))
    swinging = company(net_income=flow([50, 150, 50, 150, 100]))
    losing = company(net_income=flow([-100, 50, -20]))

    assert earnings_variability(flat) == 0.0
    assert earnings_variability(swinging) == pytest.approx(0.4472, abs=1e-4)
    assert earnings_variability(losing) is None


def test_roic_taxes_operating_profit_over_invested_capital() -> None:
    # Taxed at 25% (25 of 100 pretax), on (200 + 500 - 100) now and 500 a year before.
    found = company(
        operating_income=flow([120]),
        net_income=flow([75]),
        income_tax=flow([25]),
        total_debt=balance(200, 150),
        stockholders_equity=balance(500, 450),
        cash=balance(100, 100),
    )

    assert return_on_invested_capital(found) == pytest.approx(120 * 0.75 / 550)


def test_roic_falls_back_to_the_statutory_rate() -> None:
    no_tax = company(
        operating_income=flow([100]),
        net_income=flow([100]),
        stockholders_equity=balance(1_000),
    )

    assert return_on_invested_capital(no_tax) == pytest.approx(
        100 * (1 - STATUTORY_TAX_RATE) / 1_000
    )
    assert return_on_invested_capital(company(stockholders_equity=balance(1_000))) is None
    # More cash than debt and equity: invested capital is not positive.
    assert (
        return_on_invested_capital(
            company(
                operating_income=flow([10]),
                stockholders_equity=balance(100),
                cash=balance(200),
            )
        )
        is None
    )


def test_net_debt_to_ebitda() -> None:
    levered = company(ebitda=flow([100]), total_debt=balance(400), cash=balance(100))
    cash_rich = company(ebitda=flow([100]), total_debt=balance(50), cash=balance(150))

    assert net_debt_to_ebitda(levered) == pytest.approx(3.0)
    assert net_debt_to_ebitda(cash_rich) == pytest.approx(-1.0)
    assert net_debt_to_ebitda(company(ebitda=flow([-5]), total_debt=balance(10))) is None
    assert net_debt_to_ebitda(company(ebitda=flow([100]))) is None


def improving() -> Financials:
    """A company better on every one of the F-score's tests than a year before."""
    return company(
        net_income=flow([50, 80], ttm=90),
        operating_cash_flow=flow([70, 110], ttm=120),
        revenue=flow([1_000, 1_100]),
        gross_profit=flow([300, 360]),
        total_assets=balance(1_000, 1_000),
        total_debt=balance(200, 300),
        current_assets=balance(400, 350),
        current_liabilities=balance(200, 250),
        shares_outstanding=balance(100, 100.2),
    )


def test_a_company_improving_everywhere_scores_nine() -> None:
    assert f_score_tests(improving()) == [True] * 9
    assert piotroski_f_score(improving()) == 9.0


def test_a_company_worsening_everywhere_scores_zero() -> None:
    worse = company(
        net_income=flow([80, -50], ttm=-60),
        operating_cash_flow=flow([20, -70], ttm=-80),
        revenue=flow([1_100, 1_000]),
        gross_profit=flow([360, 300]),
        total_assets=balance(1_000, 1_000),
        total_debt=balance(300, 200),
        current_assets=balance(350, 400),
        current_liabilities=balance(250, 200),
        shares_outstanding=balance(120, 100),
    )

    assert piotroski_f_score(worse) == 0.0


def test_unmeasurable_tests_are_scaled_out_up_to_two() -> None:
    assert f_score([True] * 6 + [False] + [None] * 2) == 8.0
    assert f_score([True] * 6 + [None] * 3) is None
    # A company reporting no gross profit or current balance sheet still scores.
    partial = improving().model_copy(
        update={"gross_profit": None, "current_assets": None, "current_liabilities": None}
    )
    assert piotroski_f_score(partial) == 9.0


def test_no_debt_either_year_counts_as_falling_leverage() -> None:
    debt_free = improving().model_copy(update={"total_debt": balance(0, 0)})

    assert f_score_tests(debt_free)[4] is True


def test_quality_metrics_names_every_column() -> None:
    found = quality_metrics(improving(), 1_000, 1.0)

    assert set(found) == {
        "eps_5y_avg",
        "pe_5y_avg",
        "earnings_variability",
        "roic",
        "net_debt_to_ebitda",
        "piotroski_f_score",
    }
    assert found["piotroski_f_score"] == 9.0
    # Two years of earnings are too few for an average.
    assert found["eps_5y_avg"] is None
