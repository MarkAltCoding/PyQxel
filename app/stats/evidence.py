"""What Claude reads about a company, chosen for how long it is to be held.

Claude's Picks, portfolio reviews, and stock reports all weigh a company's news, and what
matters in it depends on the holding period. A one-week hold turns on the last few days'
news and the events just ahead (an earnings report, an FOMC meeting, a product launch),
so the newest stories and those naming a coming event come first. A hold of a year or
more turns on the business itself (strategy, competition, guidance, and what the company
files with the SEC), so a longer window of news is fetched, an older story fades more
slowly, and stories on those subjects come first. :func:`news_focus` makes that choice in
one place for all three, and :func:`article_budget` and :func:`articles_each` decide how
many articles are read in full for the time the person will wait.
"""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.models.security_facts import CandidateEvents

TopicWeights = tuple[tuple[re.Pattern[str], float], ...]


def _topics(*pairs: tuple[str, float]) -> TopicWeights:
    return tuple((re.compile(pattern, re.IGNORECASE), weight) for pattern, weight in pairs)


CATALYST_TOPICS: TopicWeights = _topics(
    # An event that has a date and is coming soon.
    (r"\b(ahead of|preview|expected to report|reports? (next|this) week|on deck)\b", 1.0),
    (r"\b(earnings (date|call|preview)|investor day|analyst day|conference|keynote)\b", 0.9),
    (r"\b(launch\w*|unveil\w*|release date|rollout|debut\w*|event)\b", 0.7),
    (r"\b(fed|fomc|rate (cut|hike|decision)|cpi|jobs report)\b", 0.6),
    (r"\b(vote|deadline|ruling|verdict|hearing|pdufa|expir\w+)\b", 0.7),
)
"""Headlines naming an event just ahead, which a short hold turns on."""

STRATEGY_TOPICS: TopicWeights = _topics(
    # The business itself, which a long hold turns on.
    (r"\b(strategy|strategic|long[- ]term|roadmap|vision|transformation|pivot)\b", 1.0),
    (r"\b(compet\w+|rival\w*|market share|pricing power|moat|disrupt\w*)\b", 1.0),
    (r"\b(guidance|outlook|forecast|targets?|multi-year|investor day|capital allocation)\b", 0.9),
    (r"\b(10-k|10-q|annual report|8-k|filing|proxy)\b", 0.8),
    (r"\b(capex|capital spending|invest\w* \$|new (plant|factory)|expansion|margins?)\b", 0.7),
    (r"\b(regulat\w+|antitrust|patent|lawsuit|tariff\w*)\b", 0.5),
)
"""Headlines on strategy, competition, guidance, and filings, which a long hold turns on."""


@dataclass(frozen=True)
class NewsFocus:
    """How a company's news is chosen for one holding period."""

    name: str
    """``short``, ``medium``, or ``long``."""
    news_days: int
    """Days of news fetched for each company: one provider request whatever the length."""
    filing_days: int
    """Days of a company's SEC filings given: long enough for a long hold to include the
    latest quarterly or annual report."""
    half_life_hours: float
    """Hours over which a story's weight for being recent halves."""
    topics: TopicWeights
    """Subjects that make a headline matter more for this hold, beyond the usual ones."""
    topic_weight: float
    """How much those subjects count, from 0 (not at all) to 1."""
    description: str
    """What was favored, in words, for Claude and for the copied prompt."""


SHORT_HOLD_DAYS: float = 31.0
"""Longest hold, in days, read as a short one: up to about a month."""

LONG_HOLD_DAYS: float = 365.0
"""Shortest hold, in days, read as a long one: a year."""

SHORT_FOCUS = NewsFocus(
    name="short",
    filing_days=30,
    news_days=14,
    half_life_hours=36.0,
    topics=CATALYST_TOPICS,
    topic_weight=0.6,
    description="For this short hold, the company news favors the last few days' stories "
    "and those naming an event just ahead (an earnings report, an FOMC meeting, a product "
    "launch, a ruling).",
)

MEDIUM_FOCUS = NewsFocus(
    name="medium",
    filing_days=60,
    news_days=45,
    half_life_hours=7 * 24.0,
    topics=CATALYST_TOPICS + STRATEGY_TOPICS,
    topic_weight=0.35,
    description="For this hold of a few months, the company news covers the last six "
    "weeks, weighing coming events and the business's direction (guidance, competition, "
    "filings) about equally.",
)

