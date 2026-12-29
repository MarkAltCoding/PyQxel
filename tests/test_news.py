"""Tests for company news: the Finnhub client, its caching and fallback, the overview, and
the news route.

Finnhub is reached through a mock transport, so no test touches the network.
"""

import time
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.v1.endpoints import news as news_route
from app.core.credentials import ProviderKeys, use_provider_keys
from app.data import news
from app.data.fetcher import finnhub_symbol
from app.data.news import (
    NewsFetchError,
    NewsNotConfiguredError,
    NewsPlanError,
    NewsRateLimitError,
    fetch_company_news,
    parse_articles,
)
from app.main import app
from app.models.news import CompanyNews, NewsArticle
from app.stats.news import (
    ABOUT_COMPANY,
    CONTEXT_ARTICLES,
    company_articles,
    company_focus,
    company_headline_importance,
    company_names,
    events_first,
    news_context,
    score_company_news,
    summarize_news,
)

KEY = "fh-user-key"
NOW = datetime(2026, 10, 22, 15, 0, tzinfo=timezone.utc)
WINDOW_START = datetime(2026, 10, 9, tzinfo=timezone.utc)

Handler = Callable[[httpx2.Request], httpx2.Response]


def _row(hours_ago: float, headline: str, source: str = "Reuters", **extra: Any) -> dict[str, Any]:
    """A Finnhub company news row published ``hours_ago`` before :data:`NOW`."""
    return {
        "category": "company",
        "datetime": int((NOW - timedelta(hours=hours_ago)).timestamp()),
        "headline": headline,
        "id": abs(hash(headline)) % 10_000_000,
        "image": "",
        "related": "AAPL",
        "source": source,
        "summary": f"About {headline.lower()}.",
        "url": f"https://news.example.com/{abs(hash(headline)) % 1000}",
    } | extra


ROWS = [
    _row(1, "Apple unveils new chips"),
    _row(5, "Apple Unveils New Chips!", source="Yahoo"),
    _row(30, "Apple shares slip", source="Yahoo", summary="Apple shares slip"),
    _row(24 * 10, "Apple faces probe", source="Bloomberg"),
]


def _finnhub(
    answer: Callable[[httpx2.Request], httpx2.Response] | None = None,
) -> tuple[httpx2.AsyncClient, list[httpx2.Request]]:
    """A client routed to a fake Finnhub serving :data:`ROWS`, and the requests it saw."""
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if answer is not None:
            return answer(request)
        return httpx2.Response(200, json=ROWS)

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler)), requests


