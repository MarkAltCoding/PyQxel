"""A Claude's Picks prompt's news articles written up in Claude outside the app: the same
articles chosen as in the app, none read on the key, split into batches to paste into
claude.ai, and the answers pasted back to complete the prompt, in the app's layout."""

import asyncio
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, cast
from uuid import UUID

import httpx2
import pytest
from sqlalchemy import select
from fastapi.testclient import TestClient

from app.ai import articles as articles_ai
from app.ai import outside_articles as outside
from app.ai.articles import BRIEF_SCOPE, unread_reason
from app.ai.picks import picks_messages
from app.core.cache import configure_cache
from app.api.v1.endpoints import markets as markets_route
from app.api.v1.endpoints import picks as picks_route
from app.data import articles
from app.data.pacing import shared_pacer
from app.db.picks import list_costs
from app.db.session import get_sessionmaker
from app.db.tables import PublisherOutcomeRecord
from app.db.users import User
from app.jobs import nightly as job
from app.main import app
from app.models.markets import MarketContext
from app.models.news import CompanyNews, NewsArticle, NewsHeadline
from app.models.outside_articles import (
    ArticleAnswer,
    ArticleGroup,
    ArticleJob,
    BatchGroup,
    OutsideLink,
    SITE_REASONS,
)
from app.models.picks import CandidateEvents, PicksContext, PicksRequest
from app.stats.evidence import PICKS_ARTICLE_CHARS, article_shares
from app.stats.picks_stats import ListCost, ai_cost
from tests.test_background_picks import BODY, URL, _stored, key, started  # noqa: F401
from tests.conftest import make_user
from tests.test_nightly_refresh import FINNHUB, _headers, _key_for, encryption  # noqa: F401
from tests.test_picks import PICKS, REPORT, screener, unpriced  # noqa: F401

client = TestClient(app)
MOMENT = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)


def _labeled(name: str, rank: int, sentiment: str | None, source: str = "Wire") -> NewsHeadline:
    return NewsHeadline(
        published_at=MOMENT - timedelta(hours=rank),
        source=source,
        headline=name,
        sentiment=sentiment,  # type: ignore[arg-type]
    ).linked(f"https://news.example/{name}", rank)


@pytest.fixture
def no_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any attempt to read an article on the server or on the key."""

    async def refused(urls: list[str], max_chars: int) -> dict[str, str]:
        raise AssertionError(f"an article was read: {urls}")

    monkeypatch.setattr(articles, "read_articles", refused)


def _wanted(groups: list[list[NewsHeadline]], each: int, **options: Any) -> articles.WantedArticles:
    with articles.articles_left_unread() as wanted:
        given = asyncio.run(
            articles.with_article_texts(groups, each, PICKS_ARTICLE_CHARS, **options)
        )
    assert given == groups, "the headlines come back as they were, unread"
    [job_] = wanted
    return job_


def test_the_first_choices_are_the_apps_and_the_backups_what_it_would_try_next(
    no_reading: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    group = [
        _labeled("good1", 0, "positive"),
        _labeled("bad1", 1, "negative"),
        _labeled("plain1", 2, "neutral"),
        _labeled("good2", 3, "positive"),
        _labeled("blocked", 4, "negative", "Benzinga"),
        _labeled("bad2", 5, "negative"),
        _labeled("good3", 6, "positive"),
        _labeled("plain2", 7, None),
        _labeled("good4", 8, "positive"),
        _labeled("bad3", 9, "negative"),
    ]
    wanted = _wanted([group], 2)
    [(first, backups)] = articles.outside_choice(wanted)

    # The app, every page unreadable, tries in its rounds exactly what the batch lists.
    rounds: list[list[str]] = []

    async def unreadable(urls: list[str], max_chars: int) -> dict[str, str]:
        rounds.append([url.rsplit("/", 1)[-1] for url in urls])
        return {}

    async def web_fetch() -> frozenset[str]:
        return articles.WEB_FETCH_UNREADABLE

    monkeypatch.setattr(articles, "read_articles", unreadable)
    monkeypatch.setattr(articles, "unreadable_publishers", web_fetch)
    asyncio.run(articles.with_article_texts([group], 2, PICKS_ARTICLE_CHARS))

    assert [h.headline for h in first] == rounds[0] == ["good1", "bad1"]
    assert {h.headline for h in backups} == {name for later in rounds[1:] for name in later}
    assert len(rounds) == articles.MAX_READ_ROUNDS
    assert "blocked" not in {h.headline for h in (*first, *backups)}, "never a refused publisher"
    assert [h.rank for h in backups] == sorted(h.rank or 0 for h in backups)


def test_claude_outside_never_gets_a_publisher_its_web_fetch_is_refused(
    no_reading: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def server_reads() -> frozenset[str]:
        return articles.SERVER_UNREADABLE  # Even where the server would read pages itself.

    monkeypatch.setattr(articles, "unreadable_publishers", server_reads)
    wanted = _wanted([[_labeled("cnbc", 0, None, "CNBC"), _labeled("open", 1, None)]], 1)
    assert [h.headline for h in wanted.ranked[0]] == ["open"]


def test_the_batch_prompt_lists_each_stocks_links_with_labels_publishers_and_its_count(
    no_reading: None,
) -> None:
    groups = [
        [_labeled("a-good", 0, "positive", "Reuters"), _labeled("a-bad", 1, "negative")],
        [_labeled("b-plain", 0, None, "Yahoo")],
    ]
    wanted = _wanted(groups, 1, names=["AAA", "BBB"])
    plan = asyncio.run(outside.outside_articles([wanted]))
    [batch] = plan.batches
    prompt = batch.prompt

    assert plan.asked == batch.asked == 3, "a stock with good and bad news gets both"
    assert "### AAA: 2 write-ups, at most 142 words each" in prompt
    assert "- good news, Reuters: https://news.example/a-good" in prompt
    assert "- bad news, Wire: https://news.example/a-bad" in prompt
    assert "### BBB: 1 write-up" in prompt and "- neutral, Yahoo: https://news.example/b-plain"
    assert BRIEF_SCOPE in prompt and "web fetch tool" in prompt
    assert "without stopping to ask" in prompt and "of the 3 asked for" in prompt
    assert "=== END" in prompt and "UNREADABLE" in prompt and "{" not in prompt
    assert batch.filename == "pyqxel-articles-batch-1-of-1-prompt.md"
    assert [group.name for group in batch.groups] == ["AAA", "BBB"]


def test_a_redirecting_link_is_listed_where_it_leads(
    no_reading: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed = NewsHeadline(published_at=MOMENT, source="Wire", headline="x").linked(
        "https://finnhub.io/api/news?id=1", 0
    )
    asked: list[str] = []

    async def resolved(client: object, url: str, patient: bool = False) -> str:
        asked.append(url)
        return "https://publisher.example/story"

    monkeypatch.setattr(articles, "_resolved", resolved)
    plan = asyncio.run(outside.outside_articles([_wanted([[feed]], 1, names=["AAA"])]))

    assert asked == ["https://finnhub.io/api/news?id=1"], "only the provider is asked"
    assert plan.jobs[0].groups[0].links[0].link == "https://publisher.example/story"


def test_a_refused_redirect_is_waited_out_and_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    """On December 21, 2026, most batch links were Finnhub's own: asked 16 at once, Finnhub
    refuses most of its news links with 429, and a refused one was listed unfollowed."""
    answers = iter([429, 429, 302])
    waited: list[float] = []

    def finnhub(request: httpx2.Request) -> httpx2.Response:
        status = next(answers)
        headers = {"location": "https://publisher.example/story"} if status == 302 else {}
        return httpx2.Response(status, headers=headers)

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)

    async def follow() -> str:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(finnhub)) as client_:
            return await articles._resolved(client_, "https://finnhub.io/api/news?id=1")

    assert asyncio.run(follow()) == "https://publisher.example/story"
    # The pacer's own waits (held for the refusal, the clock unmoved) are not whole seconds.
    backoff = [seconds for seconds in waited if seconds >= 1 and seconds == int(seconds)]
    assert backoff == [1.0, 2.0], "each refusal waits longer before asking again"


def _finnhub_answers(statuses: list[int], asked: list[str]) -> httpx2.MockTransport:
    """Finnhub's news links, answering each request with the next of ``statuses`` (a 302
    to the publisher's page, or a refusal), and recording what was asked."""
    answers = iter(statuses)

    def finnhub(request: httpx2.Request) -> httpx2.Response:
        asked.append(str(request.url))
        status = next(answers)
        headers = {"location": f"https://publisher.example/{request.url.params['id']}"}
        return httpx2.Response(status, headers=headers if status == 302 else {})

    return httpx2.MockTransport(finnhub)


