"""Tests for choosing what Claude reads by holding period (``app.stats.evidence``)."""

from datetime import datetime, timedelta, timezone

from app.models.news import NewsArticle
from app.stats.evidence import (
    LONG_FOCUS,
    MEDIUM_FOCUS,
    MOST_ARTICLES_EACH,
    SHORT_FOCUS,
    PRIORITY_ARTICLES_EACH,
    article_budget,
    article_opening,
    article_shares,
    clipped,
    articles_each,
    articles_read,
    focus_note,
    news_focus,
    reading_seconds,
    report_articles,
    short_summary,
)
from app.stats.news import company_headline_importance, company_names

NOW = datetime(2026, 12, 3, 15, tzinfo=timezone.utc)


def _article(headline: str, days_ago: float) -> NewsArticle:
    return NewsArticle(
        published_at=NOW - timedelta(days=days_ago),
        source="Reuters",
        headline=headline,
        summary=None,
        url="https://example.com/" + headline.replace(" ", "-"),
    )


def test_news_focus_by_holding_period() -> None:
    assert news_focus(7) is SHORT_FOCUS
    assert news_focus(31) is SHORT_FOCUS
    assert news_focus(90) is MEDIUM_FOCUS
    assert news_focus(365) is LONG_FOCUS
    assert news_focus(10 * 365) is LONG_FOCUS
    # A stock report has no holding period; its thesis looks about a year ahead.
    assert news_focus(None) is LONG_FOCUS
    assert SHORT_FOCUS.news_days < MEDIUM_FOCUS.news_days < LONG_FOCUS.news_days
    assert SHORT_FOCUS.filing_days < LONG_FOCUS.filing_days


def test_short_hold_favors_recent_and_coming_events() -> None:
    company = company_names("NVDA", "NVIDIA Corporation")
    catalyst = _article("NVIDIA earnings preview ahead of report next week", 1)
    strategy = _article("NVIDIA strategy: competition and market share over the long term", 1)
    old = _article("NVIDIA earnings preview ahead of report next week", 20)
    short = [
        company_headline_importance(a, company, NOW, SHORT_FOCUS) for a in (catalyst, strategy)
    ]
    assert short[0] > short[1]
    # A three-week-old story fades fast for a short hold, slowly for a long one.
    fade_short = company_headline_importance(old, company, NOW, SHORT_FOCUS) / short[0]
    fade_long = company_headline_importance(
        old, company, NOW, LONG_FOCUS
    ) / company_headline_importance(catalyst, company, NOW, LONG_FOCUS)
    assert fade_short < fade_long


def test_long_hold_favors_strategy_and_competition() -> None:
    company = company_names("NVDA", "NVIDIA Corporation")
    catalyst = _article("NVIDIA earnings preview ahead of report next week", 1)
    strategy = _article("NVIDIA strategy: competition and market share over the long term", 1)
    long = [company_headline_importance(a, company, NOW, LONG_FOCUS) for a in (catalyst, strategy)]
    assert long[1] > long[0]
    # Without a focus, the usual weighing is unchanged.
    assert company_headline_importance(strategy, company, NOW) == company_headline_importance(
        strategy, company, NOW, None
    )


def test_article_budgets_grow_with_the_wait() -> None:
    budgets = [article_budget(wait) for wait in (0, 60, 120, 300, 600, 1800)]
    assert budgets == [60, 120, 120, 200, 400, 400]
    assert report_articles(0) == 25
    assert report_articles(60) == 40
    assert articles_each(0, 60) == 0
    assert articles_each(60, 60) == 1
    assert articles_each(10, 400) == MOST_ARTICLES_EACH
    assert reading_seconds(0) == 0
    assert reading_seconds(12) == 10


def test_focus_note_names_the_windows() -> None:
    note = focus_note(LONG_FOCUS)
    assert "90 days" in note and "120 days" in note


def test_the_stocks_that_matter_most_get_more_articles_and_the_rest_share_what_is_left() -> None:
    # A list weighing 100 stocks gives each 4, the likeliest included, as before.
    assert article_shares(100, 25, 400) == (4, 4)
    # The whole screener's 650: the likeliest keep 4 each, the rest get one each.
    assert article_shares(650, 25, 400) == (PRIORITY_ARTICLES_EACH, 1)
    assert articles_read(650, 25, 400) == 400
    # Few stocks: every one gets more, the likeliest at least as many.
    assert article_shares(30, 10, 400) == (MOST_ARTICLES_EACH, MOST_ARTICLES_EACH)
    # With none that matter more, it is the even share it always was.
    assert article_shares(60, 0, 60) == (0, articles_each(60, 60))
    assert article_shares(0, 5, 400) == (0, 0)


def test_text_is_cut_at_a_sentence_or_a_word_and_marked() -> None:
    assert clipped("Short.", 100) == "Short."
    text = "First sentence here. Second one runs on and on past the limit"
    assert clipped(text, 30) == "First sentence here. …"
    assert clipped(text, 40) == "First sentence here. Second one runs on …"
    assert clipped("word " * 30, 22) == "word word word word …"


def test_an_article_loses_its_pages_furniture_before_it_is_cut() -> None:
    page = "\n".join(
        [
            "Markets",
            "# Acme beats estimates",
            "𝕏",
            "Share this story",
            "Acme's quarterly profit beat estimates, the company said.",
            "## What it said",
            "| Quarter | Revenue |",
            "1. Guidance raised",
            *["Filler sentence about the quarter."] * 40,
        ]
    )
    opening = article_opening(page, "Acme Beats Estimates", 200)
    assert opening.startswith("Acme's quarterly profit beat estimates")
    assert "## What it said" in opening and "| Quarter | Revenue |" in opening
    assert "1. Guidance raised" in opening and opening.endswith("…")
    assert article_opening("A short write-up.", "Acme", 200) == "A short write-up."


def test_a_summary_loses_a_press_releases_dateline() -> None:
    assert short_summary(None) == ""
    assert short_summary("AUSTIN, Texas, December 03, 2026--Acme today announced a deal.") == (
        "Acme today announced a deal."
    )
    assert short_summary("NEW YORK, Dec. 3, 2026 /PRNewswire/ -- Acme grew.") == "Acme grew."
    assert short_summary("Plain summary.") == "Plain summary."
    assert len(short_summary("x " * 200, 100)) <= 102
