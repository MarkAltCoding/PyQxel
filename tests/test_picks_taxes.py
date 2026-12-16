"""The record's estimated taxes: lots first in, first out, each year netted, losses
carried forward, and nothing owed in an untaxed account."""

from datetime import date, datetime, timezone

import pytest

from app.models.picks import PickPerformance, PickSell, PicksHolding, PicksPerformance
from app.stats.picks_taxes import (
    ListTrades,
    Trade,
    estimated_taxes,
    list_trades,
    tax_notice,
    year_tax,
)
from tests.test_picks_performance import _picks

MONEY = 10_000.0


def _list(start: date, trades: list[Trade], taxed: bool = True) -> ListTrades:
    return ListTrades(start=start, taxed=taxed, money=MONEY, trades=trades)


def _buy(symbol: str, day: date, price: float, dollars: float) -> Trade:
    return Trade(symbol=symbol, day=day, side="buy", price=price, dollars=dollars)


def _sell_all(symbol: str, day: date, price: float) -> Trade:
    return Trade(symbol=symbol, day=day, side="sell_all", price=price)


def test_a_gain_then_a_loss_in_one_year_are_netted_before_tax() -> None:
    lists = [
        _list(
            date(2026, 2, 2),
            [_buy("A", date(2026, 2, 2), 10.0, 1000.0), _sell_all("A", date(2026, 2, 6), 12.0)],
        ),
        _list(
            date(2026, 3, 2),
            [_buy("B", date(2026, 3, 2), 12.0, 1200.0), _sell_all("B", date(2026, 3, 6), 11.0)],
        ),
    ]

    estimate = estimated_taxes(lists)

    # +$200 then −$100: $100 of short-term gain at 24%, $24 of $10,000.
    assert estimate.drags == [pytest.approx(24.0 / MONEY)]
    assert estimate.after_tax(0.10) == pytest.approx(1.10 * (1 - 0.0024) - 1)


def test_a_lot_held_over_a_year_is_taxed_long_term() -> None:
    lists = [
        _list(date(2025, 1, 6), [_buy("A", date(2025, 1, 6), 10.0, 1000.0)]),
        _list(date(2026, 3, 2), [_sell_all("A", date(2026, 3, 2), 12.0)]),
    ]

    assert estimated_taxes(lists).drags == [pytest.approx(0.15 * 200.0 / MONEY)]


def test_an_untaxed_account_owes_nothing() -> None:
    lists = [
        _list(
            date(2026, 2, 2),
            [_buy("A", date(2026, 2, 2), 10.0, 1000.0), _sell_all("A", date(2026, 2, 6), 15.0)],
            taxed=False,
        )
    ]

    estimate = estimated_taxes(lists)

    assert estimate.drags == [] and estimate.taxed_lists == 0
    assert estimate.after_tax(0.05) == pytest.approx(0.05)


def test_sales_take_the_oldest_lot_first_and_a_loss_carries_into_the_next_year() -> None:
    lists = [
        _list(
            date(2025, 6, 2),
            [
                _buy("A", date(2025, 6, 2), 10.0, 1000.0),
                _buy("A", date(2025, 6, 9), 20.0, 1000.0),
                # Half the shares sold: the first lot's 100 at $8, a $200 loss.
                Trade(symbol="A", day=date(2025, 7, 1), side="sell", price=8.0, dollars=800.0),
            ],
        ),
        # The next year: the second lot's 50 sold at $26, a $300 gain, less the $200 loss.
        _list(date(2026, 1, 5), [_sell_all("A", date(2026, 1, 5), 26.0)]),
    ]

    assert estimated_taxes(lists).drags == [pytest.approx(0.24 * 100.0 / MONEY)]


def test_short_and_long_term_net_against_each_other() -> None:
    assert year_tax(300.0, -100.0) == pytest.approx((0.24 * 200.0, 0.0))
    assert year_tax(-300.0, 100.0) == pytest.approx((0.0, -200.0))
    assert year_tax(-50.0, 100.0) == pytest.approx((0.15 * 50.0, 0.0))
    assert year_tax(100.0, 100.0) == pytest.approx((39.0, 0.0))


def test_a_sale_of_what_was_held_before_the_record_is_left_out_and_said() -> None:
    lists = [
        _list(
            date(2026, 2, 2),
            [Trade(symbol="OLD", day=date(2026, 2, 2), side="sell", price=50.0, dollars=500.0)],
        )
    ]

    estimate = estimated_taxes(lists)

    assert estimate.drags == [] and estimate.unknown_sales == 1
    notice = tax_notice(estimate)
    assert notice is not None and "1 sale of positions held before" in notice


def test_a_rebuilds_trades_are_its_sales_its_fills_and_its_exits() -> None:
    picks = _picks(datetime(2026, 11, 16, 22, tzinfo=timezone.utc), weeks=1)
    sell = PickSell(
        symbol="OLD",
        name="Old Inc.",
        action="sell",
        target_weight=0.0,
        reason="Weak.",
        order_type="market",
        time_in_force="day",
    )
    picks = picks.model_copy(
        update={
            "report": picks.report.model_copy(update={"sells": [sell]}),
            "context": picks.context.model_copy(
                update={
                    "rebuild": True,
                    "portfolio_value": MONEY,
                    "portfolios": [1],
                    "holdings": [
                        PicksHolding(
                            symbol="OLD",
                            shares=20,
                            accounts=["Taxable: 20"],
                            value=2000.0,
                            price=100.0,
                            sales_taxed=True,
                        )
                    ],
                }
            ),
        }
    )
    performance = PicksPerformance(
        id=picks.id,  # type: ignore[arg-type]
        benchmark="SPY",
        benchmark_name="S&P 500 (SPY)",
        start=date(2026, 11, 16),
        ends_on=date(2026, 11, 23),
        ended=True,
        picks=[
            PickPerformance(
                symbol="BIG",
                weight=0.5,
                start_price=101.0,
                status="sold",
                filled_on=date(2026, 11, 17),
                sold_on=date(2026, 11, 19),
                latest_price=90.0,
            ),
            PickPerformance(symbol="CHEAP", weight=0.25, status="not_filled"),
        ],
    )

    found = list_trades(picks, performance)

    assert found is not None and found.taxed and found.portfolios == [1]
    assert [(t.symbol, t.side, t.dollars, t.price) for t in found.trades] == [
        ("OLD", "sell", pytest.approx(2000.0), 100.0),
        ("BIG", "buy", pytest.approx(5000.0), 101.0),
        ("BIG", "sell_all", 0.0, 90.0),
    ]
    # Bought at $101 and stopped out at $90 in the week: a loss, so nothing owed.
    assert estimated_taxes([found]).drags == []