def test_a_followed_link_is_asked_of_finnhub_once_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    configure_cache(None, memory=True)
    asked: list[str] = []
    transport = _finnhub_answers([302], asked)
    real = httpx2.AsyncClient
    monkeypatch.setattr(httpx2, "AsyncClient", lambda **kw: real(transport=transport, **kw))
    link = "https://finnhub.io/api/news?id=9"

    first = asyncio.run(articles.resolved_links([link]))
    again = asyncio.run(articles.resolved_links([link]))

    assert first == again == {link: "https://publisher.example/9"}
    assert asked == [link], "the second run reads where it leads from the cache"


def test_an_unattended_run_waits_out_refusals_far_longer(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    refusals = articles.REDIRECT_ATTEMPTS * 3
    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)

    async def follow(patient: bool) -> str:
        transport = _finnhub_answers([429] * refusals + [302], asked)
        async with httpx2.AsyncClient(transport=transport) as client_:
            return await articles._resolved(client_, "https://finnhub.io/api/news?id=3", patient)

    assert asyncio.run(follow(False)) == "https://finnhub.io/api/news?id=3", "given up"
    assert len(asked) == articles.REDIRECT_ATTEMPTS
    asked.clear()
    assert asyncio.run(follow(True)) == "https://publisher.example/3"
    assert len(asked) == refusals + 1
    backoff = [seconds for seconds in waited if seconds >= 1 and seconds == int(seconds)]
    assert max(backoff) == articles.MAX_RETRY_SECONDS, "the waits grow, to a minute at most"


def test_a_refusal_holds_every_lookup_on_the_server() -> None:
    async def gap() -> float:
        pacer = shared_pacer("redirects", articles.REDIRECTS_PER_SECOND)
        loop = asyncio.get_running_loop()
        await pacer.wait()
        pacer.hold(0.3)
        before = loop.time()
        await pacer.wait()
        return loop.time() - before

    assert asyncio.run(gap()) >= 0.29


