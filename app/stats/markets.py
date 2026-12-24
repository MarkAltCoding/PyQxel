"""Choosing the market-moving events of a calendar, and the market backdrop given to Claude."""

import math
import re
from collections.abc import Mapping
from datetime import date, datetime, timedelta

from app.models.markets import (
    EarningsEvent,
    FomcMeeting,
    IpoEvent,
    MarketContext,
    MarketHoliday,
    MarketNews,
    MarketStatus,
)
from app.models.news import NewsArticle, NewsHeadline

MAJOR_MARKET_CAP: float = 10e9
"""Market cap, in US dollars, from which a company's earnings report is listed by default."""
REVENUE_PER_MARKET_CAP: float = 0.2
"""Quarterly revenue estimate, per dollar of the market cap threshold, from which a company
outside the screened universe is listed: $2 billion a quarter for $10 billion, cautious
enough that small companies with large sales rarely pass."""
CONTEXT_FOMC_MEETINGS: int = 2
"""Upcoming FOMC meetings given to Claude."""
CONTEXT_HOLIDAY_DAYS: int = 30
"""Days ahead holidays are given to Claude."""
CONTEXT_EVENT_DAYS: int = 14
"""Days ahead earnings reports and IPOs are given to Claude."""
MOST_QUARTER_REVENUE: float = 400e9
"""More than any company takes in a quarter, in US dollars: the largest, Amazon and Walmart,
take under $250 billion. A higher estimate is in another currency."""
CONTEXT_EARNINGS: int = 25
"""Major earnings reports given to Claude, the largest companies'."""
CONTEXT_IPOS: int = 10
"""IPOs given to Claude, the largest."""
CONTEXT_HEADLINES: int = 30
"""Market headlines given to a stock report: the most market-moving."""
SUMMARY_CHARS: int = 240
"""Length each headline's summary given to Claude is cut to."""


_STATE_SUFFIX = re.compile(r"\s*/[A-Za-z]{2,3}/?\s*$|/\s*$")


def _name(name: str) -> str:
    """A company name as SEC listings spell it, read well: in title case when in capitals,
    and without the state of incorporation some carry, as in ``Amphenol Corp /DE/``."""
    name = _STATE_SUFFIX.sub("", name).strip()
    return name.title() if name.isupper() else name


def dollar_estimates(
    events: list[EarningsEvent],
    currencies: Mapping[str, str],
    rates: Mapping[str, float],
) -> list[EarningsEvent]:
    """Finnhub's ``events`` with every estimate in US dollars, or left out.

    A foreign company's estimates are converted, and left out when its currency has no rate.
    Both are for its US shares: Finnhub's calendar lists only the foreign companies whose
    main listing is in the US, such as Alibaba and Spotify (checked December 24, 2026). An
    estimate no company could reach is still in another currency, and is left out too.

    Args:
        events: The reports.
        currencies: The currency each foreign company among them reports in.
        rates: US dollars per unit of each currency but the dollar.
    """
    read = []
    for event in events:
        currency = currencies.get(event.symbol)
        eps, revenue = event.eps_estimate, event.revenue_estimate
        if currency is not None and currency != "USD":
            rate = rates.get(currency)
            eps = None if rate is None or eps is None else eps * rate
            revenue = None if rate is None or revenue is None else revenue * rate
        if revenue is not None and revenue > MOST_QUARTER_REVENUE:
            eps = revenue = None
        read.append(event.model_copy(update={"eps_estimate": eps, "revenue_estimate": revenue}))
    return read


