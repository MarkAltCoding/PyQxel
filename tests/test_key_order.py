"""Which of a user's keys is asked first, for every mix of keys on free and paid plans.

Every provider is faked: paid plans were never bought, so their limits are those the
providers publish (:data:`app.data.usage.PLANS`)."""

import asyncio
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from itertools import product
from typing import Any

import pandas as pd
import pytest
from pydantic import SecretStr

from app.core.cache import configure_cache
from app.core.credentials import (
    ProviderKeys,
    current_provider_keys,
    key_plans_from,
    key_plans_saved,
    use_provider_keys,
)
from app.data import calendars, fetcher, finnhub, funds, keyed_metrics, keyed_news, news
from app.data import screener_metrics, signals, tiingo_news
from app.data.fetcher import (
    HISTORY_NOTICE,
    PROVIDER_ORDER,
    DataFetchError,
    Provider,
    ProviderLimitError,
    ProviderPlanError,
    available_providers,
    provider_covers,
)
from app.data.key_order import PAID_GIVES, cheapest_first, plan_room
from app.data.usage import PLANS, plan_for
from app.db.nightly import key_use
from app.db.saved_state import load_key_plans, update_saved_state
from app.db.session import get_sessionmaker
from app.db.users import User
from app.models.stock import FundHolding, FundProfile
from app.models.metrics import CompanyMetrics, KeyMetrics

PROVIDERS: tuple[Provider, ...] = ("tiingo", "fmp", "eodhd", "finnhub", "alpha_vantage")
SYMBOLS = {"us": "AAPL", "index": "^GSPC", "international": "SAP.DE"}


def _mixes(choices: dict[str, list[str]]) -> list[dict[str, str]]:
    """Every set of at least one key, each on each of its plans in ``choices``."""
    chosen = product(*([None, *choices[provider]] for provider in PROVIDERS))
    return [
        {provider: plan for provider, plan in zip(PROVIDERS, plans) if plan}
        for plans in chosen
        if any(plans)
    ]


EVERY_PLAN = _mixes({p: [plan.id for plan in PLANS[p]] for p in PROVIDERS})
"""Every set of keys a user can have, each on any of its provider's plans."""
FREE_OR_BEST = _mixes({p: ["free", PLANS[p][-1].id] for p in PROVIDERS})
"""The same, each on its free plan or its best paid one."""


@pytest.fixture(autouse=True)
def fresh() -> Iterator[None]:
    """No cache, no keys, and nothing remembered."""
    configure_cache(None)
    fetcher.clear_alpha_vantage_memory()
    use_provider_keys(ProviderKeys())
    yield
    use_provider_keys(ProviderKeys())


def _use(plans: dict[str, str], **more: Any) -> None:
    """Sign in with a key for each of ``plans``, on that plan."""
    secrets: dict[str, Any] = {name: SecretStr(f"{name}-test-key") for name in plans}
    use_provider_keys(ProviderKeys(**secrets, plans=plans, **more))


def test_every_mix_of_keys_asks_the_paid_plan_with_the_most_room_first() -> None:
    """For each kind of data and each kind of symbol: every key that can answer is asked,
    none twice; free keys keep their documented order; and no paid plan that gives the data
    in full waits behind a key with less room."""
    assert len(EVERY_PLAN) == 3 * 5 * 3 * 5 * 7 - 1
    for plans in EVERY_PLAN:
        _use(plans)
        for (kind, symbols), documented in PROVIDER_ORDER.items():
            symbol = SYMBOLS[symbols]
            held = [p for p in documented if p in plans and provider_covers(p, symbol)]
            if not held:
                continue
            asked = [provider for provider, _ in available_providers(kind, symbol)]
            assert sorted(asked) == sorted(held), (plans, kind, symbols)
            call = f"{kind}:{symbols}"
            full = {
                p: plan_room(p, plan_for(p, plans[p]), PAID_GIVES[p, plans[p]][call])
                for p in held
                if call in PAID_GIVES.get((p, plans[p]), {})
            }
            free = [p for p in held if p not in full]
            assert [p for p in asked if p in free] == free, (plans, call)
            if full:
                roomiest = max(full.values())
                first = asked[0]
                assert full.get(first) == roomiest or plans[first] == "free", (plans, call)
                for place, provider in enumerate(asked):
                    for later in asked[place + 1 :]:
                        if later in full:
                            room = (
                                full[provider]
                                if provider in full
                                else plan_room(provider, plan_for(provider, "free"))
                            )
                            assert room >= full[later], (plans, call, asked)


HISTORY_YEARS: dict[tuple[str, bool], tuple[float, bool]] = {
    ("tiingo", False): (30, True),
    ("tiingo", True): (30, True),
    ("fmp", False): (0, False),
    ("fmp", True): (30, True),
    ("eodhd", False): (1, False),
    ("eodhd", True): (30, True),
    ("finnhub", False): (0, False),
    ("finnhub", True): (30, False),
    ("alpha_vantage", False): (0.4, False),
    ("alpha_vantage", True): (30, True),
}
"""Years of a small company's prices each plan (free, then paid) gives, none when it
refuses, and whether they are full: long enough, and adjusted."""


