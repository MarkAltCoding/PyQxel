"""The publisher's own link for each article Claude outside the app reads: a story Finnhub
lists only through its redirect is found in another key's news first, the cheapest first,
and Finnhub is asked only for the rest, EODHD's free calls kept for what Finnhub refuses."""

import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest

from app.ai import outside_articles as outside
from app.data import alpha_vantage_news, article_links, articles, keyed_news, tiingo_news
from app.data.alpha_vantage_news import FeedArticle
from app.data.fetcher import DataFetchError
from app.models.news import CompanyNews, NewsArticle, NewsHeadline
from app.stats.evidence import PICKS_ARTICLE_CHARS

MOMENT = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)


def _finnhub(number: int, headline: str, at: datetime = MOMENT) -> NewsHeadline:
    return NewsHeadline(published_at=at, source="Yahoo", headline=headline).linked(
        f"https://finnhub.io/api/news?id={number}", number
    )


def _article(headline: str, url: str, at: datetime = MOMENT) -> NewsArticle:
    return NewsArticle(published_at=at, headline=headline, source="Wire", url=url)


def _news(symbol: str, found: list[NewsArticle]) -> CompanyNews:
    return CompanyNews(
        symbol=symbol,
        start=date(2026, 12, 1),
        end=date(2026, 12, 22),
        articles=found,
        fetched_at=MOMENT,
    )


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Record what each source is asked, with no key's news unless a test gives it, and
    Finnhub's redirect leading to ``https://via-finnhub.example/<id>``."""
    calls: dict[str, list[str]] = {
        "finnhub": [],
        "alpha_vantage": [],
        "tiingo": [],
        "fmp": [],
        "eodhd": [],
    }

    async def resolved(client: object, url: str, patient: bool = False) -> str:
        calls["finnhub"].append(url)
        return url.replace("finnhub.io/api/news?id=", "via-finnhub.example/")

    async def feed() -> list[FeedArticle]:
        calls["alpha_vantage"].append("feed")
        return []

    def company(name: str):  # type: ignore[no-untyped-def]
        async def fetch(symbol: str, days: int, now: datetime) -> CompanyNews | None:
            calls[name].append(symbol)
            return None

        return fetch

    monkeypatch.setattr(articles, "_resolved", resolved)
    monkeypatch.setattr(alpha_vantage_news, "fetch_feed", feed)
    monkeypatch.setattr(tiingo_news, "fetch_company_news", company("tiingo"))
    monkeypatch.setattr(keyed_news, "fetch_fmp_company_news", company("fmp"))
    monkeypatch.setattr(keyed_news, "fetch_eodhd_company_news", company("eodhd"))
    return calls


def _wanted(groups: list[list[NewsHeadline]], names: list[str]) -> articles.WantedArticles:
    async def record() -> articles.WantedArticles:
        with articles.articles_left_unread() as wanted:
            await articles.with_article_texts(groups, 2, PICKS_ARTICLE_CHARS, names=names)
        return wanted[0]

    return asyncio.run(record())


def _listed(groups: list[list[NewsHeadline]], names: list[str]) -> list[str]:
    plan = asyncio.run(outside.outside_articles([_wanted(groups, names)]))
    return [link.link for job in plan.jobs for group in job.groups for link in group.links]


