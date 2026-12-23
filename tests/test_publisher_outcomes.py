"""Publishers' sites Claude outside the app nearly always fails to read are learned from
the answers pasted back, across accounts, with host names and counts only, and left out of
new batches so their stocks' backups are used."""

import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.ai import outside_articles as outside
from app.core.cache import configure_cache
from app.data import articles
from app.db import publisher_outcomes as outcomes
from app.db.session import get_sessionmaker
from app.db.tables import PublisherOutcomeRecord
from app.main import app
from app.models.news import NewsHeadline
from app.models.outside_articles import ArticleAnswer, ArticleBatch, BatchGroup, OutsideArticles
from app.stats.evidence import PICKS_ARTICLE_CHARS
from sqlalchemy import select

client = TestClient(app)
MOMENT = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
TODAY = date(2026, 12, 23)


def _plan(links: list[str]) -> OutsideArticles:
    groups = [BatchGroup(name="ACME", count=len(links), links=links)]
    batch = ArticleBatch(
        number=1, of=1, asked=len(links), groups=groups, prompt="#", filename="b.md"
    )
    return OutsideArticles(jobs=[], batches=[batch], asked=len(links))


WRITE_UP = "A write-up of the story: revenue rose 12% and the outlook for the year was raised."


def test_an_answer_counts_each_sites_write_ups_and_failures_of_its_own_doing() -> None:
    links = [
        "https://www.good.example/1",
        "https://good.example/2",
        "https://walled.example/1",
        "https://walled.example/2",
        "https://busy.example/1",
        "https://gone.example/1",
        "https://old.example/1",
    ]
    answer = "\n".join(
        [
            f"=== {links[0]}\n{WRITE_UP}",
            f"=== {links[1]}\n{WRITE_UP}",
            f"=== {links[2]}\nUNREADABLE: paywall",
            f"=== {links[3]}\nUNREADABLE: blocked",
            f"=== {links[4]}\nUNREADABLE: rate limited",
            f"=== {links[5]}\nUNREADABLE: not found",
            f"=== {links[6]}\nUNREADABLE",
            "=== https://unlisted.example/1\nUNREADABLE: blocked",
        ]
    )
    [(_, counts)] = outside.answer_outcomes(
        _plan(links), [ArticleAnswer(number=1, response=answer)]
    )
    assert counts == {
        "good.example": (2, 0),
        "walled.example": (0, 2),
        "gone.example": (0, 1),
    }, "a refusal for too many requests, no reason, or a link not listed counts for nothing"


def test_a_site_that_nearly_always_fails_is_left_out_once_tried_enough() -> None:
    async def run() -> tuple[frozenset[str], frozenset[str]]:
        await outcomes.record_outcomes({"walled.example": (1, 15), "fine.example": (5, 20)}, TODAY)
        early = await outcomes.failing_hosts(TODAY)
        configure_cache(None)
        await outcomes.record_outcomes({"walled.example": (0, 10)}, TODAY)
        # An old month's failures age out of the window.
        await outcomes.record_outcomes({"aged.example": (0, 40)}, date(2026, 6, 1))
        return early, await outcomes.failing_hosts(TODAY)

    early, later = asyncio.run(run())
    assert early == frozenset(), "16 tries is too few to judge"
    assert later == {"walled.example"}, "26 tries, 25 failed; 80% failing is not enough"


def test_a_failing_sites_links_give_their_places_to_backups() -> None:
    async def run() -> list[str]:
        await outcomes.record_outcomes({"walled.example": (0, 30)}, None)
        group = [
            NewsHeadline(
                published_at=MOMENT - timedelta(hours=n), source="Wire", headline=f"s{n}"
            ).linked(f"https://{'www.walled' if n == 0 else 'open'}.example/{n}", n)
            for n in range(4)
        ]
        with articles.articles_left_unread() as wanted:
            await articles.with_article_texts([group], 1, PICKS_ARTICLE_CHARS, names=["ACME"])
        plan = await outside.outside_articles(wanted)
        return [link.link for link in plan.jobs[0].groups[0].links]

    listed = asyncio.run(run())
    assert listed[0] == "https://open.example/1"
    assert not any("walled" in link for link in listed)


def test_completing_a_prompt_records_each_answer_once(monkeypatch: pytest.MonkeyPatch) -> None:
    configure_cache(None, memory=True)
    links = ["https://walled.example/1", "https://good.example/1"]
    plan = _plan(links)
    answer = f"=== {links[0]}\nUNREADABLE: paywall\n=== {links[1]}\n{WRITE_UP}"

    async def twice() -> list[tuple[str, int, int]]:
        for _ in range(2):
            found = await outside.new_outcomes(plan, [ArticleAnswer(number=1, response=answer)])
            await outcomes.record_outcomes(found)
        async with get_sessionmaker()() as session:
            rows = await session.execute(
                select(
                    PublisherOutcomeRecord.host,
                    PublisherOutcomeRecord.read,
                    PublisherOutcomeRecord.failed,
                ).order_by(PublisherOutcomeRecord.host)
            )
            return [tuple(row) for row in rows.all()]  # type: ignore[misc]

    assert asyncio.run(twice()) == [("good.example", 1, 0), ("walled.example", 0, 1)]
