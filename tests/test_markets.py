"""Tests for market-wide data: the Fed's FOMC calendar, Finnhub's market news, earnings and
IPO calendars, holidays and status, the markets routes, and the market backdrop given to
analyses.

The Fed and Finnhub are reached through mock transports, so no test touches the network.
"""

from collections.abc import Callable, Iterable, Iterator
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.v1.endpoints import markets as markets_route
from app.core.clock import market_today
from app.core.credentials import ProviderKeys, use_provider_keys
from app.data import fetcher, finnhub, fomc, markets
from app.data.fomc import FALLBACK_MEETINGS, fetch_fomc_meetings, parse_meetings
from app.data import calendars
from app.data.markets import (
    fetch_earnings_calendar,
    fetch_ipo_calendar,
    fetch_market_news,
)
from app.main import app
from app.models.markets import EarningsEvent, IpoEvent, MarketHoliday, MarketNews
from app.models.news import NewsArticle
from app.stats.markets import (
    REPEAT_FACTOR,
    dollar_estimates,
    headline_importance,
    major_earnings,
    market_importances,
    story_groups,
    market_context,
    score_headlines,
)

KEY = "fh-user-key"
TODAY = date(2026, 10, 25)

FED_HTML = """<html><body>
<div class="panel panel-default"><div class="panel-heading"><h4>2026 FOMC Meetings</h4></div>
<div class="row fomc-meeting"><div class="fomc-meeting__month"><strong>October</strong></div>
<div class="fomc-meeting__date">27-28</div></div>
<div class="row fomc-meeting"><div class="fomc-meeting__month"><strong>December</strong></div>
<div class="fomc-meeting__date">8-9*</div></div>
<div class="row fomc-meeting"><div class="fomc-meeting__month"><strong>March</strong></div>
<div class="fomc-meeting__date">15 (unscheduled)</div></div>
</div>
<div class="panel panel-default"><div class="panel-heading"><h4>2019 FOMC Meetings</h4></div>
<div class="row fomc-meeting"><div class="fomc-meeting__month"><strong>Apr/May</strong></div>
<div class="fomc-meeting__date">30-1</div></div>
</div>
<div class="panel"><h4>Other things</h4></div>
</body></html>"""


def _finnhub(
    routes: dict[str, Callable[[httpx2.Request], httpx2.Response]],
) -> tuple[httpx2.AsyncClient, list[httpx2.Request]]:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return routes[request.url.path.removeprefix("/api/v1/")](request)

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler)), requests


def _json(payload: Any) -> Callable[[httpx2.Request], httpx2.Response]:
    return lambda request: httpx2.Response(200, json=payload)