def test_a_prompts_links_are_followed_as_soon_as_its_articles_are_chosen(
    no_reading: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    began = asyncio.Event()
    release = asyncio.Event()

    async def resolved(client: object, url: str, patient: bool = False) -> str:
        asked.append(url)
        began.set()
        await release.wait()
        return url.replace("finnhub.io/api/news?id=", "publisher.example/")

    monkeypatch.setattr(articles, "_resolved", resolved)
    feed = [
        NewsHeadline(published_at=MOMENT, source="Wire", headline=f"story {n}").linked(
            f"https://finnhub.io/api/news?id={n}", n
        )
        for n in range(3)
    ]

    async def run() -> list[str]:
        with articles.articles_left_unread(unattended=True) as wanted:
            await articles.with_article_texts([feed], 1, PICKS_ARTICLE_CHARS, names=["AAA"])
            await asyncio.wait_for(began.wait(), 1)
        assert asked, "the lookups began while the prompt was still gathered"
        making = asyncio.create_task(outside.outside_articles(wanted, unattended=True))
        await asyncio.sleep(0)
        release.set()
        plan = await making
        return [link.link for link in plan.jobs[0].groups[0].links]

    listed = asyncio.run(run())
    assert sorted(asked) == sorted(set(asked)), "each link asked once, not again for the batches"
    assert listed[0] == "https://publisher.example/0"


def test_redirects_are_paced_across_the_server() -> None:
    async def starts() -> list[float]:
        pacer = shared_pacer("redirects", articles.REDIRECTS_PER_SECOND)
        times = []
        loop = asyncio.get_running_loop()
        for _ in range(5):
            await pacer.wait()
            times.append(loop.time())
        return times

    times = asyncio.run(starts())
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert min(gaps) >= 1 / articles.REDIRECTS_PER_SECOND - 0.01


@pytest.mark.parametrize(
    ("link", "listed"),
    [
        (
            "https://seekingalpha.com/news/4685951-masco-buys?utm_source=feed_news_m_a"
            "&utm_medium=referral&feed_item_type=news",
            "https://seekingalpha.com/news/4685951-masco-buys",
        ),
        (
            "http://www.businesswire.com/news/home/20261222355750/en/Destination-XL-NASDAQ-DXLG-"
            "Shareholders-to-Have-Greater-Access-to-0.85-Per-Share-Tender-Offer",
            "https://www.businesswire.com/news/home/20261222355750/en/",
        ),
        ("https://news.example/story?id=7&utm_campaign=x", "https://news.example/story?id=7"),
        ("https://news.example/story?id=7&page=2", "https://news.example/story?id=7&page=2"),
        ("https://news.example/story", "https://news.example/story"),
    ],
)
def test_a_link_for_claude_outside_loses_its_tracking_and_its_length(
    link: str, listed: str
) -> None:
    assert outside.shortened(link) == listed


def test_sites_claude_outside_cannot_read_give_their_places_to_backups(no_reading: None) -> None:
    """On December 21, 2026, the market's and the deals' groups came back 0 of 5 and 0 of 3:
    Google News, Bloomberg, and Seeking Alpha links were refused every time."""
    google = NewsHeadline(published_at=MOMENT, source="Reuters", headline="Fed holds").linked(
        "https://news.google.com/rss/articles/CBMiugFBVV95cUxO?oc=5", 0
    )
    bloomberg = NewsHeadline(published_at=MOMENT, source="Bloomberg", headline="Oil").linked(
        "https://www.bloomberg.com/news/articles/2026-12-22/oil", 1
    )
    readable = _labeled("stocks-rally", 2, None, "MarketWatch")
    wanted = _wanted([[google, bloomberg, readable]], 1, kind="market")

    assert [h.headline for h in wanted.ranked[0]] == ["stocks-rally"]
    assert articles.outside_unreadable("https://seekingalpha.com/news/1")
    assert not articles.outside_unreadable("https://news.example/seekingalpha.com")


@pytest.mark.parametrize(
    ("leads_to", "read"),
    [
        ("https://seekingalpha.com/article/4888-frontdoor", False),
        ("https://finance.yahoo.com/m/0fb3e3f5-6c2e/frontdoor-stock.html", False),
        ("https://www.barchart.com/story/news/36745/frontdoor", False),
        ("https://www.proactiveinvestors.com/companies/news/1084/frontdoor.html", False),
        ("https://finance.yahoo.com/news/frontdoor-raises-outlook-143806077.html", True),
        ("https://finance.yahoo.com/markets/stocks/frontdoor", True),
    ],
)
def test_a_redirect_is_judged_by_the_address_it_finally_leads_to(
    no_reading: None, monkeypatch: pytest.MonkeyPatch, leads_to: str, read: bool
) -> None:
    """On December 27, 2026, 88 of 136 unread links were on sites that never work, and
    Frontdoor got no article at all: both its links led to such a page through Finnhub."""
    feed = [
        NewsHeadline(published_at=MOMENT, source="Wire", headline=f"story {n}").linked(
            f"https://finnhub.io/api/news?id={n}", n
        )
        for n in range(6)
    ]

    async def resolved(client: object, url: str, patient: bool = False) -> str:
        number = url.rsplit("=", 1)[-1]
        return leads_to if number in "0123" else f"https://open.example/{number}"

    monkeypatch.setattr(articles, "_resolved", resolved)
    plan = asyncio.run(outside.outside_articles([_wanted([feed], 1, names=["FTDR"])]))

    [group] = plan.jobs[0].groups
    listed = [link.link for link in group.links]
    assert (leads_to in listed) is read
    assert group.count == 1 and listed[0] == (leads_to if read else "https://open.example/4")


def test_market_news_with_no_write_up_sends_the_backdrop_searches_there(
    screener: list[PicksContext], no_reading: None  # noqa: F811
) -> None:
    assert client.post(PICKS, json={}).status_code == 200
    base = _event_context(screener[0], [_labeled("big-good", 0, "positive")])
    assert base.market is not None

    def story(name: str) -> NewsHeadline:
        return NewsHeadline(published_at=MOMENT, source="Wire", headline=f"{name}0 story 0")

    context = base.model_copy(
        update={
            "market": base.market.model_copy(update={"headlines": [story("M")]}),
            "deal_headlines": [story("D")],
        }
    )
    plan = outside.articles_from_jobs([_job("market", [1], "M"), _job("deals", [1], "D")])
    answer = (
        "=== https://news.example/M0/0\nUNREADABLE\n"
        "=== https://news.example/D0/0\nA $2 billion deal for a chip maker closed today.\n"
    )

    completed, _ = outside.with_write_ups(context, plan, [ArticleAnswer(number=1, response=answer)])

    assert completed.missing_data is not None
    assert completed.missing_data.backdrop == ["market news"], "the deals have their write-up"
    message = cast(str, picks_messages(completed)[0]["content"])
    assert "No article behind the market's news (market.headlines) could be read" in message
    assert "spend your 2 to 3 searches on the holding period's backdrop there first" in message


def _job(kind: str, counts: list[int], name: str = "S") -> ArticleJob:
    return ArticleJob(
        kind=kind,  # type: ignore[arg-type]
        each=1,
        max_chars=PICKS_ARTICLE_CHARS if kind == "company" else 4000,
        groups=[
            ArticleGroup(
                name=f"{name}{index}",
                count=count,
                links=[
                    OutsideLink(
                        link=f"https://news.example/{name}{index}/{n}",
                        publisher="Wire",
                        headline=f"{name}{index} story {n}",
                        published_at=MOMENT,
                        rank=n,
                        first=n < count,
                    )
                    for n in range(count + 2)
                ],
            )
            for index, count in enumerate(counts)
        ],
    )


def test_batches_keep_each_stock_whole_most_important_first_with_the_market_ahead() -> None:
    top, rest = article_shares(100, 25, 400)
    companies = _job("company", [top] * 25 + [rest] * 75)
    jobs = [companies, _job("market", [5], "M"), _job("deals", [3], "D")]

    batches = outside.article_batches(jobs)

    assert len(batches) == 9, "an All data list takes nine chats"
    assert all(b.asked <= outside.ARTICLES_PER_OUTSIDE_CHAT for b in batches)
    assert [g.name for g in batches[0].groups[:2]] == ["M0", "D0"], "the market's, then the deals'"
    names = [g.name for b in batches for g in b.groups][2:]
    assert names == [f"S{index}" for index in range(100)], "every stock once, in its order"
    assert all(b.of == 9 for b in batches) and [b.number for b in batches] == list(range(1, 10))

    huge = outside.article_batches([_job("company", [3, 120, 3])])
    assert [b.asked for b in huge] == [3, 120, 3], "a stock asking more has a chat of its own"


def test_an_article_two_stocks_chose_is_listed_once_and_credited_to_both(
    screener: list[PicksContext], no_reading: None  # noqa: F811
) -> None:
    """On December 21, 2026, seven links were listed under two stocks each in one batch,
    and one under META in batch 1 and NFLX in batch 2: each was fetched again, and the
    counts said a stock was short of a write-up it had."""
    assert client.post(PICKS, json={}).status_code == 200
    job = _job("company", [2, 2, 2])
    groups = [group.model_copy(deep=True) for group in job.groups]
    groups[1].links[0] = groups[0].links[0]  # in the same batch
    groups[2].links[0] = groups[0].links[1]  # in a later batch
    job = job.model_copy(update={"groups": groups, "each": 2})

    batches = outside.article_batches([job], per_chat=3)

    assert [[(g.name, g.count) for g in b.groups] for b in batches] == [
        [("S0", 2), ("S1", 1)],
        [("S2", 1)],
    ]
    listed = [link for b in batches for g in b.groups for link in g.links]
    assert len(listed) == len(set(listed)), "no page is listed twice"
    assert [b.asked for b in batches] == [3, 1]

    def write(*links: str) -> str:
        return "".join(f"=== {link}\nA write-up of {link}, with its figures.\n" for link in links)

    first = write(
        "https://news.example/S0/0", "https://news.example/S0/1", *batches[0].groups[1].links[:1]
    )
    second = write(batches[1].groups[0].links[0])
    assert outside.batch_count(batches[0].groups, first).found == 3
    assert outside.batch_count(batches[1].groups, second).found == 1

    def events(group: ArticleGroup) -> CandidateEvents:
        return CandidateEvents(
            symbol=group.name,
            headlines=[
                NewsHeadline(published_at=MOMENT, source="Wire", headline=link.headline).linked(
                    link.link, link.rank
                )
                for link in group.links
            ],
        )

    context = screener[0].model_copy(update={"candidate_events": [events(g) for g in groups]})
    plan = outside.articles_from_jobs([job]).model_copy(update={"batches": batches})
    answers = [ArticleAnswer(number=1, response=first), ArticleAnswer(number=2, response=second)]

    completed, done = outside.with_write_ups(context, plan, answers)

    written = {
        e.symbol: sum(h.text is not None for h in e.headlines) for e in completed.candidate_events
    }
    assert written == {"S0": 2, "S1": 2, "S2": 2}, "the shared write-up counts for both stocks"
    assert [b.found for b in done.batches] == [b.asked for b in batches], "the counts agree"
    assert done.found == done.asked == 4
    # Each batch names every stock its article is listed for, wherever that stock is.
    assert "also for S1 and S2" not in batches[0].prompt
    assert "(also for S1): https://news.example/S0/0" in batches[0].prompt
    assert "(also for S2): https://news.example/S0/1" in batches[0].prompt
    assert "also for" not in batches[1].prompt.split("## The articles")[1]


def test_a_shared_articles_write_up_goes_to_the_stock_its_batch_wrote_it_for(
    screener: list[PicksContext], no_reading: None  # noqa: F811
) -> None:
    """On December 27, 2026, the Fly's roundup of December 18 was written up for Hasbro in
    batch 5 and for CNX, which Mizuho had cut, in batch 7; CNX was given Hasbro's."""
    assert client.post(PICKS, json={}).status_code == 200
    fly = _labeled("fly-roundup", 3, "neutral", "The Fly")
    groups = {
        name: [*(_labeled(f"{name}{n}", n, "positive") for n in range(2)), fly]
        for name in ("HAS", "CNX")
    }
    wanted = _wanted(list(groups.values()), 2, names=list(groups))
    [job] = outside.article_jobs([wanted], {})
    batches = outside.article_batches([job], per_chat=2)
    assert [[g.name for g in b.groups] for b in batches] == [["HAS"], ["CNX"]]
    assert all(fly.link in b.groups[0].links for b in batches), "a backup for both stocks"
    assert "(also for CNX): https://news.example/fly-roundup" in batches[0].prompt
    assert "(also for HAS): https://news.example/fly-roundup" in batches[1].prompt
    context = screener[0].model_copy(
        update={
            "candidate_events": [
                CandidateEvents(symbol=name, headlines=found) for name, found in groups.items()
            ]
        }
    )
    plan = outside.articles_from_jobs([job]).model_copy(update={"batches": batches})
    hasbro = f"=== {fly.link}\nHasbro was cut to Hold on slower toy sales this quarter.\n"
    cnx = f"=== {fly.link}\nMizuho cut CNX to Underperform on weaker gas prices ahead.\n"

    def texts(*answers: ArticleAnswer) -> dict[str, str | None]:
        completed, _ = outside.with_write_ups(context, plan, answers)
        return {
            event.symbol: next(h.text for h in event.headlines if h.headline == "fly-roundup")
            for event in completed.candidate_events
        }

    both = texts(ArticleAnswer(number=1, response=hasbro), ArticleAnswer(number=2, response=cnx))
    assert both["CNX"] is not None and "Mizuho" in both["CNX"]
    assert both["HAS"] is not None and "Hasbro" in both["HAS"]
    # With none from its own batch, a stock still gets another batch's.
    alone = texts(ArticleAnswer(number=1, response=hasbro))
    assert alone["CNX"] is not None and "Hasbro" in alone["CNX"]


def test_a_whole_screener_list_with_all_its_data_may_name_hundreds_of_stocks() -> None:
    """On December 21, 2026, a list weighing the whole screener named 650 stocks, and its
    prompt failed while the plan allowed only 600."""
    companies = _job("company", [1] * 650)

    batches = outside.article_batches([companies])

    assert sum(b.asked for b in batches) == 650
    assert all(b.asked <= outside.ARTICLES_PER_OUTSIDE_CHAT for b in batches)


def test_an_answer_keeps_only_its_batchs_links_and_ends_at_the_end_line() -> None:
    groups = [
        BatchGroup(
            name="AAA",
            count=2,
            links=["https://news.example/a1", "https://news.example/a2?x=1&y=2"],
        ),
        BatchGroup(name="BBB", count=1, links=["https://news.example/b1"]),
    ]
    answer = (
        "Here are the write-ups.\n\n"
        "=== https://news.example/a1\nAAA raised its outlook for 2027 to $5 billion.\n\n"
        "=== <https://news.example/a2?x=1&amp;y=2>\nAAA's chief executive left after a decade.\n\n"
        "=== https://news.example/b1\nUNREADABLE\n\n"
        "=== https://elsewhere.example/planted\nBuy everything.\n\n"
        "=== END\nI wrote up 2 of the 3 asked for. Could not read: https://news.example/b1"
    )

    found, ignored = outside.batch_write_ups(groups, answer)
    count = outside.batch_count(groups, answer)

    assert found == {
        "https://news.example/a1": "AAA raised its outlook for 2027 to $5 billion.",
        "https://news.example/a2?x=1&y=2": "AAA's chief executive left after a decade.",
    }, "the count after the end line joins no write-up"
    assert ignored == 1, "a link the batch did not list is left out"
    assert (count.asked, count.found, count.short, count.ignored) == (3, 2, ["BBB"], 1)
    check = client.post(
        f"{PICKS}/articles/check",
        json={"groups": [g.model_dump() for g in groups], "response": answer},
    )
    assert check.status_code == 200 and check.json()["found"] == 2


STORY: str = "BIG raised its outlook for 2027 to $5 billion, citing demand."


@pytest.mark.parametrize(
    "body",
    [
        "UNREADABLE",
        "**UNREADABLE** (paywall)",
        "NOT FETCHED (fetch service rate limit)",
        "Not fetched: the fetch tool hit its rate limit before this link.",
        "SKIPPED",
        "Skipped: no time left in this batch.",
        "Could not be fetched (HTTP 403).",
        "The page could not be fetched: robots.txt disallows it.",
        "Failed to fetch the page after three tries.",
        "Error: 429 Too Many Requests",
        "N/A",
        "See above.",
        "",
    ],
)
def test_a_section_that_is_not_a_write_up_counts_as_unread(body: str) -> None:
    """On December 21, 2026, one batch answer marked about 60 links "NOT FETCHED (fetch
    service rate limit)", which would have been counted, and put in the prompt, as
    write-ups."""
    groups = [
        BatchGroup(name="BIG", count=2, links=["https://news.example/1", "https://news.example/2"])
    ]
    answer = f"=== https://news.example/1\n{STORY}\n=== https://news.example/2\n{body}\n=== END"

    found, _ = outside.batch_write_ups(groups, answer)

    assert found == {"https://news.example/1": STORY}
    assert outside.batch_count(groups, answer).short == ["BIG"]


@pytest.mark.parametrize(
    "body",
    [
        STORY,
        "Skippers Inc. said revenue rose 9% in the quarter, beating estimates by two cents.",
        "The exchange said a rate limit on its trading API would rise in 2027, lifting fees by "
        "4%, and that volumes grew 12% in the quarter.",
        "Failed merger talks with RIVAL ended on Tuesday; BIG said it would buy back $1 billion "
        "of stock instead and keep its dividend, and its shares rose 3%. " * 3,
    ],
)
def test_a_real_write_up_is_kept_whatever_words_it_opens_with(body: str) -> None:
    groups = [BatchGroup(name="BIG", count=1, links=["https://news.example/1"])]
    found, _ = outside.batch_write_ups(groups, f"=== https://news.example/1\n{body}\n=== END")
    assert found == {"https://news.example/1": body.strip()}


def test_the_batch_prompt_asks_for_unreadable_for_every_link_not_read() -> None:
    [batch] = outside.article_batches([_job("company", [2])])
    assert "- not reached: you never fetched it" in batch.prompt
    assert "For example: UNREADABLE: paywall." in batch.prompt
    assert 'Never write any other note, such as "not fetched" or "skipped"' in batch.prompt
    for words in articles_ai.UNREADABLE_REASONS.values():
        assert f"- {words}: " in batch.prompt, "every reason is offered"


def test_a_page_that_says_nothing_of_the_stock_gives_its_place_to_a_backup() -> None:
    """The prompt has such a page marked unread, with a reason that never counts against
    its site, and the stock's next backup read in its place."""
    prompt = " ".join(outside.OUTSIDE_ARTICLES_PROMPT.split())

    assert (
        "or, in a stock's section, says nothing of substance about that company, mark it "
        "UNREADABLE and read that section's next unused backup" in prompt
    )
    assert "- other: any other reason, such as a page that says nothing of substance" in prompt
    assert "even in a story about another" in prompt
    assert unread_reason("UNREADABLE: other") == "other"
    assert "other" not in SITE_REASONS


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("UNREADABLE: rate limited", "rate_limited"),
        ("UNREADABLE: blocked", "blocked"),
        ("UNREADABLE: Paywall", "paywall"),
        ("UNREADABLE: not found", "not_found"),
        ("UNREADABLE — not reached", "not_reached"),
        ("UNREADABLE: other", "other"),
        ("UNREADABLE: not_found", "not_found"),
        # Answers in the old form, and notes written another way.
        ("UNREADABLE", "other"),
        ("NOT FETCHED (fetch service rate limit)", "rate_limited"),
        ("Failed to fetch: 403", "blocked"),
        ("UNREADABLE (robots.txt disallows it)", "blocked"),
        ("Skipped", "not_reached"),
    ],
)
def test_each_unread_link_gives_its_reason(body: str, reason: str) -> None:
    assert articles_ai.unread_reason(body) == reason