def test_every_mix_of_keys_gets_the_best_price_history_it_can(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ten years of a small company's prices: full whenever any key's plan gives them, from
    a single request when a paid one does, short when only short ones can be had, and
    refused only when no plan gives any."""
    asked: list[str] = []

    def reader(provider: str) -> Callable[..., Any]:
        async def read(symbol: str, period: str, interval: str, api_key: str) -> pd.DataFrame:
            asked.append(provider)
            paid = current_provider_keys().plans[provider] != "free"
            years, full = HISTORY_YEARS[provider, paid]
            if not years:
                raise ProviderPlanError("not on this plan")
            days = pd.bdate_range(end=date.today(), periods=int(years * 252), tz="America/New_York")
            frame = pd.DataFrame(
                {name: 100.0 for name in ("Open", "High", "Low", "Close", "Volume")}, index=days
            )
            if not full:
                frame.attrs[HISTORY_NOTICE] = "short"
            return frame

        return read

    for provider in PROVIDERS:
        monkeypatch.setattr(fetcher, f"_{provider}_history", reader(provider))
    for plans in FREE_OR_BEST:
        _use(plans)
        asked.clear()
        gives = {p: HISTORY_YEARS[p, plan != "free"] for p, plan in plans.items()}
        paid_full = [p for p, plan in plans.items() if plan != "free" and gives[p][1]]
        try:
            frame = asyncio.run(fetcher.fetch_price_history("SMLL", "10y", "1d"))
        except DataFetchError:
            assert not any(years for years, _ in gives.values()), plans
            continue
        assert any(years for years, _ in gives.values()), plans
        assert (HISTORY_NOTICE not in frame.attrs) == any(full for _, full in gives.values()), plans
        if paid_full:
            assert len(asked) == 1 and asked[0] in paid_full, (plans, asked)


def test_an_unknown_or_lesser_plan_changes_nothing() -> None:
    """A plan no provider sells is taken as the free one, and FMP Starter's five years of
    prices do not go ahead of a fuller history."""
    keys = [("tiingo", "t"), ("fmp", "f"), ("eodhd", "e")]
    assert cheapest_first(keys, "history:us", {"fmp": "gold", "eodhd": ""}) == keys
    assert cheapest_first(keys, "history:us", {"fmp": "starter"}) == keys
    ahead = cheapest_first(keys, "history:us", {"fmp": "starter", "eodhd": "paid"})
    assert [provider for provider, _ in ahead] == ["eodhd", "tiingo", "fmp"]


def test_five_years_from_fmp_leave_room_for_a_longer_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FMP Starter's history, cut at five years, is marked short, so EODHD's longer one is
    used when the user has both."""

    async def rows(*args: Any) -> list[dict[str, Any]]:
        start = date.today() - timedelta(days=fetcher.FMP_SHORT_HISTORY_DAYS)
        return [
            {"date": day.date().isoformat(), "volume": 1}
            | {name: 10.0 for name in ("adjOpen", "adjHigh", "adjLow", "adjClose")}
            for day in pd.bdate_range(start=start, end=date.today())
        ]

    monkeypatch.setattr(fetcher, "fmp_get", rows)
    ten = asyncio.run(fetcher._fmp_history("AAPL", "10y", "1d", "key"))
    five = asyncio.run(fetcher._fmp_history("AAPL", "5y", "1d", "key"))
    assert "last five years" in ten.attrs[HISTORY_NOTICE]
    assert HISTORY_NOTICE not in five.attrs


def test_finnhubs_plan_is_the_one_its_answers_report() -> None:
    """The limit Finnhub reports is believed over a plan chosen in Settings, and a paid one
    is asked for a quote before a smaller plan."""
    _use({"finnhub": "professional", "tiingo": "power"})
    assert [p for p, _ in available_providers("quote", "AAPL")][0] == "finnhub"
    fetcher.note_finnhub_limit("finnhub-test-key", 60)
    assert fetcher.known_plans()["finnhub"] == "free"
    assert [p for p, _ in available_providers("quote", "AAPL")][0] == "tiingo"


async def _none(*args: Any, **more: Any) -> None:
    return None


def test_the_other_kinds_of_data_ask_the_roomiest_plan_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Signals, key metrics, calendars, company news, and the nightly price histories."""
    _use({"fmp": "free", "eodhd": "paid", "alpha_vantage": "free"})
    parts = signals._attempts("AAPL", date.today())
    assert parts.pop("insider sentiment") == []
    assert {found[0][0] for found in parts.values()} == {"eodhd"}
    assert [p for p, _ in keyed_metrics._stand_ins("AAPL")] == ["eodhd", "fmp", "alpha_vantage"]
    assert calendars.asked_first(calendars.EARNINGS_PROVIDERS) == ["eodhd", "alpha_vantage", "fmp"]

    asked: list[str] = []

    def fetches(name: str) -> Callable[..., Any]:
        async def fetch(*args: Any) -> None:
            asked.append(name)

        return fetch

    monkeypatch.setattr(tiingo_news, "fetch_company_news", fetches("tiingo"))
    monkeypatch.setattr(keyed_news, "fetch_fmp_company_news", fetches("fmp"))
    monkeypatch.setattr(keyed_news, "fetch_eodhd_company_news", fetches("eodhd"))
    monkeypatch.setattr(news, "_from_alpha_vantage", _none)
    assert asyncio.run(news._stand_in("AAPL", 14)) is None
    assert asked == ["eodhd", "tiingo", "fmp"]

    turns: list[str | None] = []

    async def fetch_into(*args: Any) -> None:
        turns.append(args[4])

    monkeypatch.setattr(screener_metrics, "_fetch_into", fetch_into)
    limits = {"fmp": 200, "eodhd": None, "alpha_vantage": 20}
    asyncio.run(screener_metrics.fetch_histories(["AAPL"], date(2025, 1, 1), limits))
    assert turns == ["eodhd", "fmp", "alpha_vantage"]


def test_the_refreshs_estimate_shares_the_stocks_out_in_the_same_order(user: User) -> None:
    """A paid plan with no limit takes every stock, so the free keys are counted none."""

    async def counted() -> dict[str, int]:
        async with get_sessionmaker()() as session:
            uses = await key_use(session, ["tiingo", "eodhd"], {"tiingo": 44, "eodhd": None}, None)
        return {use.provider: use.requests for use in uses}

    _use({"tiingo": "free", "eodhd": "paid"})
    paid = asyncio.run(counted())
    assert paid["tiingo"] == 0 and paid["eodhd"] > 44
    _use({"tiingo": "free", "eodhd": "free"})
    assert asyncio.run(counted())["tiingo"] == 44


def test_a_paid_plan_describes_a_fund_before_alpha_vantages_25_a_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def profile(name: str, cost: float | None) -> Callable[..., Any]:
        async def fetch(symbol: str, notes: list[str]) -> FundProfile:
            asked.append(name)
            holdings = [FundHolding(name="Apple", weight=0.1, symbol="AAPL")]
            return FundProfile(symbol=symbol, source=name, expense_ratio=cost, holdings=holdings)

        return fetch

    monkeypatch.setattr(funds, "_alpha_vantage_profile", profile("alpha_vantage", 0.001))
    monkeypatch.setattr(funds, "PAID_FUNDS", (("fmp", profile("fmp", 0.001)),))
    _use({"alpha_vantage": "free", "fmp": "premium"})
    asyncio.run(funds._keyed_profiles("VOO", []))
    assert asked == ["fmp"]

    asked.clear()
    _use({"alpha_vantage": "free", "fmp": "free"})
    asyncio.run(funds._keyed_profiles("VOO", []))
    assert asked == ["alpha_vantage"]

    # What the paid plan lacks is still asked of Alpha Vantage.
    asked.clear()
    monkeypatch.setattr(funds, "PAID_FUNDS", (("fmp", profile("fmp", None)),))
    _use({"alpha_vantage": "free", "fmp": "premium"})
    asyncio.run(funds._keyed_profiles("VOO", []))
    assert asked == ["fmp", "alpha_vantage"]


def test_metrics_come_from_another_key_when_finnhubs_minute_is_used_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def limited(*args: Any) -> CompanyMetrics:
        raise ProviderLimitError("used up", "finnhub", None)

    async def given(*args: Any) -> KeyMetrics:
        return KeyMetrics(pe_ttm=20.0)

    monkeypatch.setattr(finnhub, "fetch_company_metrics", limited)
    monkeypatch.setattr(keyed_metrics, "_fmp", given)
    _use({"finnhub": "free", "fmp": "starter"})
    assert asyncio.run(keyed_metrics.fetch_company_metrics("AAPL")).source == "fmp"
    _use({"finnhub": "free"})
    with pytest.raises(ProviderLimitError):
        asyncio.run(keyed_metrics.fetch_company_metrics("AAPL"))


def test_only_plausible_plans_are_read() -> None:
    sent = {"X-PyQxel-Key-Plans": "fmp=premium, tiingo = power,nobody=x,eodhd=,finnhub=A B,=,x"}
    assert key_plans_from(sent) == {"fmp": "premium", "tiingo": "power"}
    assert key_plans_from({}) == {}
    assert key_plans_saved('{"fmp": "premium", "eodhd": 5, "nobody": "x"}') == {"fmp": "premium"}
    assert key_plans_saved("not json") == key_plans_saved("[1]") == key_plans_saved(None) == {}


def test_background_work_reads_the_plans_the_app_saved(user: User) -> None:
    async def saved() -> dict[str, str]:
        async with get_sessionmaker()() as session:
            await update_saved_state(session, user.id, {"pyqxel.plans": '{"tiingo": "power"}'})
        async with get_sessionmaker()() as session:
            assert await load_key_plans(session, "someone-else") == {}
            return await load_key_plans(session, user.id)

    assert asyncio.run(saved()) == {"tiingo": "power"}
