"""Tests for reading an article's sentiment and reading both sides of a company's news
(``app.stats.sentiment``)."""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app.data import articles as article_reader
from app.models.news import NewsArticle, NewsHeadline, Sentiment
from app.stats.picks import candidate_events
from app.stats.sentiment import (
    article_sentiment,
    balance_sentiment,
    headline_sentiment,
    sentiment_label,
)

NOW = datetime(2026, 12, 3, 15, tzinfo=timezone.utc)
LABELS: list[Sentiment] = ["positive", "positive", "neutral", "negative"]


def _article(headline: str, hours_ago: float, sentiment: float | None = None) -> NewsArticle:
    return NewsArticle(
        published_at=NOW - timedelta(hours=hours_ago),
        source="Reuters",
        headline=headline,
        url="https://example.com/" + headline.replace(" ", "-"),
        sentiment=sentiment,
    )


def test_headlines_read_as_good_or_bad_news() -> None:
    assert sentiment_label(headline_sentiment("Acme beats estimates and raises guidance")) == (
        "positive"
    )
    assert sentiment_label(headline_sentiment("Acme misses estimates, cuts outlook")) == (
        "negative"
    )
    assert sentiment_label(headline_sentiment("Acme to present at a conference")) == "neutral"
    # A negation turns the word around.
    assert headline_sentiment("Acme fails to beat estimates") < 0
    # The provider's own score comes first.
    assert article_sentiment(_article("Acme beats estimates", 1, sentiment=-0.4)) == -0.4
    assert sentiment_label(None) is None


def test_the_most_important_article_of_the_missing_side_is_swapped_in() -> None:
    labels: list[Any] = ["positive", "positive", "neutral", "positive", "negative", "negative"]
    # The least important of the three read makes way for the first bad story.
    assert balance_sentiment(labels, 3) == [0, 1, 4]
    # One to read, with both sides found: two are read.
    assert balance_sentiment(labels, 1) == [0, 4]
    # Already balanced, or one side only: unchanged.
    assert balance_sentiment(["negative", "positive", "neutral"], 2) == [0, 1]
    assert balance_sentiment(["positive", "neutral", "positive"], 2) == [0, 1]
    # The only good story read is not the one that makes way.
    assert balance_sentiment(["positive", "neutral", "negative"], 2) == [0, 2]
    assert balance_sentiment(["negative", "negative", "positive"], 2) == [0, 2]
    assert balance_sentiment([], 3) == []


def test_picks_keep_the_most_important_bad_story() -> None:
    good = [_article(f"Acme beats estimates as sales jump {n}", n) for n in range(1, 6)]
    bad = _article("Acme faces lawsuit over recall", 100)
    events = candidate_events("ACME", [*good, bad], [], NOW, 3, "Acme Corp")
    assert [h.sentiment for h in events.headlines].count("negative") == 1
    assert len(events.headlines) == 3


def test_reading_takes_both_sides(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []

    async def fake_read(urls: list[str], max_chars: int) -> dict[str, str]:
        asked.append(urls)
        return {url: "text" for url in urls}

    monkeypatch.setattr(article_reader, "read_articles", fake_read)
    group = [
        NewsHeadline(published_at=NOW, source="Reuters", headline=f"h{n}", sentiment=label).linked(
            f"https://example.com/{n}", n
        )
        for n, label in enumerate(LABELS)
    ]
    other = [
        NewsHeadline(published_at=NOW, source="Reuters", headline="m").linked(
            "https://example.com/m", 0
        )
    ]
    read = asyncio.run(article_reader.with_article_texts([group, other], 1, 4000, 2))
    # Each company's good and bad news is read even past the total.
    assert asked == [["https://example.com/0", "https://example.com/m", "https://example.com/3"]]
    assert read[0][3].text == "text" and read[0][1].text is None


def test_regret_and_mixed_cues_are_not_read_as_bad_news() -> None:
    """ "Missed out on" is not a missed estimate, and cues that pull about as hard both ways
    leave an article unread rather than tagged."""
    assert (
        sentiment_label(
            headline_sentiment("Warren Buffett Admitted He Missed Out on Investing in Google Early")
        )
        == "neutral"
    )
    assert headline_sentiment("Shares fell after it beat estimates") == 0.0
    assert sentiment_label(headline_sentiment("Apple misses estimates")) == "negative"