def major_earnings(
    events: list[EarningsEvent],
    caps: dict[str, tuple[str, float]],
    min_market_cap: float = MAJOR_MARKET_CAP,
    max_market_cap: float | None = None,
) -> list[EarningsEvent]:
    """The reports of companies worth ``min_market_cap`` or more, and less than
    ``max_market_cap`` when one is given, named and with their market caps where known.

    A company outside the screened universe, such as a foreign issuer, has no known market
    cap, so it is sized by its quarterly revenue estimate, taken as
    :data:`REVENUE_PER_MARKET_CAP` of its market cap; with a ceiling, a company without
    an estimate is left out, since nothing says it is below it.
    """
    major: list[EarningsEvent] = []
    for event in events:
        known = caps.get(event.symbol)
        if known is not None:
            name, cap = known
            if cap >= min_market_cap and (max_market_cap is None or cap < max_market_cap):
                major.append(event.model_copy(update={"name": _name(name), "market_cap": cap}))
            continue
        revenue = event.revenue_estimate or 0
        if revenue < min_market_cap * REVENUE_PER_MARKET_CAP:
            continue
        if max_market_cap is None or 0 < revenue < max_market_cap * REVENUE_PER_MARKET_CAP:
            major.append(event)
    return major


def _size(event: EarningsEvent) -> float:
    """How large the company is, for ranking: its market cap, or else its revenue estimate
    at about five times sales, which ranks it among companies of known size."""
    if event.market_cap is not None:
        return event.market_cap
    return (event.revenue_estimate or 0) * 4 * 5


def _shorten(text: str | None) -> str | None:
    if text is None or len(text) <= SUMMARY_CHARS:
        return text
    return text[:SUMMARY_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


def market_context(
    today: date,
    fomc: list[FomcMeeting],
    holidays: list[MarketHoliday] | None,
    earnings: list[EarningsEvent] | None,
    ipos: list[IpoEvent] | None,
    news: MarketNews | None,
    status: MarketStatus | None,
    headlines: int = CONTEXT_HEADLINES,
    event_days: int = CONTEXT_EVENT_DAYS,
    holiday_days: int = CONTEXT_HOLIDAY_DAYS,
    fomc_days: int | None = None,
    earnings_count: int = CONTEXT_EARNINGS,
    ipo_count: int = CONTEXT_IPOS,
) -> MarketContext:
    """The upcoming FOMC meetings, holidays, major earnings reports, and IPOs, and the
    ``headlines`` market headlines that look most market-moving (:func:`market_importances`),
    newest first; parts passed as ``None`` are left empty.

    Args:
        event_days: Days ahead earnings reports and IPOs are listed.
        holiday_days: Days ahead market holidays are listed.
        fomc_days: Days ahead FOMC meetings are listed, at least the next
            :data:`CONTEXT_FOMC_MEETINGS`; ``None`` lists just those.
        earnings_count: Most major earnings reports listed, the largest companies'.
        ipo_count: Most IPOs listed, the largest.
    """
    soon = today + timedelta(days=event_days)
    upcoming = [meeting for meeting in fomc if meeting.end >= today]
    meetings = upcoming[:CONTEXT_FOMC_MEETINGS]
    if fomc_days is not None:
        horizon = today + timedelta(days=fomc_days)
        meetings += [m for m in upcoming[CONTEXT_FOMC_MEETINGS:] if m.start <= horizon]
    return MarketContext(
        as_of=today,
        market_open=None if status is None else status.is_open,
        fomc_meetings=meetings,
        holidays=[
            holiday
            for holiday in holidays or []
            if today <= holiday.date <= today + timedelta(days=holiday_days)
        ],
        major_earnings=sorted(
            (event for event in earnings or [] if today <= event.date <= soon),
            key=_size,
            reverse=True,
        )[:earnings_count],
        ipos=sorted(
            (ipo for ipo in ipos or [] if today <= ipo.date <= soon and ipo.status != "withdrawn"),
            key=lambda ipo: ipo.value or 0,
            reverse=True,
        )[:ipo_count],
        headlines=top_headlines(news, headlines),
    )


def top_headlines(news: MarketNews | None, count: int) -> list[NewsHeadline]:
    """The ``count`` headlines of ``news`` that look most market-moving
    (:func:`market_importances`), newest first, with shortened summaries."""
    if news is None:
        return []
    scores = market_importances(news.articles, news.fetched_at)
    ranked = sorted(enumerate(news.articles), key=lambda item: (-scores[item[0]], item[0]))[:count]
    order = {index: rank for rank, (index, _) in enumerate(ranked)}
    return [
        NewsHeadline(
            published_at=article.published_at,
            source=article.source,
            headline=article.headline,
            summary=_shorten(article.summary),
        ).linked(article.url, order[index])
        for index, article in sorted(ranked)
    ]


MAJOR_PUBLISHERS: frozenset[str] = frozenset(
    {
        "reuters",
        "bloomberg",
        "the wall street journal",
        "wsj",
        "dow jones",
        "financial times",
        "ft",
        "associated press",
        "ap",
        "cnbc",
        "marketwatch",
        "barron's",
        "the economist",
        "new york times",
    }
)
"""Publishers whose market headlines weigh more, lower case."""

HEADLINE_TOPICS: tuple[tuple[re.Pattern[str], float], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), weight)
    for pattern, weight in (
        # Monetary policy and the economy move every market at once.
        (r"\b(fed|fomc|federal reserve|powell|central bank|ecb|boj|bank of england)\b", 1.5),
        (r"\b(rate (cut|hike)s?|interest rates?|yields?|treasur(y|ies)|bond market)\b", 1.2),
        (r"\b(inflation|cpi|ppi|pce|jobs report|payrolls?|unemployment|gdp|recession)\b", 1.2),
        (r"\b(tariffs?|trade war|sanctions?|shutdown|debt ceiling|stimulus)\b", 1.0),
        (r"\b(oil|opec|crude|gold|dollar)\b", 0.6),
        # Broad market moves.
        (r"\b(s&p 500|dow|nasdaq|wall street|stocks?|markets?)\b", 0.6),
        (r"\b(sell-?off|rally|record|plunge|crash|surge|tumble|soar|slump|rout)\w*", 0.8),
        # Large corporate events.
        (r"\b(earnings|guidance|forecast|profit warning|revenue)\b", 0.6),
        (r"\b(merger|acquisition|acquires?|buyout|takeover|ipo|bankruptcy|layoffs?)\b", 0.8),
        (r"\b(antitrust|sec|lawsuit|probe|regulators?)\b", 0.5),
        (
            r"\b(apple|microsoft|nvidia|amazon|alphabet|google|meta|tesla|berkshire|jpmorgan)"
            r"\b",
            0.5,
        ),
        (r"\$\s?\d[\d,.]*\s?(billion|bn|trillion|tn)\b", 0.6),
    )
)
"""Topics that make a market headline matter more, with how much each adds."""

