"""Whether a news article reads as good or bad news for the company, from its headline.

Alpha Vantage's paid news feed scores each article's sentiment toward each company it
names, and that score is used where it is sent. Finnhub's free company news has no score,
so :func:`headline_sentiment` reads the headline and summary against a short list of words
and phrases that, in financial news, usually mean good news ("beats", "raises guidance",
"upgrade") or bad ("misses", "cuts guidance", "lawsuit"), turning a word around after a
negation ("fails to beat"). It is a rough reading of the words, not of the article, and
"neutral" covers both news with no tone and news it cannot read.

Claude's Picks and portfolio reviews use it to read a balanced set of articles: when every
article to be read about a stock is good news and a bad one exists, the least important
is swapped for the most important bad one, and the other way around
(:func:`balance_sentiment`).
"""

import re
from functools import lru_cache
from collections.abc import Sequence

from app.models.news import NewsArticle, Sentiment

POSITIVE_FROM: float = 0.15
"""Least score read as positive; the negative of it, the most read as negative. Alpha
Vantage draws its "somewhat bullish" and "somewhat bearish" lines at the same place."""


def _words(*pairs: tuple[str, float]) -> tuple[tuple[re.Pattern[str], float], ...]:
    return tuple(
        (re.compile(rf"\b(?:{pattern})\b", re.IGNORECASE), weight) for pattern, weight in pairs
    )


TONE_WORDS = _words(
    # Good news for the shares.
    (r"beats?|beating|tops|topped|exceeds?|exceeded|surpass\w*|blows? past", 1.0),
    (
        r"raises? (its |full-year |annual )?(guidance|outlook|forecast|dividend)|hikes? dividend",
        1.2,
    ),
    (r"upgrade[sd]?|outperform|overweight|price target (raised|hike)|raises? price target", 1.0),
    (r"record (revenue|sales|profit|earnings|quarter|high)|all-time high", 1.0),
    (r"soar\w*|surg\w*|jump\w*|rall(y|ies|ied)|climb\w*|gains?|rises?|rose|rebound\w*", 0.6),
    (r"strong|robust|solid|accelerat\w*|boom\w*|bullish|optimis\w*|upbeat", 0.5),
    (r"wins?|won|awarded|secures?|lands|landed|approv(al|ed|es)|clear(s|ed) by", 0.7),
    (r"buyback|repurchase|special dividend|partnership|expands?|breakthrough", 0.5),
    (r"profit(able)?|growth|grows|grew|momentum", 0.3),
    # Bad news for the shares.
    # "Missed out on" is regret, not a missed estimate.
    (
        r"miss(es|ed)?(?!\s+out\b)|falls? short|short of (estimates|expectations)|disappoint\w*",
        -1.0,
    ),
    (
        r"cuts? (its |full-year |annual )?(guidance|outlook|forecast|dividend)|lowers? "
        r"(guidance|outlook|forecast)|warns?|warning|profit warning",
        -1.2,
    ),
    (
        r"downgrade[sd]?|underperform|underweight|price target (cut|lowered)|cuts? price target",
        -1.0,
    ),
    (r"lawsuit|sues?|sued|probe|investigation|subpoena|fraud|indict\w*|charged|fined|fines", -0.9),
    (r"recall\w*|outage|breach|hack\w*|halt\w*|delay\w*|shortage|on strike|workers strike", -0.7),
    (
        r"plunge\w*|tumbl\w*|slump\w*|sink\w*|sank|drops?|dropped|falls?|fell|slides?|slid|"
        r"declin\w*|loses|losses|loss|sell-?off|crash\w*",
        -0.6,
    ),
    (r"weak\w*|slow(s|ed|ing|down)?|bearish|pessimis\w*|concerns?|worr\w*|fears?|risks?", -0.5),
    (r"layoffs?|job cuts|cuts? jobs|restructur\w*|bankrupt\w*|default\w*|delist\w*", -0.9),
    (r"resign\w*|steps? down|ousted", -0.4),
    (r"short seller|short report|dilut\w*|stock offering|secondary offering", -0.7),
)
"""Words and phrases with the tone they usually carry in a company's news, from -1.2
(bad) to 1.2 (good)."""