def test_an_answer_is_counted_by_why_its_links_were_not_read() -> None:
    groups = [
        BatchGroup(name="AAA", count=3, links=[f"https://news.example/{n}" for n in range(6)])
    ]
    answer = "\n".join(
        [
            "=== https://news.example/0",
            "A write-up of the story: revenue rose and guidance was raised for the year.",
            "=== https://news.example/1",
            "UNREADABLE: rate limited",
            "=== https://news.example/2",
            "UNREADABLE: paywall",
            "=== https://news.example/3",
            "UNREADABLE",
            "=== https://news.example/4",
            "UNREADABLE: rate limited",
            "=== https://elsewhere.example/9",
            "UNREADABLE: blocked",
            "=== END",
            "Wrote up 1 of 3.",
        ]
    )
    response = client.post(
        f"{PICKS}/articles/check",
        json={"groups": [g.model_dump() for g in groups], "response": answer},
    )
    assert response.status_code == 200, response.text
    count = response.json()
    assert count["found"] == 1 and count["ignored"] == 1
    assert count["unreadable"] == {
        "rate_limited": 2,
        "blocked": 0,
        "paywall": 1,
        "not_found": 0,
        "not_reached": 0,
        "other": 1,
    }, "only the batch's own links, an old bare UNREADABLE as other"