TOPIC_SATURATION: float = 3.0
"""Topic weight at which a headline counts as fully on topic."""

IMPORTANCE_HALF_LIFE_HOURS: float = 24.0
"""Hours after which a headline's recency counts half."""


STORY_SIMILARITY: float = 0.6
"""Share of their key words two headlines must have in common (of the words either has)
to count as one story run by several outlets."""
STORY_MIN_WORDS: int = 4
"""Key words a headline needs to be matched with another; shorter ones are too vague."""
STORY_HOURS: float = 36.0
"""Hours apart within which two similar headlines count as one story."""
OUTLET_WEIGHT: float = 0.4
"""Topic weight each further outlet running a story adds, up to :data:`MAX_EXTRA_OUTLETS`:
a story many outlets run matters more."""
MAX_EXTRA_OUTLETS: int = 3
REPEAT_FACTOR: float = 0.6
"""What a story's other copies score, as a share of their own score, so one story does not
fill the top of the list."""

_STORY_STOPWORDS: frozenset[str] = frozenset(
    {"the", "and", "for", "with", "from", "into", "over", "after", "amid", "as", "its",
     "his", "her", "their", "this", "that", "than", "but", "are", "was", "were", "has",
     "have", "had", "will", "says", "said", "new", "how", "why", "what", "who", "not"}
)  # fmt: skip
_STORY_WORD = re.compile(r"[a-z0-9&$%.]+")