def test_a_story_in_another_keys_news_is_listed_at_the_publishers_link(
    asked: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def tiingo(symbol: str, days: int, now: datetime) -> CompanyNews:
        asked["tiingo"].append(symbol)
        return _news(
            symbol, [_article("Acme raises its outlook", "https://publisher.example/acme")]
        )

    monkeypatch.setattr(tiingo_news, "fetch_company_news", tiingo)
    listed = _listed(
        [[_finnhub(1, "Acme Raises Its Outlook"), _finnhub(2, "Acme hires a CFO")]], ["ACME"]
    )

    assert listed == ["https://publisher.example/acme", "https://via-finnhub.example/2"]
    assert asked["finnhub"] == ["https://finnhub.io/api/news?id=2"], "Finnhub only for the rest"
    assert asked["tiingo"] == ["ACME"] and asked["fmp"] == ["ACME"], "FMP for what Tiingo lacked"
    assert asked["eodhd"] == [], "EODHD's free calls only for what Finnhub refuses"


def test_the_cheapest_key_is_asked_first_and_the_rest_only_for_what_it_lacks(
    asked: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def feed() -> list[FeedArticle]:
        asked["alpha_vantage"].append("feed")
        story = _article(
            "Acme beats estimates", "https://wire.example/acme", MOMENT + timedelta(hours=3)
        )
        return [FeedArticle(article=story, tickers={"ACME": 0.9}, topics=frozenset())]

    monkeypatch.setattr(alpha_vantage_news, "fetch_feed", feed)
    listed = _listed(
        [[_finnhub(1, "Acme beats estimates")], [_finnhub(2, "Acme beats estimates; shares jump")]],
        ["ACME", "ACMF"],
    )

    assert listed[0] == "https://wire.example/acme"
    assert asked["alpha_vantage"] == ["feed"], "one feed for every stock"
    assert "ACME" not in asked["tiingo"], "a story found needs no other key"


@pytest.mark.parametrize(
    ("theirs", "hours", "same"),
    [
        ("ACME raises its outlook!", 30, True),
        ("Acme raises its full-year outlook", 6, True),
        ("Acme raises its full-year outlook", 20, False),
        ("Acme raises its outlook", 40, False),
        ("Acme cuts its outlook after a weak quarter", 1, False),
        ("Acme raises", 1, False),
    ],
)
def test_one_story_is_the_same_or_nearly_the_same_headline_at_about_the_same_moment(
    theirs: str, hours: float, same: bool
) -> None:
    ours = _finnhub(1, "Acme raises its outlook")
    other = _article(theirs, "https://publisher.example/x", MOMENT - timedelta(hours=hours))
    assert article_links.same_story(ours, other) is same


def test_eodhds_free_calls_go_only_to_stories_finnhub_would_not_lead_to(
    asked: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused(client: object, url: str, patient: bool = False) -> str:
        asked["finnhub"].append(url)
        return url

    async def eodhd(symbol: str, days: int, now: datetime) -> CompanyNews:
        asked["eodhd"].append(symbol)
        return _news(symbol, [_article("Acme hires a CFO", "https://eodhd-publisher.example/cfo")])

    monkeypatch.setattr(articles, "_resolved", refused)
    monkeypatch.setattr(keyed_news, "fetch_eodhd_company_news", eodhd)
    listed = _listed([[_finnhub(1, "Acme hires a CFO")]], ["ACME"])

    assert asked["eodhd"] == ["ACME"]
    assert listed == ["https://eodhd-publisher.example/cfo"]


def test_another_keys_link_claude_cannot_read_is_not_used(
    asked: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def tiingo(symbol: str, days: int, now: datetime) -> CompanyNews:
        return _news(symbol, [_article("Acme deal", "https://seekingalpha.com/news/1-acme-deal")])

    monkeypatch.setattr(tiingo_news, "fetch_company_news", tiingo)
    assert _listed([[_finnhub(1, "Acme deal")]], ["ACME"]) == ["https://via-finnhub.example/1"]


def test_a_failing_key_leaves_finnhubs_redirect_to_try(
    asked: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(symbol: str, days: int, now: datetime) -> CompanyNews:
        raise DataFetchError("FMP is down")

    monkeypatch.setattr(keyed_news, "fetch_fmp_company_news", broken)
    assert _listed([[_finnhub(1, "Acme deal")]], ["ACME"]) == ["https://via-finnhub.example/1"]


def _labeled(number: int, side: str, finnhub: bool) -> NewsHeadline:
    link = (
        f"https://finnhub.io/api/news?id={number}" if finnhub else f"https://news.example/{number}"
    )
    return NewsHeadline(
        published_at=MOMENT - timedelta(hours=number),
        source="Wire",
        headline=f"story {number}",
        sentiment=side,  # type: ignore[arg-type]
    ).linked(link, number)


def test_a_link_finnhub_would_not_lead_to_gives_its_place_to_the_next_of_its_side(
    asked: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused(client: object, url: str, patient: bool = False) -> str:
        asked["finnhub"].append(url)
        number = url.rsplit("=", 1)[1]
        return url if number in ("0", "3") else f"https://publisher.example/{number}"

    monkeypatch.setattr(articles, "_resolved", refused)
    group = [
        _labeled(0, "negative", True),
        _labeled(1, "positive", False),
        _labeled(2, "positive", False),
        _labeled(3, "negative", True),
        _labeled(4, "negative", True),
    ]
    plan = asyncio.run(outside.outside_articles([_wanted([group], ["ACME"])]))
    [listed] = plan.jobs[0].groups
    first = [link.link for link in listed.links if link.first]

    assert "https://publisher.example/4" in first, "the next bad news in its place"
    assert listed.count == 2 and "https://news.example/1" in first
    assert "https://finnhub.io/api/news?id=4" in asked["finnhub"], "the new backup was followed"


@pytest.mark.parametrize("placed", ["none", "some", "all"])
def test_no_batch_ever_lists_a_providers_redirecting_link(
    asked: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch, placed: str
) -> None:
    async def resolved(client: object, url: str, patient: bool = False) -> str:
        number = int(url.rsplit("=", 1)[1])
        follows = placed == "all" or (placed == "some" and number % 2 == 0)
        return f"https://publisher.example/{number}" if follows else url

    monkeypatch.setattr(articles, "_resolved", resolved)
    groups = [
        [
            _labeled(10 * g + n, ("positive", "negative", "neutral")[n % 3], n % 4 != 3)
            for n in range(9)
        ]
        for g in range(6)
    ]
    wanted = _wanted(groups, [f"S{g}" for g in range(6)])
    plan = asyncio.run(outside.outside_articles([wanted]))
    # Even handed no places at all, the jobs list no redirect.
    bare = outside.article_jobs([wanted], {})

    links = [
        link.link
        for jobs in (plan.jobs, bare)
        for job in jobs
        for group in job.groups
        for link in group.links
    ]
    links += [link for batch in plan.batches for group in batch.groups for link in group.links]
    assert links, "every case still lists articles"
    assert not any(articles.redirecting(link) for link in links)
    assert not any(
        host in batch.prompt for batch in plan.batches for host in articles.REDIRECT_HOSTS
    )


def test_backups_past_the_first_rounds_are_placed_when_finnhub_refuses_the_first(
    asked: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def resolved(client: object, url: str, patient: bool = False) -> str:
        asked["finnhub"].append(url)
        number = int(url.rsplit("=", 1)[1])
        return url if number < 6 else f"https://publisher.example/{number}"

    monkeypatch.setattr(articles, "_resolved", resolved)
    group = [_labeled(n, "negative", True) for n in range(10)]

    async def listed() -> list[str]:
        with articles.articles_left_unread() as wanted:
            await articles.with_article_texts([group], 1, PICKS_ARTICLE_CHARS, names=["ACME"])
        plan = await outside.outside_articles(wanted)
        return [link.link for link in plan.jobs[0].groups[0].links if link.first]

    assert asyncio.run(listed()) == ["https://publisher.example/6"]