LONG_FOCUS = NewsFocus(
    name="long",
    filing_days=120,
    news_days=90,
    half_life_hours=30 * 24.0,
    topics=STRATEGY_TOPICS,
    topic_weight=0.6,
    description="For this long hold, the company news covers the last three months and "
    "favors strategy, competition, guidance, and filings over day-to-day moves.",
)


def news_focus(horizon_days: float | None) -> NewsFocus:
    """How news is chosen for a hold of ``horizon_days``: a month or less is short, a year
    or more is long, and anything between is medium. Without a holding period (a stock
    report, whose thesis looks about a year ahead), the long focus."""
    if horizon_days is None or horizon_days >= LONG_HOLD_DAYS:
        return LONG_FOCUS
    if horizon_days <= SHORT_HOLD_DAYS:
        return SHORT_FOCUS
    return MEDIUM_FOCUS


def focus_note(focus: NewsFocus) -> str:
    """What the news and filings Claude is given cover, in words, for the context's
    ``news_focus``."""
    return (
        f"{focus.description} Each company's news reaches back {focus.news_days} days, "
        f"and its SEC filings {focus.filing_days} days."
    )


def focus_topic_score(headline: str, focus: NewsFocus, saturation: float = 2.0) -> float:
    """How strongly ``headline`` names the subjects ``focus`` favors, from 0 to 1."""
    total = sum(weight for pattern, weight in focus.topics if pattern.search(headline))
    return min(total / saturation, 1.0)


ARTICLES_BY_WAIT: tuple[tuple[int, int], ...] = ((600, 400), (300, 200), (60, 120), (0, 60))
"""Company articles read in full for a list of picks or a review, by the least wait that
earns them. Reading a page takes a few seconds on the user's Anthropic key, not a Finnhub
request, so a longer wait reads more of them, as many as a long wait allows. More articles
never take the place of other data: the figures, headlines, filings, and signals are kept
whatever the count."""

MOST_ARTICLES_EACH: int = 10
"""Most articles read in full for one stock, however few stocks there are."""

CANDIDATE_ARTICLE_CHARS: int = 4000
"""Length each of those articles is cut to, about 650 words."""

BRIEF_ARTICLE_CHARS: int = 1000
"""Length of each article when brief write-ups are asked for, about 160 words: the facts
that matter most to an investor, so the same articles take a quarter of the room."""


def candidate_article_chars(brief: bool) -> int:
    """Length each company article read for picks or a review is written up in."""
    return BRIEF_ARTICLE_CHARS if brief else CANDIDATE_ARTICLE_CHARS


PICKS_ARTICLE_CHARS: int = BRIEF_ARTICLE_CHARS
"""Length each company article is given to Claude in a list of picks, about 160 words: a
list weighs hundreds of companies, and at the full length their articles alone took half
of a prompt too long for claude.ai to read whole (Session 3b, December 2026). Articles are
written up at this length for picks, and a longer one stored before is cut to its
opening (:func:`article_opening`)."""

PICKS_SUMMARY_CHARS: int = 100
"""Length a publisher's summary is cut to in a list of picks, for a headline whose article
is not given: enough to say what the story is, beyond its headline."""

_CLUTTER_LINE = 40
"""A line of a page's text shorter than this, ending in no punctuation and marked as
nothing in Markdown, is taken for the page's furniture (a byline, a share button, a
section's name) rather than the article."""

_MARKED = re.compile(r"^(#|\||[-*+>] |\d+[.)] )")
_ENDS_A_SENTENCE = re.compile(r"[.!?:;)\]\"'”’%]$")
_DATELINE = re.compile(
    r"^[A-Z][A-Za-z .,'\-]{1,60}, [A-Z][a-z]{2,8}\.? \d{1,2}, \d{4}\s*(?:/[^/]{1,40}/)?\s*"
    r"(?:--|—|–|-)\s*"
)