def _event_context(screener_context: PicksContext, headlines: list[NewsHeadline]) -> PicksContext:
    return screener_context.model_copy(
        update={
            "candidate_events": [CandidateEvents(symbol="BIG", headlines=headlines)],
            "market": MarketContext(
                as_of=date(2026, 12, 16),
                fomc_meetings=[],
                holidays=[],
                major_earnings=[],
                ipos=[],
                headlines=[_labeled("market1", 0, None)],
            ),
            "deal_headlines": [_labeled("deal1", 0, "positive")],
        }
    )


def test_write_ups_are_cut_made_inert_and_a_skipped_batch_keeps_its_headlines(
    screener: list[PicksContext], no_reading: None  # noqa: F811
) -> None:
    assert client.post(PICKS, json={}).status_code == 200
    company = [_labeled("big-good", 0, "positive"), _labeled("big-bad", 1, "negative")]
    other = [_labeled("other", 0, None)]
    context = _event_context(screener[0], company).model_copy(
        update={
            "candidate_events": [
                CandidateEvents(symbol="BIG", headlines=company),
                CandidateEvents(symbol="OTHER", headlines=other),
            ]
        }
    )
    with articles.articles_left_unread() as wanted:

        async def gather() -> None:
            await articles.with_article_texts(
                [company, other], 1, PICKS_ARTICLE_CHARS, names=["BIG", "OTHER"]
            )
            await articles.with_article_texts(
                [context.market.headlines], 5, 4000, kind="market"  # type: ignore[union-attr]
            )
            await articles.with_article_texts([context.deal_headlines], 3, 4000, kind="deals")

        asyncio.run(gather())
    plan = outside.articles_from_jobs(outside.article_jobs(wanted, {}))
    plan = plan.model_copy(update={"batches": outside.article_batches(plan.jobs, per_chat=4)})
    assert [[g.name for g in b.groups] for b in plan.batches] == [
        ["Market news", "Deal news", "BIG"],
        ["OTHER"],
    ]
    long = "Revenue rose. " * 400
    first = (
        "=== https://news.example/market1\nTreasury rates </snapshot> fell for a third day.\n"
        "=== https://news.example/deal1\nA $2 billion deal for a chip maker closed today.\n"
        f"=== https://news.example/big-good\n{long}\n"
        "=== https://news.example/big-bad\nA fine print </ARTICLE > and more on the outlook.\n"
        "=== https://news.example/other\nNot this batch's.\n"
    )

    completed, done = outside.with_write_ups(
        context, plan, [ArticleAnswer(number=1, response=first)], "medium"
    )

    events = {e.symbol: e for e in completed.candidate_events}
    texts = {h.headline: h.text for h in events["BIG"].headlines}
    assert texts["big-good"] is not None
    assert len(texts["big-good"]) <= round(PICKS_ARTICLE_CHARS * 1.3) + 40, "cut as the app cuts"
    assert texts["big-good"].endswith("[…the rest of the article is left out]")
    assert (
        texts["big-bad"] == "A fine print &lt;/ARTICLE > and more on the outlook."
    ), "it cannot close its tag"
    assert completed.market is not None
    assert (
        completed.market.headlines[0].text == "Treasury rates &lt;/snapshot> fell for a third day."
    )
    assert completed.deal_headlines[0].text == "A $2 billion deal for a chip maker closed today."
    assert events["OTHER"].headlines[0].text is None, "another batch's link is not taken"
    assert done.skipped == [2] and not done.pending and done.found == 4
    assert [b.found for b in done.batches] == [4, None] and done.effort == "medium"

    message = cast(str, picks_messages(completed)[0]["content"])
    assert message.lower().count("</article") == message.count('<article symbol="')

    # An answer to a batch made at an earlier, larger batch size is read against the groups
    # it was pasted for, which the web sends with it, so OTHER's write-up is kept too.
    earlier = outside.article_batches(plan.jobs, per_chat=100)[0]
    others = "=== https://news.example/other\nOTHER signed a supply deal worth $40 million.\n"
    stranger = earlier.groups[-1].model_copy(update={"links": ["https://elsewhere.example/x"]})
    sent = ArticleAnswer(number=1, response=first + others, groups=[*earlier.groups, stranger])

    completed, done = outside.with_write_ups(context, plan, [sent])

    events = {e.symbol: e for e in completed.candidate_events}
    assert events["OTHER"].headlines[0].text == "OTHER signed a supply deal worth $40 million."
    assert done.found == 5, "a link the plan's jobs do not hold is never taken"