NEGATION = re.compile(
    r"\b(not|no|never|fails? to|failed to|without|despite|lack of)\s+(\w+\s+){0,2}$",
    re.IGNORECASE,
)
"""A negation just before a word, which turns its tone around."""

SATURATION: float = 2.0
"""Total weight read as wholly positive or negative."""

CONFLICT_SHARE: float = 0.5
"""How strong the weaker side's cues must be, as a share of the stronger side's, for an
article to be read as neither good nor bad."""


@lru_cache(maxsize=50_000)
def headline_sentiment(headline: str, summary: str | None = None) -> float:
    """How good the news in ``headline`` (and, weighed half as much, ``summary``) reads
    for the company, from -1 (bad) to 1 (good); 0 when it has no tone.

    Remembered for the last 50,000 articles, since a run of picks or a review labels the
    same articles several times and each takes dozens of pattern searches."""
    good = bad = 0.0
    for text, weight in ((headline, 1.0), (summary or "", 0.5)):
        for pattern, tone in TONE_WORDS:
            for match in pattern.finditer(text):
                before = text[max(0, match.start() - 30) : match.start()]
                signed = weight * (-tone if NEGATION.search(before) else tone)
                if signed > 0:
                    good += signed
                else:
                    bad -= signed
    # Cues that pull about as hard both ways leave the tone unread, rather than a guess.
    if min(good, bad) >= CONFLICT_SHARE * max(good, bad) > 0:
        return 0.0
    return max(-1.0, min(1.0, (good - bad) / SATURATION))


def sentiment_label(score: float | None) -> Sentiment | None:
    """``positive``, ``negative``, or ``neutral`` for a score from -1 to 1; ``None`` for
    none."""
    if score is None:
        return None
    if score >= POSITIVE_FROM:
        return "positive"
    if score <= -POSITIVE_FROM:
        return "negative"
    return "neutral"


def article_sentiment(article: NewsArticle) -> float:
    """How good ``article`` reads for the company, from -1 to 1: the provider's score
    where it sent one, otherwise :func:`headline_sentiment`."""
    if article.sentiment is not None:
        return article.sentiment
    return round(headline_sentiment(article.headline, article.summary), 4)


def article_label(article: NewsArticle) -> Sentiment:
    """``positive``, ``negative``, or ``neutral`` for ``article``."""
    return sentiment_label(article_sentiment(article)) or "neutral"


def balance_sentiment(labels: Sequence[Sentiment | None], read: int) -> list[int]:
    """Which of a stock's articles to read, by position, when ``labels`` are their
    sentiments from the most important first and ``read`` of them are to be read: the
    first ``read``, except that when none of those is negative (or positive) and one
    exists further down, the least important of them makes way for the most important
    such article. When ``read`` is 1 and the stock has both, a second is read, so that
    both sides are always seen. Positions come back in order of importance."""
    count = len(labels)
    if count == 0 or read <= 0:
        return []
    has_both = "positive" in labels and "negative" in labels
    chosen = list(range(min(max(read, 2 if has_both else 1), count)))
    for side in ("negative", "positive"):
        if any(labels[i] == side for i in chosen):
            continue
        found = next((i for i in range(count) if labels[i] == side), None)
        if found is None:
            continue
        # Make way with the least important article whose side is not the only one shown.
        other = "positive" if side == "negative" else "negative"
        sole = [i for i in chosen if labels[i] == other]
        drop = next(
            (i for i in reversed(chosen) if not (labels[i] == other and len(sole) == 1)),
            chosen[-1],
        )
        chosen[chosen.index(drop)] = found
    return sorted(chosen)