@pytest.fixture(autouse=True)
def finnhub_user(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Act as a user with a Finnhub key, at :data:`NOW`."""
    monkeypatch.setattr(news, "_now", lambda: NOW)
    news.clear_news_memory()
    use_provider_keys(ProviderKeys(finnhub=SecretStr(KEY)))
    yield
    use_provider_keys(ProviderKeys())
    news.clear_news_memory()


# Parsing.


def test_articles_are_newest_first_with_one_copy_of_each_headline() -> None:
    """Syndicated copies of a headline collapse to the earliest one."""
    articles = parse_articles(
        [*ROWS, _row(2, "apple unveils new chips", source="Benzinga")], WINDOW_START
    )

    assert [(a.headline, a.source) for a in articles] == [
        ("Apple Unveils New Chips!", "Yahoo"),
        ("Apple shares slip", "Yahoo"),
        ("Apple faces probe", "Bloomberg"),
    ]


def test_summaries_repeating_the_headline_are_dropped_and_long_ones_cut() -> None:
    """A summary that only restates the headline is no summary; a long one is shortened."""
    long = "word " * 400
    articles = parse_articles(
        [_row(1, "Apple shares slip", summary="Apple shares slip"), _row(2, "Long", summary=long)],
        WINDOW_START,
    )

    assert articles[0].summary is None
    assert articles[1].summary is not None
    assert len(articles[1].summary) <= news.SUMMARY_MAX_CHARS + 1
    assert articles[1].summary.endswith("…")


def test_rows_without_headline_link_or_time_in_the_window_are_skipped() -> None:
    """Malformed rows and articles from before the window are left out."""
    rows: list[Any] = [
        _row(1, ""),
        _row(1, "No link", url="javascript:alert(1)"),
        _row(1, "No time", datetime=0),
        _row(24 * 30, "Too old"),
        "not a row",
        _row(1, "Kept"),
    ]

    assert [a.headline for a in parse_articles(rows, WINDOW_START)] == ["Kept"]


def test_unexpected_payload_is_an_error() -> None:
    """Finnhub answering with something other than a list is a fetch error."""
    with pytest.raises(NewsFetchError):
        parse_articles({"error": "bad"}, WINDOW_START)


@pytest.mark.parametrize(
    ("symbol", "expected"),
    [("aapl", "AAPL"), ("BRK-B", "BRK.B"), ("RY.TO", "RY.TO"), (" msft ", "MSFT")],
)
def test_symbols_are_named_as_finnhub_names_them(symbol: str, expected: str) -> None:
    """Share classes take a dot, and listings with an exchange suffix are kept."""
    assert finnhub_symbol(symbol) == expected


# Fetching.


@pytest.mark.asyncio
async def test_fetches_two_weeks_with_the_key_in_a_header() -> None:
    """The window ends today, and the key never appears in the URL."""
    client, requests = _finnhub()

    result = await fetch_company_news("aapl", client=client)

    assert (result.symbol, result.start, result.end) == ("AAPL", date(2026, 10, 9), NOW.date())
    assert len(result.articles) == 3
    (request,) = requests
    assert request.url.params["symbol"] == "AAPL"
    assert (request.url.params["from"], request.url.params["to"]) == ("2026-10-09", "2026-10-22")
    assert request.headers["X-Finnhub-Token"] == KEY
    assert KEY not in str(request.url)


@pytest.mark.asyncio
async def test_news_is_reused_while_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second request within ten minutes is served without asking Finnhub."""
    client, requests = _finnhub()
    await fetch_company_news("AAPL", client=client)
    monkeypatch.setattr(news, "_now", lambda: NOW + timedelta(minutes=5))
    await fetch_company_news("AAPL", client=client)
    monkeypatch.setattr(news, "_now", lambda: NOW + timedelta(minutes=11))
    await fetch_company_news("AAPL", client=client)

    assert len(requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        lambda request: httpx2.Response(429, headers={"retry-after": "30"}),
        lambda request: httpx2.Response(500),
    ],
)
async def test_kept_news_stands_in_when_finnhub_fails(
    monkeypatch: pytest.MonkeyPatch, failure: Handler
) -> None:
    """Rate limits and outages serve the last answer, marked stale."""
    client, _ = _finnhub()
    fresh = await fetch_company_news("AAPL", client=client)
    monkeypatch.setattr(news, "_now", lambda: NOW + timedelta(hours=1))
    failing, _ = _finnhub(failure)

    stale = await fetch_company_news("AAPL", client=failing)

    assert stale.stale
    assert stale.articles == fresh.articles


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, NewsNotConfiguredError),
        (403, NewsPlanError),
        (429, NewsRateLimitError),
        (502, NewsFetchError),
    ],
)
async def test_errors_are_classified(status: int, error: type[Exception]) -> None:
    """Rejected keys, plan limits, rate limits, and outages raise distinct errors."""
    client, _ = _finnhub(lambda request: httpx2.Response(status, json={"error": "x"}))

    with pytest.raises(error):
        await fetch_company_news("AAPL", client=client)


@pytest.mark.asyncio
async def test_rate_limit_carries_retry_after() -> None:
    """Finnhub's Retry-After is passed on."""
    client, _ = _finnhub(lambda request: httpx2.Response(429, headers={"retry-after": "12"}))

    with pytest.raises(NewsRateLimitError) as caught:
        await fetch_company_news("AAPL", client=client)

    assert caught.value.retry_after == 12