@pytest.fixture(autouse=True)
def finnhub_user(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Act as a user with a Finnhub key, and nothing kept."""
    fetcher.clear_alpha_vantage_memory()
    finnhub.clear_signals_memory()
    fomc.clear_fomc_memory()
    use_provider_keys(ProviderKeys(finnhub=SecretStr(KEY)))
    yield
    use_provider_keys(ProviderKeys())


# The FOMC calendar.


def test_fed_calendar_is_read() -> None:
    """Meetings are read with their projections, across months, without unscheduled ones."""
    meetings = parse_meetings(FED_HTML)

    assert [(m.start, m.end, m.projections) for m in meetings] == [
        (date(2019, 4, 30), date(2019, 5, 1), False),
        (date(2026, 10, 27), date(2026, 10, 28), False),
        (date(2026, 12, 8), date(2026, 12, 9), True),
    ]


@pytest.mark.asyncio
async def test_fed_calendar_is_fetched_and_kept() -> None:
    """The page is read once and kept."""
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, text=FED_HTML)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    first = await fetch_fomc_meetings(client)
    second = await fetch_fomc_meetings(client)

    assert first == second and len(first) == 3
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_fed_calendar_falls_back_when_unreachable() -> None:
    """A failed fetch, or a page without meetings, gives the built-in schedule."""
    down = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda r: httpx2.Response(503)))
    changed = httpx2.AsyncClient(
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200, text="<html></html>"))
    )

    assert await fetch_fomc_meetings(down) == FALLBACK_MEETINGS
    assert await fetch_fomc_meetings(changed) == FALLBACK_MEETINGS


def test_fallback_schedule_is_ordered_and_covers_2027() -> None:
    """The built-in schedule runs to the end of 2027, eight meetings a year."""
    starts = [meeting.start for meeting in FALLBACK_MEETINGS]
    assert starts == sorted(starts)
    assert sum(meeting.start.year == 2027 for meeting in FALLBACK_MEETINGS) == 8


# Finnhub's market data.


@pytest.mark.asyncio
async def test_market_news_strips_html_and_old_articles() -> None:
    """Summaries sent as HTML lists read as text, and week-old articles are left out."""
    now = datetime.now(timezone.utc)
    rows = [
        {"category": "forex", "datetime": int(now.timestamp()) - 60, "headline": "Oil jumps",
         "source": "Forexlive", "url": "https://example.com/1",
         "summary": "<ul><li><a href='x'>Rig count &amp; prices</a></li></ul>"},
        {"category": "forex", "datetime": int((now - timedelta(days=9)).timestamp()),
         "headline": "Old news", "source": "Forexlive", "url": "https://example.com/2"},
    ]  # fmt: skip
    client, requests = _finnhub({"news": _json(rows)})

    news = await fetch_market_news("forex", client)

    assert requests[0].url.params["category"] == "forex"
    assert [a.headline for a in news.articles] == ["Oil jumps"]
    assert news.articles[0].summary == "Rig count & prices"


@pytest.mark.asyncio
async def test_earnings_calendar_splits_at_the_row_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A window that hits Finnhub's row limit is split until no part does."""
    monkeypatch.setattr(markets, "EARNINGS_ROW_LIMIT", 3)

    def answer(request: httpx2.Request) -> httpx2.Response:
        start = date.fromisoformat(request.url.params["from"])
        end = date.fromisoformat(request.url.params["to"])
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        rows = [
            {"symbol": f"S{day.day}{n}", "date": day.isoformat(), "hour": "amc",
             "quarter": 3, "year": 2026, "revenueEstimate": 1e9}
            for day in days for n in range(2)
        ]  # fmt: skip
        return httpx2.Response(200, json={"earningsCalendar": rows})

    client, requests = _finnhub({"calendar/earnings": answer})

    events = await fetch_earnings_calendar(TODAY, TODAY + timedelta(days=3), client)

    assert len(events) == 8
    assert all(len(r.url.params["from"]) == 10 for r in requests)
    assert len(requests) > 1
    assert [event.date for event in events] == sorted(event.date for event in events)


@pytest.mark.asyncio
async def test_ipos_are_read() -> None:
    """The IPO calendar is read from Finnhub's answer."""
    client, _ = _finnhub(
        {
            "calendar/ipo": _json(
                {"ipoCalendar": [
                    {"date": "2026-10-28", "exchange": "NYSE", "name": "BIG CO INC",
                     "numberOfShares": 1e7, "price": "18.00-20.00", "status": "expected",
                     "symbol": "BIG", "totalSharesValue": 2e8},
                    {"date": "2026-10-27", "name": "Small Co", "status": "filed",
                     "totalSharesValue": 0},
                ]}  # fmt: skip
            ),
        }
    )

    ipos = await fetch_ipo_calendar(TODAY, TODAY + timedelta(days=30), client)

    assert [(i.name, i.value) for i in ipos] == [("Small Co", None), ("Big Co Inc", 2e8)]


def test_major_earnings_by_market_cap_or_revenue() -> None:
    """Companies in the universe count from $10B; others from $2B of quarterly revenue."""
    events = [
        EarningsEvent(symbol="AAPL", date=TODAY, revenue_estimate=1e11),
        EarningsEvent(symbol="TINY", date=TODAY, revenue_estimate=5e9),
        EarningsEvent(symbol="SAP", date=TODAY, revenue_estimate=9e9),
        EarningsEvent(symbol="NANO", date=TODAY, revenue_estimate=1e8),
    ]
    caps = {"AAPL": ("Apple Inc.", 3e12), "TINY": ("Tiny Corp", 5e8)}

    major = major_earnings(events, caps)

    assert [(e.symbol, e.name, e.market_cap) for e in major] == [
        ("AAPL", "Apple Inc.", 3e12),
        ("SAP", None, None),
    ]


def test_earnings_below_a_market_cap() -> None:
    """A ceiling keeps the smaller companies: those known to be worth less, and those
    outside the universe whose revenue estimate puts them below it."""
    events = [
        EarningsEvent(symbol="AAPL", date=TODAY, revenue_estimate=1e11),
        EarningsEvent(symbol="MID", date=TODAY),
        EarningsEvent(symbol="SMALL", date=TODAY, revenue_estimate=1e9),
        EarningsEvent(symbol="BIGABROAD", date=TODAY, revenue_estimate=9e9),
        EarningsEvent(symbol="UNSIZED", date=TODAY),
    ]
    caps = {"AAPL": ("Apple Inc.", 3e12), "MID": ("Mid Corp", 4e9)}

    below = major_earnings(events, caps, min_market_cap=0, max_market_cap=10e9)

    assert [e.symbol for e in below] == ["MID", "SMALL"]


def test_market_context_keeps_what_is_soon() -> None:
    """The context keeps the next two meetings and the next two weeks' largest events."""
    news = MarketNews(
        category="general",
        articles=[
            NewsArticle(
                published_at=datetime.now(timezone.utc),
                headline="Stocks rise",
                summary="word " * 100,
                source="Reuters",
                url="https://example.com/a",
            )
        ],
        fetched_at=datetime.now(timezone.utc),
    )
    context = market_context(
        TODAY,
        FALLBACK_MEETINGS,
        [
            MarketHoliday(date=date(2026, 11, 20), name="Within a month"),
            MarketHoliday(date=date(2026, 11, 26), name="Thanksgiving Day"),
        ],
        [
            EarningsEvent(symbol="SMALL", date=TODAY, market_cap=2e10),
            EarningsEvent(symbol="BIG", date=TODAY + timedelta(days=1), market_cap=3e12),
            EarningsEvent(symbol="LATER", date=TODAY + timedelta(days=20), market_cap=4e12),
        ],
        [
            IpoEvent(date=TODAY, name="Gone", status="withdrawn", value=1e9),
            IpoEvent(date=TODAY, name="Kept", status="expected", value=1e8),
        ],
        news,
        None,
    )

    assert [m.start for m in context.fomc_meetings] == [date(2026, 10, 27), date(2026, 12, 8)]
    assert [h.name for h in context.holidays] == ["Within a month"]
    assert [e.symbol for e in context.major_earnings] == ["BIG", "SMALL"]
    assert [i.name for i in context.ipos] == ["Kept"]
    assert context.headlines[0].summary is not None
    assert len(context.headlines[0].summary) <= 241


# The routes.

client = TestClient(app)


def _serve_calendar(monkeypatch: pytest.MonkeyPatch) -> None:
    async def earnings(start: date, end: date) -> list[EarningsEvent]:
        return [
            EarningsEvent(symbol="AAPL", date=start, revenue_estimate=1e11),
            EarningsEvent(symbol="NANO", date=start, revenue_estimate=1e6),
        ]

    async def ipos(start: date, end: date) -> list[IpoEvent]:
        return [IpoEvent(date=start, name="Big Co", status="expected")]

    monkeypatch.setattr(markets_route, "fetch_earnings_calendar", earnings)
    monkeypatch.setattr(markets_route, "fetch_ipo_calendar", ipos)


def test_calendar_route(user: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """The calendar lists FOMC meetings, major earnings, IPOs, and upcoming holidays."""
    _serve_calendar(monkeypatch)
    monkeypatch.setattr(markets_route, "finnhub_key", lambda: KEY)

    body = client.get("/api/v1/markets/calendar", params={"days": 60}).json()

    # The calendar starts on the market's day (Eastern Time), not the machine's.
    today = market_today().isoformat()
    assert body["fomc"] and all(m["end"] >= today for m in body["fomc"])
    assert [e["symbol"] for e in body["earnings"]] == ["AAPL"]
    assert [i["name"] for i in body["ipos"]] == ["Big Co"]
    # The holidays and the status come from the exchange's rules, and never ask a key.
    assert all(today <= h["date"] for h in body["holidays"])
    assert body["status"] is not None and "as_of" in body["status"]
    assert body["notice"] is None


def test_foreign_companies_estimates_are_in_dollars(
    user: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finnhub gives a foreign company's estimates in its home currency without saying so:
    Kaspi.kz's 1.2 trillion tenge of revenue was shown as $1.2T, and its EPS as $1,596."""

    async def earnings(start: date, end: date) -> list[EarningsEvent]:
        return [
            EarningsEvent(symbol=symbol, date=start, eps_estimate=eps, revenue_estimate=revenue)
            for symbol, eps, revenue in [
                ("AAPL", 2.5, 1e11),
                ("KSPI", 1596.05, 1.234e12),
                # Small in dollars, though not in yen.
                ("TINY", 74.1, 9e9),
                ("NORATE", 5.0, 3e10),
            ]
        ]

    async def foreign(symbols: Iterable[str]) -> dict[str, str]:
        known = {"KSPI": "KZT", "TINY": "JPY", "NORATE": "XYZ"}
        return {symbol: known[symbol] for symbol in symbols if symbol in known}

    async def rates(currencies: Iterable[str]) -> dict[str, float]:
        assert set(currencies) == {"KZT", "JPY", "XYZ"}
        return {"KZT": 0.002, "JPY": 0.0064}

    _serve_calendar(monkeypatch)
    monkeypatch.setattr(markets_route, "fetch_earnings_calendar", earnings)
    monkeypatch.setattr(markets_route, "foreign_currencies", foreign)
    monkeypatch.setattr(markets_route, "fetch_exchange_rates", rates)
    monkeypatch.setattr(markets_route, "finnhub_key", lambda: KEY)

    body = client.get("/api/v1/markets/calendar").json()

    shown = {e["symbol"]: (e["eps_estimate"], e["revenue_estimate"]) for e in body["earnings"]}
    assert shown == {
        "AAPL": (2.5, 1e11),
        "KSPI": (pytest.approx(3.1921), pytest.approx(2.468e9)),
    }


def test_an_estimate_no_company_could_reach_is_left_out() -> None:
    """With no filings stored to say a company is foreign, the size of the figure still
    gives it away."""
    events = [
        EarningsEvent(symbol="KSPI", date=TODAY, eps_estimate=1596.0, revenue_estimate=1.2e12),
        EarningsEvent(symbol="WMT", date=TODAY, eps_estimate=0.7, revenue_estimate=1.9e11),
    ]

    read = dollar_estimates(events, {}, {})

    assert [(e.eps_estimate, e.revenue_estimate) for e in read] == [(None, None), (0.7, 1.9e11)]


def test_calendar_without_a_calendar_key_has_fomc_and_the_exchanges_rules(
    user: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a key that gives calendars the Fed's meetings still show, and the market's
    holidays and whether it is open come from the NYSE's rules, with a notice for the
    rest."""
    monkeypatch.setattr(calendars, "fmp_key", lambda: None)
    body = client.get("/api/v1/markets/calendar", params={"days": 60}).json()

    assert body["fomc"] and body["earnings"] == [] and body["ipos"] == []
    assert body["status"] is not None
    assert "add a Finnhub key (free), or an Alpha Vantage key" in body["notice"]


def test_market_news_route_needs_a_key(user: object) -> None:
    """Market news without a Finnhub key is a 403."""
    assert client.get("/api/v1/markets/news").status_code == 403


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"days": 90}, 200),
        ({"days": 91}, 422),
        ({"min_market_cap": 5e11}, 200),
        ({"min_market_cap": 6e12}, 422),
        ({"min_market_cap": 0, "max_market_cap": 1e10}, 200),
        ({"max_market_cap": 1e8}, 422),
    ],
)
def test_calendar_accepts_custom_windows_and_market_caps(
    user: object, params: dict[str, float], status: int
) -> None:
    """Any window up to 90 days and any market cap up to $5 trillion may be asked for."""
    assert client.get("/api/v1/markets/calendar", params=params).status_code == status


NOW = datetime(2026, 10, 25, 15, tzinfo=timezone.utc)


def _article(headline: str, source: str = "Reuters", hours_old: float = 1.0) -> NewsArticle:
    return NewsArticle(
        published_at=NOW - timedelta(hours=hours_old),
        headline=headline,
        source=source,
        url=f"https://example.com/{abs(hash((headline, source, hours_old)))}",
    )


def test_policy_news_from_major_publishers_ranks_first() -> None:
    fed = headline_importance(_article("Fed signals rate cut as inflation cools"), NOW)
    stocks = headline_importance(_article("Stocks rally to a record on Wall Street"), NOW)
    obscure = headline_importance(
        _article("Fed signals rate cut as inflation cools", source="Some Blog"), NOW
    )
    fluff = headline_importance(_article("Ten gadgets to buy this holiday"), NOW)

    assert 0 <= fluff < obscure < fed <= 1
    assert fluff < stocks
    assert fed > obscure  # the same story counts more from a major publisher


def test_older_headlines_count_less() -> None:
    fresh = headline_importance(_article("Fed holds rates", hours_old=1), NOW)
    stale = headline_importance(_article("Fed holds rates", hours_old=72), NOW)

    assert stale < fresh


def test_scored_news_keeps_its_order() -> None:
    news = MarketNews(
        category="general",
        articles=[_article("Ten gadgets", hours_old=1), _article("Fed hikes rates", hours_old=2)],
        fetched_at=NOW,
    )

    scored = score_headlines(news, NOW)

    assert [article.headline for article in scored.articles] == ["Ten gadgets", "Fed hikes rates"]
    assert all(article.importance is not None for article in scored.articles)
    assert scored.articles[1].importance > scored.articles[0].importance  # type: ignore[operator]


def test_claude_gets_the_most_market_moving_headlines_newest_first() -> None:
    """A day-old Fed headline outranks an hour of filler, and the ones kept read newest
    first."""
    fed = _article("Fed signals rate cut as inflation cools", hours_old=20)
    filler = [_article(f"Ten gadgets to buy, part {i}", "Blog", hours_old=i / 10) for i in range(5)]
    news = MarketNews(category="general", articles=[*filler, fed], fetched_at=NOW)

    context = market_context(TODAY, [], None, None, None, news, None, headlines=3)

    assert [h.headline for h in context.headlines][-1] == fed.headline
    assert len(context.headlines) == 3
    times = [h.published_at for h in context.headlines]
    assert times == sorted(times, reverse=True)


def test_a_story_several_outlets_run_counts_once_and_more() -> None:
    """Rewrites of one story from several outlets raise its best copy and push the others
    down, while a different story with shared words stays apart."""
    copies = [
        _article("Oil jumps as OPEC agrees to deeper output cuts", "Reuters", 1),
        _article("Oil jumps after OPEC agrees to deeper output cuts", "CNBC", 2),
        _article("OPEC Agrees to Deeper Output Cuts; Oil Jumps", "MarketWatch", 3),
    ]
    other = _article("OPEC agrees to talks on output as oil slips", "Reuters", 1.5)
    old_copy = _article("Oil jumps as OPEC agrees to deeper output cuts", "AP", 60)
    articles = [copies[0], other, copies[1], copies[2], old_copy]

    groups = story_groups(articles)
    scores = market_importances(articles, NOW)
    alone = headline_importance(copies[0], NOW)

    assert groups == [0, 1, 0, 0, 4]
    assert scores[0] > alone  # three outlets ran it
    assert scores[2] < scores[0] and scores[3] < scores[0]
    assert scores[3] == round(headline_importance(copies[2], NOW, 3) * REPEAT_FACTOR, 4)
    assert scores[1] == headline_importance(other, NOW)
    assert scores[4] == headline_importance(old_copy, NOW)  # two days later, a new story


def test_short_headlines_are_not_matched() -> None:
    articles = [_article("Fed holds rates", "Reuters", 1), _article("Fed holds rates", "CNBC", 2)]

    assert story_groups(articles) == [0, 1]