def _story_words(headline: str) -> frozenset[str]:
    """A headline's key words, lower case, without short and common words, with a plural's
    "s" dropped, for telling whether two headlines tell one story."""
    words = (word.strip(".") for word in _STORY_WORD.findall(headline.lower()))
    return frozenset(
        word[:-1] if len(word) > 3 and word.endswith("s") else word
        for word in words
        if len(word) >= 3 and word not in _STORY_STOPWORDS
    )


def story_groups(articles: list[NewsArticle]) -> list[int]:
    """For each of ``articles``, the index of the first article telling the same story: one
    published within :data:`STORY_HOURS` hours whose headline shares at least
    :data:`STORY_SIMILARITY` of its key words (itself when none does)."""
    leaders: list[tuple[int, frozenset[str]]] = []
    groups: list[int] = []
    for index, article in enumerate(articles):
        words = _story_words(article.headline)
        group = index
        if len(words) >= STORY_MIN_WORDS:
            for leader, leader_words in leaders:
                apart = abs((articles[leader].published_at - article.published_at).total_seconds())
                shared = len(words & leader_words) / len(words | leader_words)
                if apart <= STORY_HOURS * 3600 and shared >= STORY_SIMILARITY:
                    group = leader
                    break
            else:
                leaders.append((index, words))
        groups.append(group)
    return groups


def headline_importance(article: NewsArticle, now: datetime, outlets: int = 1) -> float:
    """Score how market-moving ``article`` looks, from 0 to 1.

    A heuristic, not a model: the topics its headline names (monetary policy and the
    economy most, then market-wide moves and large corporate events), how many
    ``outlets`` ran the story (:data:`OUTLET_WEIGHT` for each beyond the first), whether a
    major publisher ran it, and how recent it is, halving every
    :data:`IMPORTANCE_HALF_LIFE_HOURS` hours.
    """
    topics = sum(weight for pattern, weight in HEADLINE_TOPICS if pattern.search(article.headline))
    topics += OUTLET_WEIGHT * min(max(outlets - 1, 0), MAX_EXTRA_OUTLETS)
    relevance = min(topics / TOPIC_SATURATION, 1.0)
    publisher = 1.0 if article.source.strip().lower() in MAJOR_PUBLISHERS else 0.4
    hours = max((now - article.published_at).total_seconds() / 3600.0, 0.0)
    recency = math.pow(0.5, hours / IMPORTANCE_HALF_LIFE_HOURS)
    return round((0.6 * relevance + 0.4 * publisher) * (0.4 + 0.6 * recency), 4)


def market_importances(articles: list[NewsArticle], now: datetime) -> list[float]:
    """Each of ``articles``' :func:`headline_importance`, counting the outlets that ran its
    story (:func:`story_groups`); a story's copies other than its best-scoring one count
    :data:`REPEAT_FACTOR` as much."""
    groups = story_groups(articles)
    outlets: dict[int, set[str]] = {}
    for article, group in zip(articles, groups, strict=True):
        outlets.setdefault(group, set()).add(article.source.strip().lower())
    scores = [
        headline_importance(article, now, len(outlets[group]))
        for article, group in zip(articles, groups, strict=True)
    ]
    best: dict[int, int] = {}
    for index, group in enumerate(groups):
        if group not in best or scores[index] > scores[best[group]]:
            best[group] = index
    return [
        score if best[group] == index else round(score * REPEAT_FACTOR, 4)
        for index, (score, group) in enumerate(zip(scores, groups, strict=True))
    ]


def score_headlines(news: MarketNews, now: datetime) -> MarketNews:
    """``news`` with every article's importance (:func:`market_importances`), still newest
    first."""
    scores = market_importances(news.articles, now)
    return news.model_copy(
        update={
            "articles": [
                article.model_copy(update={"importance": score})
                for article, score in zip(news.articles, scores, strict=True)
            ]
        }
    )