def _words(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def clipped(text: str, limit: int) -> str:
    """``text`` cut to at most about ``limit`` characters, at the end of a sentence or line
    where one falls in its last two fifths, else at a word, with "…" to show it goes on."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind(".\n"), cut.rfind("\n"))
    if end > limit * 0.6:
        cut = cut[: end + 1]
    elif " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip() + " …"


def article_opening(text: str, headline: str, limit: int = PICKS_ARTICLE_CHARS) -> str:
    """An article's text cleared of the page's furniture (short unmarked lines with no
    closing punctuation, and a heading that repeats ``headline``), then cut to ``limit``
    (:func:`clipped`). A write-up already that short is returned as it was."""
    if len(text) <= limit:
        return text
    title = _words(headline)
    kept: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            if kept and kept[-1]:
                kept.append("")
            continue
        if stripped.startswith("#") and title and _words(stripped) == title:
            continue
        if (
            len(stripped) < _CLUTTER_LINE
            and not _MARKED.match(stripped)
            and not _ENDS_A_SENTENCE.search(stripped)
        ):
            continue
        kept.append(line.rstrip())
    return clipped("\n".join(kept), limit)


def short_summary(summary: str | None, limit: int = PICKS_SUMMARY_CHARS) -> str:
    """A publisher's summary without a press release's opening dateline ("AUSTIN, Texas,
    December 3, 2026--"), cut to ``limit``; empty without one."""
    if not summary:
        return ""
    return clipped(_DATELINE.sub("", summary.strip(), count=1), limit)


REPORT_ARTICLES_BY_WAIT: tuple[tuple[int, int], ...] = ((60, 40), (0, 25))
"""A company's articles read in full for its own stock report, by the least wait that
earns them."""

REPORT_ARTICLE_CHARS: int = 6000
"""Length each article given to a stock report is cut to, about 1,000 words."""


def article_budget(wait_seconds: float) -> int:
    """Company articles read in full in all for a list of picks or a review, for a wait of
    ``wait_seconds``."""
    return next(count for least, count in ARTICLES_BY_WAIT if wait_seconds >= least)


def report_articles(wait_seconds: float) -> int:
    """Articles read in full for a stock report, for a wait of ``wait_seconds``."""
    return next(count for least, count in REPORT_ARTICLES_BY_WAIT if wait_seconds >= least)


def articles_each(stocks: int, budget: int) -> int:
    """Articles read for each of ``stocks`` with news: an even share of ``budget``, from
    one to :data:`MOST_ARTICLES_EACH`. Each stock's first is read before any stock's
    second, so when ``budget`` runs out it is the least likely picks or smallest holdings
    that get fewer."""
    if stocks <= 0:
        return 0
    return max(1, min(MOST_ARTICLES_EACH, budget // stocks))


PRIORITY_ARTICLES_EACH: int = 4
"""Fewest articles read for each of the stocks that matter most (the likeliest picks, the
tickers the person added, the first pass's wildcards, or a review's holdings), as many as
every stock got when a list weighed 100: enough for both sides of its news and more."""


def article_shares(stocks: int, priority: int, budget: int) -> tuple[int, int]:
    """Articles read for each of the first ``priority`` of ``stocks`` with news, and for
    each of the rest, from ``budget`` in all: the first get at least
    :data:`PRIORITY_ARTICLES_EACH` (more when the budget allows every stock as much, up to
    :data:`MOST_ARTICLES_EACH`), and the rest share what is left, at least one each, as
    far as it goes. With no ``priority``, every stock gets :func:`articles_each`."""
    if stocks <= 0:
        return 0, 0
    priority = min(max(priority, 0), stocks)
    if priority == 0:
        return 0, articles_each(stocks, budget)
    top = min(MOST_ARTICLES_EACH, max(PRIORITY_ARTICLES_EACH, budget // stocks))
    others = stocks - priority
    rest = articles_each(others, max(0, budget - priority * top)) if others else 0
    return top, rest


def articles_read(stocks: int, priority: int, budget: int) -> int:
    """About how many articles :func:`article_shares` reads in all, within ``budget``."""
    top, rest = article_shares(stocks, priority, budget)
    priority = min(max(priority, 0), max(stocks, 0))
    return min(budget, top * priority + rest * (max(stocks, 0) - priority))


READING_AT_ONCE: int = 6
"""Requests reading articles at the same time (:mod:`app.ai.articles`)."""

ARTICLE_SECONDS: int = 5
"""About how long one article takes to read, through Anthropic's web fetch or directly."""


def reading_seconds(articles: int) -> int:
    """About how long reading ``articles`` in full takes, :data:`READING_AT_ONCE` at a
    time."""
    return math.ceil(max(articles, 0) / READING_AT_ONCE) * ARTICLE_SECONDS


def with_article_openings[E: CandidateEvents](
    events: Sequence[E], limit: int = PICKS_ARTICLE_CHARS
) -> list[E]:
    """``events`` with each article's text cut to its opening (:func:`article_opening`), as
    a list of picks gives them to Claude, whether the list is made in the app or outside
    it; the headlines, summaries, and filings are kept as they were."""
    return [
        item.model_copy(
            update={
                "headlines": [
                    (
                        headline.model_copy(
                            update={
                                "text": article_opening(headline.text, headline.headline, limit)
                            }
                        )
                        if headline.text
                        else headline
                    )
                    for headline in item.headlines
                ]
            }
        )
        for item in events
    ]