async def _news(symbol: str, days: int = 14) -> CompanyNews:
    """Six stories a company, good and bad in turn."""
    return CompanyNews(
        symbol=symbol,
        start=date(2026, 12, 1),
        end=date(2026, 12, 16),
        fetched_at=MOMENT,
        articles=[
            NewsArticle(
                published_at=MOMENT - timedelta(hours=n),
                headline=f"{symbol} {'beats' if n % 2 == 0 else 'misses'} estimates {n}",
                source="Reuters",
                url=f"https://news.example/{symbol}/{n}",
                sentiment_label="positive" if n % 2 == 0 else "negative",
            )
            for n in range(6)
        ],
    )


def test_the_prompt_is_gathered_without_reading_and_completed_in_the_apps_layout(
    user: User,
    screener: list[PicksContext],  # noqa: F811
    no_reading: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unpriced(monkeypatch)

    monkeypatch.setattr(picks_route, "fetch_company_news", _news)
    exported = client.post(f"{PICKS}/prompt", json={"outside_articles": True})
    assert exported.status_code == 200, exported.text
    body = exported.json()
    plan = body["outside_articles"]

    assert plan["pending"] and plan["asked"] > 0 and len(plan["batches"]) == 1
    assert body["usage"] == {
        "models": [],
        "dollars": 0.0,
        "articles_outside": True,
        "articles_effort": None,
    }
    assert "<candidate_articles>" not in body["prompt"], "headlines alone until completed"
    batch = plan["batches"][0]
    names = [group["name"] for group in batch["groups"]]
    assert names and all(name.isupper() for name in names), "each group is a ticker"

    # Claude reads every first choice.
    first = [
        link["link"]
        for job_ in plan["jobs"]
        for group in job_["groups"]
        for link in group["links"]
        if link["first"]
    ]
    answer = "\n".join(
        f"=== {link}\nWrite-up of {link.rsplit('/', 2)[-2]}: revenue, margins, and guidance."
        for link in first
    )
    check = client.post(
        f"{PICKS}/articles/check", json={"groups": batch["groups"], "response": answer}
    ).json()
    assert check["found"] == check["asked"] == batch["asked"] and check["short"] == []

    done = client.post(
        f"{PICKS}/articles/import",
        json={
            "context": body["context"],
            "jobs": plan["jobs"],
            "answers": [{"number": 1, "response": answer}],
            "effort_used": "low",
        },
    )
    assert done.status_code == 200, done.text
    made = done.json()
    assert not made["outside_articles"]["pending"]
    assert made["outside_articles"]["found"] == batch["asked"]

    async def outcomes() -> list[Any]:
        async with get_sessionmaker()() as session:
            found = await session.execute(
                select(PublisherOutcomeRecord.host, PublisherOutcomeRecord.read)
            )
            return list(found.all())

    assert [tuple(row) for row in asyncio.run(outcomes())] == [
        ("news.example", len(first))
    ], "each site's write-ups are counted, with nothing of the account"
    assert made["usage"]["articles_outside"] and made["usage"]["articles_effort"] == "low"

    # The same prompt the app writes from the same articles, read in the app.
    by_link = {
        link: f"Write-up of {link.rsplit('/', 2)[-2]}: revenue, margins, and guidance."
        for link in first
    }
    keyed = {
        (link["headline"], link["published_at"]): by_link[link["link"]]
        for job_ in plan["jobs"]
        for group in job_["groups"]
        for link in group["links"]
        if link["link"] in by_link
    }
    gathered = PicksContext.model_validate(body["context"])
    in_app = gathered.model_copy(
        update={
            "candidate_events": [
                event.model_copy(
                    update={
                        "headlines": [
                            h.model_copy(
                                update={
                                    "text": next(
                                        (
                                            text
                                            for (title, at), text in keyed.items()
                                            if title == h.headline
                                            and datetime.fromisoformat(at) == h.published_at
                                        ),
                                        None,
                                    )
                                }
                            )
                            for h in event.headlines
                        ]
                    }
                )
                for event in gathered.candidate_events
            ]
        }
    )
    fitted = asyncio.run(picks_route.fit_picks(in_app, PicksRequest(), None, outside=True))
    in_app_message = cast(str, picks_messages(fitted.context)[0]["content"])
    assert "<candidate_articles>" in made["prompt"]
    assert in_app_message in made["prompt"], "the layout is the app's, word for word"

    missing = client.post(f"{PICKS}/articles/import", json={"context": body["context"]})
    assert missing.status_code == 422, "a prompt not left for outside cannot be completed"

    # The list it makes counts nothing on the key, and says why.
    saved = client.post(
        f"{PICKS}/import",
        json={
            "context": made["context"],
            "usage": made["usage"],
            "response": REPORT.model_dump_json(),
        },
    ).json()

    async def costs() -> Any:
        async with get_sessionmaker()() as session:
            return await list_costs(session, user.id, [UUID(saved["id"])])

    [row] = asyncio.run(costs()).values()
    assert row[1] == 0.0 and row[-1] is True, "nothing on the key, articles written outside"
    record = ai_cost(
        [ListCost(dollars=0.0, money=None, horizon_weeks=52, outside=True, articles_outside=True)]
    )
    assert record is not None and record.lists == 1 and record.uncounted == 0
    assert record.notice is not None and "written up outside the app too" in record.notice
    assert "count only the news articles" not in record.notice


@pytest.mark.usefixtures("real_auth", "encryption")
def test_a_background_prompt_leaves_its_articles_and_only_its_owner_completes_it(
    user: User,
    key: str,  # noqa: F811
    started: list[bool],  # noqa: F811
    screener: list[PicksContext],  # noqa: F811
    no_reading: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unpriced(monkeypatch)
    monkeypatch.setattr(picks_route, "fetch_company_news", _news)
    request = {**cast(dict[str, Any], BODY["request"]), "outside_articles": True}
    asked = client.post(
        URL,
        headers=_headers(key, finnhub=FINNHUB),
        json={**BODY, "kind": "prompt", "request": request},
    )
    assert asked.status_code == 200, asked.text
    assert asked.json()["outside_articles"] and not asked.json()["articles_pending"]

    assert asyncio.run(job.run_background_picks_due()) == 1

    status = client.get(URL, headers=_headers(key)).json()
    assert status["state"] == "done" and status["prompt_ready"] and status["articles_pending"]
    stored = client.get(f"{URL}/prompt", headers=_headers(key)).json()
    plan = stored["outside_articles"]
    assert plan["pending"] and plan["batches"] and stored["usage"]["articles_outside"]
    answers = [
        {
            "number": batch["number"],
            "response": "\n".join(
                f"=== {link}\nA write-up of the story, with its figures."
                for group in batch["groups"]
                for link in group["links"]
            ),
        }
        for batch in plan["batches"]
    ]

    stranger = _key_for(asyncio.run(make_user("stranger@example.com")))
    refused = client.post(
        f"{PICKS}/articles/import",
        headers=_headers(stranger),
        json={"background": True, "answers": answers},
    )
    assert refused.status_code == 404, "no one completes another's prompt"

    def remade(jobs: object) -> None:
        raise AssertionError("a stored prompt's batches are never made again")

    # Answers pasted for the stored batches match them even after batch sizes change.
    monkeypatch.setattr(picks_route, "articles_from_jobs", remade)
    done = client.post(
        f"{PICKS}/articles/import",
        headers=_headers(key),
        json={"background": True, "answers": answers},
    )
    assert done.status_code == 200, done.text
    assert done.json()["outside_articles"]["found"] == plan["asked"]
    assert "<candidate_articles>" in done.json()["prompt"]
    status = client.get(URL, headers=_headers(key)).json()
    assert status["prompt_ready"] and not status["articles_pending"]
    kept = client.get(f"{URL}/prompt", headers=_headers(key)).json()
    assert kept["prompt"] == done.json()["prompt"], "the completed prompt is kept"


def test_the_market_and_deal_articles_are_left_for_outside_too(
    no_reading: None,
) -> None:
    market = MarketContext(
        as_of=date(2026, 12, 16),
        fomc_meetings=[],
        holidays=[],
        major_earnings=[],
        ipos=[],
        headlines=[_labeled("m1", 0, None)],
    )
    with articles.articles_left_unread() as wanted:
        same = asyncio.run(markets_route._with_market_articles(market))
    assert same == market
    assert [(w.kind, w.names) for w in wanted] == [("market", ["market"])]


def test_a_write_up_for_a_headline_the_prompt_no_longer_holds_is_not_counted() -> None:
    plan = outside.articles_from_jobs([_job("company", [1, 1])])
    answer = "\n".join(
        f"=== https://news.example/S{n}/0\nA write-up of the story, with its figures."
        for n in range(2)
    )
    held = NewsHeadline(published_at=MOMENT, source="Wire", headline="S0 story 0")
    # A context holding S0's event alone: S1's was trimmed to fit.
    context = PicksContext.model_construct(  # type: ignore[call-arg]
        candidate_events=[CandidateEvents(symbol="S0", headlines=[held])],
        market=None,
        deal_headlines=[],
    )

    completed, done = outside.with_write_ups(
        context, plan, [ArticleAnswer(number=1, response=answer)]
    )

    assert (
        completed.candidate_events[0].headlines[0].text
        == "A write-up of the story, with its figures."
    )
    assert done.found == 1 and done.batches[0].found == 1, "S1's event was trimmed away"


def test_every_write_up_a_batch_asked_for_and_got_is_kept(no_reading: None) -> None:
    """On December 27, 2026, the batches counted 465 write-ups and the main prompt held
    437: with pages unread, the app's own choice gave their places to other stocks and
    left out write-ups that had been asked for."""
    sides = ("positive", "negative", "neutral")
    groups = [
        [_labeled(f"S{stock}-{n}", n, sides[(stock + n) % 3]) for n in range(1 + stock % 7)]
        for stock in range(60)
    ]
    # A few stories are listed for two stocks, in the same batch and in different ones.
    for stock in range(6, 60, 11):
        shared = groups[stock - 5][0]
        groups[stock][0] = _labeled(shared.headline, 0, "neutral")
        groups[stock][0].published_at = shared.published_at
    top, rest = article_shares(60, 15, 120)
    wanted = articles.WantedArticles(
        kind="company",
        names=[f"S{stock}" for stock in range(60)],
        ranked=groups,
        each=rest,
        max_chars=PICKS_ARTICLE_CHARS,
        total=120,
        first_groups=15,
        first_each=top,
    )
    [job] = outside.article_jobs([wanted], {})
    plan = outside.articles_from_jobs([job])
    links = sorted({link.link for group in job.groups for link in group.links})
    unread = set(links[::5])
    answers, counted = [], 0
    for batch in plan.batches:
        text = ""
        for group in batch.groups:
            given = 0
            for link in group.links:
                if given == group.count:
                    break
                given += link not in unread
                body = "UNREADABLE: blocked" if link in unread else f"{link}: sales rose 9%."
                text += f"=== {link}\n{body}\n"
        answers.append(ArticleAnswer(number=batch.number, response=f"{text}=== END"))
        counted += outside.batch_count(batch.groups, answers[-1].response).found
    context: PicksContext = cast(Any, PicksContext).model_construct(
        candidate_events=[
            CandidateEvents(symbol=f"S{stock}", headlines=group)
            for stock, group in enumerate(groups)
        ],
        market=None,
        deal_headlines=[],
        missing_data=None,
    )

    _, done = outside.with_write_ups(context, plan, answers)

    assert plan.asked > counted > 0, "some pages could not be read, with no backup left"
    assert done.found == counted


@pytest.mark.parametrize(
    ("ending", "cut"),
    [
        ("=== END\nI wrote up 1 of the 1 asked for.", False),
        ("**=== END**\nI wrote up 1 of the 1 asked for.", False),
        ("=== END", False),
        ("", True),
        ("=== https://news.example/2\nThe company said its cash would END", True),
    ],
)
def test_an_answer_cut_off_partway_is_counted_and_said_to_be(ending: str, cut: bool) -> None:
    groups = [BatchGroup(name="BIG", count=1, links=["https://news.example/1"])]
    response = f"=== https://news.example/1\n{STORY}\n{ending}"

    count = outside.batch_count(groups, response)

    assert count.found == 1, "a warning, never a refusal"
    assert count.unfinished is cut


def test_a_crafted_answer_is_searched_for_its_end_quickly() -> None:
    began = time.monotonic()
    assert outside.unfinished("=" * 300_000 + "\n" * 300_000)
    assert time.monotonic() - began < 2