@pytest.mark.asyncio
async def test_unreachable_finnhub_is_a_fetch_error() -> None:
    """A transport failure with nothing kept is a fetch error."""

    def unreachable(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down", request=request)

    client, _ = _finnhub(unreachable)

    with pytest.raises(NewsFetchError):
        await fetch_company_news("AAPL", client=client)


@pytest.mark.asyncio
async def test_rejected_key_is_not_masked_by_kept_news(monkeypatch: pytest.MonkeyPatch) -> None:
    """A rejected key is reported even when earlier news is kept."""
    client, _ = _finnhub()
    await fetch_company_news("AAPL", client=client)
    monkeypatch.setattr(news, "_now", lambda: NOW + timedelta(hours=1))
    rejecting, _ = _finnhub(lambda request: httpx2.Response(401))

    with pytest.raises(NewsNotConfiguredError):
        await fetch_company_news("AAPL", client=rejecting)


@pytest.mark.asyncio
async def test_without_a_key_nothing_is_requested() -> None:
    """A user without a Finnhub key is told to add one, and Finnhub is not asked."""
    use_provider_keys(ProviderKeys())
    client, requests = _finnhub()

    with pytest.raises(NewsNotConfiguredError):
        await fetch_company_news("AAPL", client=client)

    assert requests == []


@pytest.mark.asyncio
async def test_indexes_have_no_news() -> None:
    """Index symbols are answered with no articles, without a request."""
    client, requests = _finnhub()

    result = await fetch_company_news("^GSPC", client=client)

    assert result.articles == [] and requests == []


# Overview and context.


def _news(hours: list[float], sources: list[str] | None = None) -> CompanyNews:
    articles = [
        NewsArticle(
            published_at=NOW - timedelta(hours=h),
            headline=f"AAPL story {i}",
            summary="s " * 300,
            source=(sources or ["Reuters"] * len(hours))[i],
            url=f"https://news.example.com/{i}",
        )
        for i, h in enumerate(hours)
    ]
    return CompanyNews(
        symbol="AAPL", start=date(2026, 10, 9), end=NOW.date(), articles=articles, fetched_at=NOW
    )


def test_overview_counts_by_day_source_and_recency() -> None:
    """Every day of the window is listed, and the last day and week are counted."""
    overview = summarize_news(
        _news([1, 2, 30, 24 * 8, 24 * 8 + 1], ["Reuters", "Yahoo", "Reuters", "Reuters", "WSJ"]),
        NOW,
    )

    assert overview.total_articles == 5
    assert (overview.last_day_articles, overview.last_week_articles) == (2, 3)
    assert len(overview.daily) == 14 and overview.daily[0].day == date(2026, 10, 9)
    assert sum(day.articles for day in overview.daily) == 5
    assert overview.busiest_day is not None and overview.busiest_day.day == NOW.date()
    assert [(s.source, s.articles) for s in overview.sources][0] == ("Reuters", 3)
    assert overview.daily_average == pytest.approx(5 / 14)
    assert overview.latest_at == NOW - timedelta(hours=1)


def test_overview_of_no_news() -> None:
    """Without articles there is no busiest day or latest article."""
    overview = summarize_news(_news([]), NOW)

    assert overview.total_articles == 0
    assert overview.busiest_day is None and overview.latest_at is None
    assert overview.sources == []


def test_context_gives_the_newest_articles_briefly() -> None:
    """Claude sees the newest articles with shortened summaries, and the full count."""
    context = news_context(_news([float(h) for h in range(CONTEXT_ARTICLES + 10)]), NOW)

    assert context.total_articles == CONTEXT_ARTICLES + 10
    assert len(context.articles) == CONTEXT_ARTICLES
    assert context.articles[0].headline == "AAPL story 0"
    assert context.articles[0].summary is not None and len(context.articles[0].summary) <= 301
    # The Stock page's overview comes too: the days, the busiest, who wrote, and the tone.
    assert sum(context.daily_articles) == context.total_articles
    assert context.busiest_day is not None and context.daily_average
    assert context.top_sources and len(context.top_sources) <= 5
    assert context.last_day_articles is not None
    assert context.good_news is not None and context.bad_news is not None


# The route.

client = TestClient(app)


def test_route_returns_overview_and_newest_articles(
    user: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route counts every article but lists only ``limit``."""

    async def fake_news(symbol: str) -> CompanyNews:
        return _news([1, 2, 3])

    monkeypatch.setattr(news_route, "fetch_company_news", fake_news)

    response = client.get("/api/v1/stocks/AAPL/news", params={"limit": 2})

    assert response.status_code == 200
    body = response.json()
    assert body["overview"]["total_articles"] == 3
    assert [a["headline"] for a in body["articles"]] == ["AAPL story 0", "AAPL story 1"]
    assert body["notice"] is None


def test_route_notes_stale_news(user: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kept news is served with a notice of when it was fetched."""

    async def fake_news(symbol: str) -> CompanyNews:
        return _news([1]).model_copy(update={"stale": True})

    monkeypatch.setattr(news_route, "fetch_company_news", fake_news)

    body = client.get("/api/v1/stocks/AAPL/news").json()

    assert "2026-10-22 15:00 UTC" in body["notice"]


@pytest.mark.parametrize(
    ("error", "status", "retry_after"),
    [
        (NewsNotConfiguredError("no key"), 403, None),
        (NewsPlanError("plan"), 402, None),
        (NewsRateLimitError("limited", 30), 429, "30"),
        (NewsFetchError("down"), 502, None),
    ],
)
def test_route_errors(
    user: object,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    status: int,
    retry_after: str | None,
) -> None:
    """Finnhub failures map to the statuses the docs give."""

    async def failing(symbol: str) -> CompanyNews:
        raise error

    monkeypatch.setattr(news_route, "fetch_company_news", failing)

    response = client.get("/api/v1/stocks/AAPL/news")

    assert response.status_code == status
    assert response.headers.get("retry-after") == retry_after


def test_publisher_suffix_is_dropped_from_headlines() -> None:
    """A headline ending with its source's name, as aggregated wire stories do, drops it."""
    articles = parse_articles(
        [
            _row(1, "Stocks rise - Reuters", source="Reuters"),
            _row(2, "Rates - fall", source="CNBC"),
        ],
        WINDOW_START,
    )

    assert [a.headline for a in articles] == ["Stocks rise", "Rates - fall"]


def test_company_headlines_are_scored_by_what_they_mean_for_the_shares() -> None:
    """Results, guidance, and deals that name the ticker, from a major publisher, score above
    a passing mention; older headlines fade."""
    now = datetime(2026, 11, 3, 12, tzinfo=timezone.utc)

    def article(headline: str, source: str = "Reuters", hours: float = 1) -> NewsArticle:
        return NewsArticle(
            published_at=now - timedelta(hours=hours),
            headline=headline,
            source=source,
            url=f"https://example.com/{len(headline)}-{hours}",
        )

    big = company_headline_importance(
        article("AAPL beats earnings estimates and raises guidance"), "AAPL", now
    )
    passing = company_headline_importance(
        article("Five gadgets to buy this holiday", source="Yahoo"), "AAPL", now
    )
    stale = company_headline_importance(
        article("AAPL beats earnings estimates and raises guidance", hours=120), "AAPL", now
    )

    assert 0 <= passing < stale < big <= 1
    assert big > 0.9
    scored = score_company_news(
        [article("Apple to buy a chip maker in $3 billion deal")], "AAPL", now, ["Apple Inc."]
    )
    assert scored[0].importance is not None and scored[0].importance > stale


def test_context_keeps_the_headlines_that_matter_over_the_newest_chatter() -> None:
    news = _news([float(h) for h in range(CONTEXT_ARTICLES + 10)])
    results = news.articles[-1].model_copy(
        update={"headline": "AAPL beats on earnings, lifts guidance"}
    )
    news = news.model_copy(update={"articles": [*news.articles[:-1], results]})

    context = news_context(news, NOW)

    assert len(context.articles) == CONTEXT_ARTICLES
    assert context.articles[-1].headline == results.headline


# Nvidia's news on November 25, 2026: Finnhub tagged results from Dick's Sporting Goods,
# Dell, and Hewlett Packard Enterprise with NVDA, since each mentions Nvidia's chips or
# names it among other stocks, and they topped the list.
NVDA_NOW = datetime(2026, 11, 25, 6, 25, tzinfo=timezone.utc)
NVDA_NAME = "NVIDIA CORP"


def _nvda(
    headline: str,
    summary: str | None,
    source: str,
    hours: float,
    tickers: list[str] | None = None,
    relevance: float | None = None,
) -> NewsArticle:
    return NewsArticle(
        published_at=NVDA_NOW - timedelta(hours=hours),
        headline=headline,
        summary=summary,
        source=source,
        url=f"https://news.example.com/{abs(hash(headline)) % 100_000}",
        tickers=tickers,
        relevance=relevance,
    )


ELSEWHERE = [
    _nvda(
        "Dick's Sporting Goods (DKS) Q3 earnings beat estimates, raises full-year guidance",
        "Dick's Sporting Goods reported adjusted earnings of $3.21 a share, topping estimates "
        "as comparable sales rose 4.5%. Retail stocks rallied while Nvidia slipped.",
        "Reuters",
        2,
    ),
    _nvda(
        "Dell stock jumps as AI server orders hit a record; outlook raised",
        "Dell Technologies lifted its full-year revenue forecast after orders for AI servers "
        "built on Nvidia chips surged to $12.3 billion in the quarter.",
        "CNBC",
        3,
    ),
    _nvda(
        "Hewlett Packard Enterprise to cut jobs after quarterly profit misses",
        "HPE said it would lay off about 2,500 people as demand for its networking gear "
        "slowed. It also sells servers with Nvidia's GPUs.",
        "Bloomberg",
        4,
        tickers=["HPE", "NVDA", "DELL", "SMCI"],
    ),
]
"""Stories about other companies, on topics and from publishers that score high."""

ABOUT_NVDA = [
    _nvda(
        "Nvidia stock slips as investors weigh AI spending",
        "Shares of Nvidia fell 2% in premarket trading.",
        "Motley Fool",
        20,
    ),
    _nvda("Is NVDA a buy before the holidays?", None, "Zacks", 40),
    _nvda(
        "Chipmaker's record quarter lifts its shares",
        "Nvidia reported record data center revenue. Nvidia's chief executive said demand "
        "for its Blackwell chips stays strong.",
        "Investor's Business Daily",
        70,
    ),
    _nvda(
        "Why one analyst sees more upside for the AI leader",
        "A note on the chip designer's data center business and its supply of memory.",
        "Benzinga",
        30,
        tickers=["NVDA"],
        relevance=0.82,
    ),
]
"""Stories about Nvidia, some plain, minor, or days old."""


def test_articles_about_other_companies_rank_below_every_one_about_the_company() -> None:
    """Results from Dick's, Dell, and HPE that mention Nvidia rank below Nvidia's own news,
    however strong their topics and publishers, and with or without Nvidia's name."""
    for names in ([NVDA_NAME], []):
        company = company_names("NVDA", *names)
        own = [company_headline_importance(a, company, NVDA_NOW) for a in ABOUT_NVDA]
        if not names:
            # Without the name, only the articles naming the ticker or scored by the
            # provider count as Nvidia's.
            own = own[1:2] + own[3:]
        other = [company_headline_importance(a, company, NVDA_NOW) for a in ELSEWHERE]
        assert min(own) > max(other), (names, own, other)


def test_the_route_ranks_news_by_the_name_the_sec_lists(
    user: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    articles = sorted(ELSEWHERE + ABOUT_NVDA, key=lambda a: a.published_at, reverse=True)

    async def fake_news(symbol: str) -> CompanyNews:
        return CompanyNews(
            symbol="NVDA",
            start=date(2026, 11, 12),
            end=date(2026, 11, 25),
            articles=articles,
            fetched_at=NVDA_NOW,
        )

    async def fake_name(symbol: str) -> str | None:
        assert symbol == "NVDA"
        return NVDA_NAME

    monkeypatch.setattr(news_route, "fetch_company_news", fake_news)
    monkeypatch.setattr(news_route, "company_name", fake_name)

    body = client.get("/api/v1/stocks/NVDA/news").json()

    ranked = sorted(body["articles"], key=lambda a: -a["importance"])
    assert {a["headline"] for a in ranked[:4]} == {a.headline for a in ABOUT_NVDA}
    assert ranked[3]["importance"] > ranked[4]["importance"]
    hpe = next(a for a in body["articles"] if a["headline"].startswith("Hewlett"))
    assert hpe["tickers"] == ["HPE", "NVDA", "DELL", "SMCI"]
    about = {a["headline"] for a in body["articles"] if a["about_company"]}
    assert about == {a.headline for a in ABOUT_NVDA}


def test_stock_reports_get_the_company_s_own_news_first() -> None:
    """Claude is given the articles about the company when only a few fit."""
    articles = sorted(ELSEWHERE + ABOUT_NVDA, key=lambda a: a.published_at, reverse=True)
    news = CompanyNews(
        symbol="NVDA",
        start=date(2026, 11, 12),
        end=date(2026, 11, 25),
        articles=articles,
        fetched_at=NVDA_NOW,
    )

    context = news_context(news, NVDA_NOW, [NVDA_NAME])
    best = sorted(context.articles, key=lambda headline: headline.rank or 0)[: len(ABOUT_NVDA)]

    assert {headline.headline for headline in best} == {a.headline for a in ABOUT_NVDA}


@pytest.mark.parametrize(
    ("symbol", "name", "text", "named"),
    [
        ("NVDA", "NVIDIA CORP", "Nvidia's chips sell out", True),
        ("NVDA", "NVIDIA CORP", "NVDA slips", True),
        ("NVDA", "NVIDIA CORP", "$NVDA slips", True),
        ("NVDA", "NVIDIA CORP", "nvda slips", False),
        ("NVDA", "NVIDIA CORP", "NVDAX fund grows", False),
        ("HPE", "HEWLETT PACKARD ENTERPRISE CO", "Hewlett-Packard Enterprise cuts jobs", True),
        ("HPE", "HEWLETT PACKARD ENTERPRISE CO", "Hewlett cuts jobs", True),
        ("DKS", "DICK'S SPORTING GOODS, INC.", "Dick's lifts its outlook", True),
        ("META", "Meta Platforms, Inc.", "Meta launches glasses", True),
        ("META", "Meta Platforms, Inc.", "Metaverse spending slows", False),
        ("AXP", "AMERICAN EXPRESS CO", "American Express beats", True),
        ("AXP", "AMERICAN EXPRESS CO", "American Airlines beats", False),
        ("AMZN", "AMAZON COM INC", "Amazon opens a store", True),
        ("BRK-B", "BERKSHIRE HATHAWAY INC", "BRK.B rises", True),
        ("F", "FORD MOTOR CO", "Ford (F) recalls trucks", True),
        ("F", "FORD MOTOR CO", "Grade F for the quarter", False),
        ("ON", "ON SEMICONDUCTOR CORP", "Stocks rise on hopes", False),
        ("ON", "ON SEMICONDUCTOR CORP", "Onsemi (ON) tops estimates", True),
        ("AAPL", "Apple Inc.", "APPLE AND AAPL SHARES", True),
    ],
)
def test_headlines_name_a_company_by_ticker_or_name(
    symbol: str, name: str, text: str, named: bool
) -> None:
    assert bool(company_names(symbol, name).mentions(text)) is named


def test_focus_weighs_the_headline_the_summary_and_the_provider() -> None:
    company = company_names("NVDA", NVDA_NAME)

    def focus(
        headline: str,
        summary: str | None = None,
        tickers: list[str] | None = None,
        relevance: float | None = None,
    ) -> float:
        return company_focus(_nvda(headline, summary, "Reuters", 1, tickers, relevance), company)

    late = "Chip stocks were mixed in a quiet session on Tuesday, while Nvidia edged up."
    assert focus("Nvidia unveils a chip") >= ABOUT_COMPANY
    assert focus("Chip stocks drift", late) < ABOUT_COMPANY
    assert focus("Chip stocks drift", "Nvidia rose. Nvidia's chips sold out.") >= ABOUT_COMPANY
    assert focus("Chip stocks drift", relevance=0.7) >= ABOUT_COMPANY
    assert focus("Chip stocks drift", relevance=0.1) == 0
    # Another company's ticker in the headline marks it as that company's story.
    assert focus("Dell (DELL) jumps", "Nvidia rose. Nvidia's chips sold out.") < ABOUT_COMPANY
    assert focus("Nvidia and Dell (DELL) jump") >= ABOUT_COMPANY
    # Each further company tagged takes a little off, never enough to drop a headline.
    one = focus("Chip stocks drift", "Nvidia rose. Nvidia's chips sold out.", ["NVDA"])
    many = focus("Chip stocks drift", "Nvidia rose. Nvidia's chips sold out.", ["NVDA", "AMD"])
    assert many < one
    assert focus("Nvidia jumps", tickers=["NVDA", "A", "B", "C", "D", "E", "F"]) >= ABOUT_COMPANY


def test_finnhub_tags_are_kept() -> None:
    [article] = parse_articles([_row(1, "Chips rally", related="NVDA, dell,brk.b")], WINDOW_START)
    [untagged] = parse_articles([_row(1, "Chips rally", related="")], WINDOW_START)

    assert article.tickers == ["NVDA", "DELL", "BRK-B"]
    assert untagged.tickers is None


def test_counts_say_when_they_begin_after_the_window_starts() -> None:
    """When the provider sent only its newest articles, the overview says when its counts
    begin, averages over those days, and Claude is told."""
    news = _news([1, 2, 24 * 3]).model_copy(update={"counted_from": NOW - timedelta(hours=72)})

    overview = summarize_news(news, NOW)
    context = news_context(news, NOW)

    assert overview.counted_from == NOW - timedelta(hours=72)
    assert overview.daily_average == pytest.approx(3 / 4)
    assert context.counted_from == overview.counted_from and context.provider == "finnhub"


def _story(
    headline: str, summary: str | None = None, source: str = "Yahoo", url: str = ""
) -> NewsArticle:
    return NewsArticle(
        published_at=NVDA_NOW - timedelta(hours=len(headline) % 40),
        headline=headline,
        summary=summary,
        source=source,
        url=url or f"https://example.com/{abs(hash(headline))}",
    )


ZOETIS = ("ZTS", "ZOETIS INC.")


@pytest.mark.parametrize(
    ("headline", "summary", "source"),
    [
        (
            "Animal Vaccines Market Report 2026: Zoetis, Merck, and Elanco Lead",
            None,
            "Yahoo",
        ),
        ("Veterinary Medicine Industry Forecast to 2032 with Profiles of Zoetis", None, "Yahoo"),
        ("Global Pet Care Market Size, Share, and Trends Analysis Report 2025-2033", None, "Yahoo"),
        ("Companion Animal Diagnostics Market Grows at a CAGR of 8.4%", None, "GlobeNewswire"),
        ("Animal Health Market to Reach $112.3 Billion by 2031", None, "Yahoo"),
        (
            "Livestock Monitoring Opportunities and Strategies",
            'The "Livestock Monitoring" report has been added to ResearchAndMarkets.com\'s '
            "offering. Companies include Zoetis.",
            "Business Wire",
        ),
        ("Pet Medicines: Key Players and Trends", None, "Research and Markets"),
    ],
)
def test_market_research_ads_are_no_news_of_a_company(
    headline: str, summary: str | None, source: str
) -> None:
    ad = _story(headline, summary, source)
    news = _story("Zoetis raises its dividend")

    kept, _ = company_articles([ad, news], company_names(*ZOETIS))

    assert kept == [news]
    assert company_focus(ad, company_names(*ZOETIS)) == 0


@pytest.mark.parametrize(
    ("symbol", "name", "headline"),
    [
        ("NVDA", "NVIDIA CORP", "Nvidia sees the AI chip market reaching $1 trillion by 2030"),
        ("NVDA", "NVIDIA CORP", "Stock market forecast: what analysts see from 2027 to 2030"),
        ("NVDA", "NVIDIA CORP", "Why the market punished chip stocks after a strong report"),
        ("Z", "ZILLOW GROUP, INC.", "Zillow's Rental Market Report 2026 shows rents cooling"),
        ("Z", "ZILLOW GROUP, INC.", "Housing market report 2026: prices to slip by 2027"),
        ("ZTS", "ZOETIS INC.", "Zoetis grows its market share after a strong quarterly report"),
        ("ZTS", "ZOETIS INC.", "Animal health industry leader raises its 2027 forecast"),
        ("GRMN", "GARMIN LTD", "Labor market report shows 120,000 jobs added"),
        ("TSLA", "TESLA, INC.", "Tesla loses market share in Europe, industry report says"),
        ("TSLA", "TESLA, INC.", "EV price war deepens"),
    ],
)
def test_ordinary_headlines_about_markets_are_kept(symbol: str, name: str, headline: str) -> None:
    story = _story(headline)

    assert company_articles([story], company_names(symbol, name))[0] == [story]


@pytest.mark.parametrize(
    ("symbol", "name", "headline", "summary"),
    [
        # Futures symbols: copper's news for Hamilton, and oil's for Colgate.
        ("HG", "HAMILTON INSURANCE GROUP, LTD.", "Copper hits a record as supply tightens", None),
        ("CL", "COLGATE PALMOLIVE CO", "Oil outlook: crude slips below $60", "WTI (CL) fell."),
        # The same ticker on an exchange abroad.
        ("CNC", "CENTENE CORP", "Canada Nickel (TSXV: CNC) closes its financing", None),
        # Another company whose name begins alike.
        ("THC", "TENET HEALTHCARE CORP", "Tenet Fintech Group Inc. announces results", None),
        (
            "DD",
            "DUPONT DE NEMOURS, INC.",
            "Miami's finest cars go under the hammer",
            "The duPont REGISTRY lists the ten most expensive. DuPont said bids open Friday.",
        ),
    ],
)
def test_stories_filed_under_the_wrong_company_are_left_out(
    symbol: str, name: str, headline: str, summary: str | None
) -> None:
    story = _story(headline, summary)

    assert company_articles([story], company_names(symbol, name))[0] == []


@pytest.mark.parametrize(
    ("symbol", "name", "headline", "summary"),
    [
        ("HG", "HAMILTON INSURANCE GROUP, LTD.", "Hamilton prices its share sale", None),
        ("HG", "HAMILTON INSURANCE GROUP, LTD.", "Reinsurer lifts payout (NYSE: HG)", None),
        ("CL", "COLGATE PALMOLIVE CO", "Staples rally as oil slides", "Colgate rose 2%."),
        ("CNC", "CENTENE CORP", "Centene cuts its outlook; CNC falls 9%", None),
        ("CNC", "CENTENE CORP", "Is CNC a buy after its slide?", None),
        ("THC", "TENET HEALTHCARE CORP", "Tenet lifts guidance on strong volumes", None),
        (
            "THC",
            "TENET HEALTHCARE CORP",
            "Tenet Fintech and Tenet Healthcare: which is which?",
            None,
        ),
        ("DD", "DUPONT DE NEMOURS, INC.", "DuPont to sell its aramids business", None),
        ("SHOP", "SHOPIFY INC.", "Shopify (TSX: SHOP) tops estimates", None),
        # An ordinary story that never names the company is kept, ranked low.
        ("NVDA", "NVIDIA CORP", "Chip stocks slip on export worries", None),
    ],
)
def test_ordinary_news_is_kept_whatever_the_ticker(
    symbol: str, name: str, headline: str, summary: str | None
) -> None:
    story = _story(headline, summary)

    assert company_articles([story], company_names(symbol, name))[0] == [story]


def test_a_ticker_seen_abroad_needs_the_company_s_name_in_every_story() -> None:
    """Once Canada Nickel's "(TSXV: CNC)" is among Centene's stories, one that names
    neither Centene nor its ticker's exchange may be Canada Nickel's as well."""
    abroad = _story("Canada Nickel (TSXV: CNC) closes its financing")
    unnamed = _story("Drilling at Crawford extends the nickel zone")
    own = _story("Centene cuts its outlook")

    company = company_names("CNC", "CENTENE CORP")
    assert company_articles([unnamed, own], company)[0] == [unnamed, own]
    assert company_articles([abroad, unnamed, own], company)[0] == [own]


def test_a_company_whose_name_is_unknown_loses_no_story_to_its_ticker() -> None:
    story = _story("Copper hits a record as supply tightens")

    assert company_articles([story], company_names("HG"))[0] == [story]


@pytest.mark.parametrize(
    ("symbol", "name", "first", "again"),
    [
        (
            "FIS",
            "FIDELITY NATIONAL INFORMATION SERVICES, INC.",
            "FIS names Jane Roe chief financial officer",
            "FIS stock slips as finance chief exits, with Jane Roe to take over",
        ),
        (
            "RKLB",
            "ROCKET LAB CORP",
            "Rocket Lab to buy Iridium for $8 billion",
            "Rocket Lab shares fall on Iridium deal",
        ),
        (
            "JLL",
            "JONES LANG LASALLE INC",
            "JLL closes $2 billion property fund",
            "JLL raises $2bn for its latest property fund, topping its target",
        ),
    ],
)
def test_two_articles_on_one_event_do_not_take_two_places(
    symbol: str, name: str, first: str, again: str
) -> None:
    """The second is kept as a backup, after every other event's article."""
    stories = [_story(first), _story(again), _story("Regulators open a safety review")]
    stories = [story.model_copy(update={"published_at": NVDA_NOW}) for story in stories]

    ordered = events_first(stories, company_names(symbol, name))

    assert [story.headline for story in ordered] == [first, stories[2].headline, again]
    # Weeks apart, they are two events.
    late = stories[1].model_copy(update={"published_at": NVDA_NOW - timedelta(days=9)})
    apart = [stories[0], late, stories[2]]
    assert events_first(apart, company_names(symbol, name)) == apart


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Mizuho raises Nvidia price target to $300", "Barclays raises Nvidia price target"),
        ("Nvidia wins $2 billion Navy contract", "Nvidia sets $2 billion buyback"),
        ("Nvidia's third-quarter results top estimates", "Nvidia names a new finance chief"),
        ("Why Nvidia stock is falling today", "Nvidia stock: is it a buy now?"),
    ],
)
def test_different_events_keep_their_places(one: str, other: str) -> None:
    stories = [_story(one), _story(other), _story("Nvidia sued over its patents")]
    stories = [story.model_copy(update={"published_at": NVDA_NOW}) for story in stories]

    assert events_first(stories, company_names("NVDA", NVDA_NAME)) == stories


def test_a_story_yahoo_links_twice_is_given_once() -> None:
    stub = "https://finance.yahoo.com/m/1c2d3e4f-aaaa-bbbb-cccc-0123456789ab"
    stories = [
        _story("Nvidia unveils a chip", url=f"{stub}/nvidia-unveils-a-chip.html"),
        _story("Nvidia Unveils a New Chip", url=f"{stub}/nvidia-unveils.html?guccounter=1"),
        _story("Nvidia opens a lab", url=stub.replace("1c2d", "9f8e")),
    ]

    kept, _ = company_articles(stories, company_names("NVDA", NVDA_NAME))

    assert kept == [stories[0], stories[2]]


def test_a_crafted_headline_is_judged_quickly() -> None:
    company = company_names("CNC", "CENTENE CORP")
    crafted = ["market report 2025 ", "market reach billion ", "TSX: ", "industry size ", "$1 "]
    began = time.monotonic()
    company_articles([_story(words * 2_000) for words in crafted], company)
    assert time.monotonic() - began < 2
