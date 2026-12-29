"""Summaries of a company's news: how much it drew, when, and from whom."""

import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from app.core.clock import market_day
from app.models.news import (
    CompanyNews,
    NewsArticle,
    NewsContext,
    NewsDay,
    NewsHeadline,
    NewsOverview,
    NewsSource,
)
from app.stats.evidence import NewsFocus, focus_topic_score
from app.stats.markets import MAJOR_PUBLISHERS
from app.stats.sentiment import (
    article_label,
    article_sentiment,
    balance_sentiment,
    sentiment_label,
)

TOP_SOURCES: int = 8
"""Publishers listed in an overview."""
CONTEXT_ARTICLES: int = 60
"""Articles given to a stock report: those that matter most for the shares, newest first."""
CONTEXT_SUMMARY_CHARS: int = 300
"""Length each summary given to Claude is cut to."""


def summarize_news(news: CompanyNews, now: datetime) -> NewsOverview:
    """Count ``news``'s articles by day and by publisher, and over the last day and week."""
    by_day = Counter(market_day(article.published_at) for article in news.articles)
    days = (news.end - news.start).days + 1
    counted = days
    if news.counted_from is not None:
        counted = max((news.end - market_day(news.counted_from)).days + 1, 1)
    daily = [
        NewsDay(day=day, articles=by_day[day])
        for day in (news.start + timedelta(days=offset) for offset in range(days))
    ]
    # Ties go to the latest day.
    busiest = max(reversed(daily), key=lambda entry: entry.articles, default=None)
    sources = Counter(article.source for article in news.articles)
    return NewsOverview(
        total_articles=len(news.articles),
        last_day_articles=sum(
            now - article.published_at <= timedelta(days=1) for article in news.articles
        ),
        last_week_articles=sum(
            now - article.published_at <= timedelta(days=7) for article in news.articles
        ),
        daily_average=len(news.articles) / min(counted, days),
        busiest_day=busiest if busiest is not None and busiest.articles > 0 else None,
        latest_at=news.articles[0].published_at if news.articles else None,
        sources=[
            NewsSource(source=source, articles=count)
            for source, count in sources.most_common(TOP_SOURCES)
        ],
        daily=daily,
        counted_from=news.counted_from,
    )


def _shorten(text: str | None) -> str | None:
    if text is None or len(text) <= CONTEXT_SUMMARY_CHARS:
        return text
    return text[:CONTEXT_SUMMARY_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


CONTEXT_SOURCES: int = 5
"""Publishers named in a report's news overview."""


def news_context(
    news: CompanyNews,
    now: datetime,
    names: Sequence[str | None] = (),
    focus: NewsFocus | None = None,
) -> NewsContext:
    """The :data:`CONTEXT_ARTICLES` of ``news``'s articles that look to matter most for the
    shares (:func:`company_headline_importance`), newest first, as given to Claude, with
    the window's counts. A busy company draws hundreds of articles in two weeks, so the
    newest alone could be a single day's chatter. ``names`` are the company's names, as
    the SEC or a profile writes them, which tell articles about it from passing mentions.
    ``focus`` weighs them for a holding period, as :func:`company_headline_importance` does."""
    mine = own_news(news, names)
    overview = summarize_news(mine, now)
    labels = [article_label(article) for article in mine.articles]
    articles, company = company_articles(news.articles, company_names(news.symbol, *names))
    ranked = sorted(
        enumerate(articles),
        key=lambda item: (-company_headline_importance(item[1], company, now, focus), item[0]),
    )
    # The most important good and bad stories are kept even when they rank lower.
    kept = balance_sentiment([article_label(a) for _, a in ranked], CONTEXT_ARTICLES)
    ranked = [ranked[position] for position in kept]
    # What is read is chosen by rank: one article an event, before any second.
    places = {id(article): index for index, article in ranked}
    by_event = events_first([article for _, article in ranked], company)
    order = {places[id(article)]: rank for rank, article in enumerate(by_event)}
    chosen = [(order[index], article) for index, article in sorted(ranked)]
    return NewsContext(
        start=news.start,
        end=news.end,
        total_articles=overview.total_articles,
        last_week_articles=overview.last_week_articles,
        counted_from=overview.counted_from,
        provider=news.provider,
        last_day_articles=overview.last_day_articles,
        daily_average=round(overview.daily_average, 2),
        busiest_day=overview.busiest_day,
        daily_articles=[day.articles for day in overview.daily],
        top_sources=overview.sources[:CONTEXT_SOURCES],
        good_news=labels.count("positive"),
        bad_news=labels.count("negative"),
        articles=[
            NewsHeadline(
                published_at=article.published_at,
                source=article.source,
                headline=article.headline,
                summary=_shorten(article.summary),
                sentiment=article_label(article),
            ).linked(article.url, rank)
            for rank, article in chosen
        ],
    )


COMPANY_TOPICS: tuple[tuple[re.Pattern[str], float], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), weight)
    for pattern, weight in (
        # Results and the outlook move a company's shares most.
        (r"\b(earnings|results|quarter(ly)?|revenue|sales|profit|loss|eps)\b", 1.0),
        (r"\b(guidance|outlook|forecast|beats?|miss(es)?|tops?|falls short)\b", 1.2),
        # Analysts' views.
        (r"\b(upgrades?|downgrades?|price target|initiat\w+ coverage|rating)\b", 1.0),
        # Deals and the company's structure.
        (r"\b(merger|acquir\w+|buyout|takeover|agrees? to buy|deal|spin-?off)\b", 1.2),
        (r"\b(buyback|repurchase|dividend|stock split|offering|bankruptcy|delist\w*)\b", 1.0),
        # Leadership, legal, and regulatory trouble.
        (r"\b(ceo|cfo|chief executive|resigns?|steps down|appoint\w*|layoffs?|job cuts)\b", 0.8),
        (r"\b(lawsuit|sued|probe|investigation|sec|antitrust|fine[sd]?|settle\w*|recall)\b", 0.9),
        (r"\b(fda|approval|approves?|clinical trial|patent)\b", 0.8),
        # Big moves in the shares themselves.
        (r"\b(shares|stock)\b.*\b(jump|soar|surge|plunge|tumble|sink|slump|rall(y|ies))\w*", 0.8),
        (r"\$\s?\d[\d,.]*\s?(billion|bn|trillion|tn)\b", 0.5),
    )
)
"""Topics that make a company's headline matter more for its shares, with how much each
adds."""

COMPANY_TOPIC_SATURATION: float = 2.0
"""Topic weight at which a company headline counts as fully on topic."""

NEWS_HALF_LIFE_HOURS: float = 48.0
"""Hours after which a company headline's recency counts half; company news is sparser
than market news, so it fades more slowly."""

# How much an article is about the company (its focus, from 0 to 1). Providers tag an
# article with every company its text mentions, so a story about Dell that names Nvidia's
# chips lands in Nvidia's news; these points tell the two apart.
HEADLINE_NAMED: float = 0.7
"""Focus when the headline names the company or its ticker."""
SUMMARY_NAMED: float = 0.2
"""Focus when the summary names the company."""
SUMMARY_EARLY: float = 0.2
"""Further focus when the summary names it within its first :data:`EARLY_CHARS`
characters."""
EARLY_CHARS: int = 100
"""How far into a summary a first mention counts as early."""
SUMMARY_REPEATED: float = 0.1
"""Further focus for each further mention in the summary, up to two."""
PROVIDER_RELEVANCE: float = 0.5
"""Most focus a provider's own relevance score adds (Alpha Vantage's, from 0 to 1): none at
:data:`RELEVANCE_PASSING` or below, all of it at :data:`RELEVANCE_FULL` or above."""
RELEVANCE_PASSING: float = 0.15
RELEVANCE_FULL: float = 0.6
SHARED_TAG: float = 0.05
"""Focus taken off for each further company the provider tagged the article with, up to
four."""
OTHER_COMPANY_FOCUS: float = 0.2
"""Most focus an article can have when its headline names another company's ticker, as in
"Dell (DELL) tops estimates", and not this one."""
ABOUT_COMPANY: float = 0.5
"""Focus from which an article counts as about the company. Those that do score from
:data:`ABOUT_FLOOR` up; the rest stay below :data:`ASIDE_CEILING`, so any article about
the company ranks above every one that only mentions it."""
ABOUT_FLOOR: float = 0.4
ASIDE_CEILING: float = 0.35

_NAME_ENDINGS: frozenset[str] = frozenset(
    {"inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc",
     "llc", "lp", "ag", "se", "sa", "nv", "ab", "asa", "spa", "holdings", "holding", "group",
     "class", "a", "b", "c", "com", "adr", "ads", "the", "de", "new"}
)  # fmt: skip
"""Legal endings and share-class words left off the end of a name, as headlines do."""

_GENERIC_FIRST_WORDS: frozenset[str] = frozenset(
    {"advanced", "alpha", "american", "applied", "bank", "best", "capital", "central",
     "china", "citizens", "community", "consolidated", "digital", "east", "eastern",
     "energy", "federal", "financial", "first", "general", "global", "great", "health",
     "home", "international", "life", "main", "national", "next", "north", "northern",
     "pacific", "public", "real", "royal", "security", "smart", "south", "southern",
     "standard", "state", "united", "universal", "west", "western", "world"}
)  # fmt: skip
"""First words too common to stand for a company alone, as "American" for American
Express; the full name still counts."""

_NOT_TICKERS: frozenset[str] = frozenset(
    {"AI", "API", "AR", "CEO", "CFO", "COO", "CPU", "CTO", "EPS", "ET", "ETF", "EU", "EV",
     "FDA", "FTC", "FY", "GDP", "GPU", "IPO", "IRS", "LLM", "PT", "SEC", "UK", "US", "USA",
     "VR"}
)  # fmt: skip
"""Abbreviations headlines put in parentheses that are not another company's ticker."""

FUTURES_SYMBOLS: frozenset[str] = frozenset(
    {"CC", "CL", "CT", "DX", "ES", "GC", "GF", "HE", "HG", "HO", "KC", "LE", "NG", "NQ",
     "PA", "PL", "RB", "RTY", "SB", "SI", "VX", "YM", "ZB", "ZC", "ZF", "ZL", "ZM", "ZN",
     "ZS", "ZT", "ZW"}
)  # fmt: skip
"""Tickers that are also symbols of futures, whose news providers mix into the company's:
Hamilton (HG) was given copper's, and Colgate (CL) oil's."""

_ABROAD = r"\b(?:TSX[\s-]?V|TSX|CSE|CNSX|NEO|ASX|LSE|AIM|NSE|BSE|HKEX|SGX|JSE|FSE|FRA)\s*:\s*"
_AT_HOME = r"\b(?:NYSE(?:\s+(?:American|Arca))?|NASDAQ|NasdaqG[SM]|AMEX|CBOE)\s*:\s*"
"""An exchange outside the United States, or inside it, as an article writes it before a
ticker."""

_OTHERS_WORDS: frozenset[str] = frozenset(
    {"bancorp", "bancshares", "bankshares", "biosciences", "biotherapeutics", "fintech",
     "registry", "therapeutics"}
)  # fmt: skip
"""Words that, right after a company's first name, make it another company's unless its
own name has them: Tenet Fintech is not Tenet Healthcare, nor duPont REGISTRY DuPont.
Only words no headline puts there of the company itself, as it would "energy" or "bank"."""

_RESEARCH_SELLER = re.compile(r"research\s*(?:and|&)\s*markets\b", re.IGNORECASE)
"""The seller of market research whose releases list dozens of companies each."""

_RESEARCH_REPORT = re.compile(
    r"(?<!stock )(?<!bond )(?<!labor )(?<!job )(?<!housing )(?<!bull )(?<!bear )(?<!equity )"
    r"\b(?:market|industry)\b"
    # "Market Report 2026", "Industry Forecast to 2032", "Market Analysis 2025-2033".
    r"(?:(?:\W+\w+){0,6}?\W+(?:report|forecasts?|analysis|size|share|research|assessment|"
    r"opportunities)\b.*\b(?:20[2-4]\d\s*(?:-|\u2013|to)\s*20[2-4]\d|to\s+20[2-4]\d|by\s+20[2-4]\d)"
    r"|\s+(?:size|share|research|forecast|analysis|insights?)?\s*report\s+20[2-4]\d\b"
    r"|.*\bCAGR\b)",
    re.IGNORECASE,
)
"""A headline selling a market research report, by its shape: a market or an industry, and
a report on it with the years it covers, or its yearly growth rate."""

_MARKET_WORTH = re.compile(
    r"\bmarket\b.*\b(?:reach|worth|surpass|exceed|hit|valued at)\b.*"
    r"\b(?:million|billion|trillion|[mbt]n)\b.*\bby\s+20[2-4]\d\b",
    re.IGNORECASE,
)
"""A headline on what a market will be worth years from now: a research release, unless it
names the company, as "Nvidia sees the AI chip market reaching $1 trillion by 2030" does."""

RESEARCH_HEADLINE_CHARS: int = 300
"""How much of a headline is searched for a research report's shape: more than any real
one has, and little enough that no crafted one takes long."""

_OTHER_TICKER = re.compile(
    r"\((?:(?:NYSE|NASDAQ|Nasdaq|NYSEARCA|NYSE American|AMEX|OTC|TSX)\s*:\s*)?"
    r"([A-Z]{1,5}(?:[.-][A-Z]{1,2})?)\)"
    r"|\$([A-Z]{1,5}(?:[.-][A-Z]{1,2})?)\b"
    r"|\b(?:NYSE|NASDAQ|Nasdaq)\s*:\s*([A-Z]{1,5}(?:[.-][A-Z]{1,2})?)\b"
)
"""A ticker a headline writes as one, in parentheses, after a dollar sign, or after an
exchange."""


def _name_forms(name: str) -> list[str]:
    """Ways a headline writes ``name``: in full without its legal ending ("Hewlett Packard
    Enterprise" for "HEWLETT PACKARD ENTERPRISE CO"), and its first word alone ("Nvidia",
    "Hewlett") when that is distinctive, lower case."""
    plain = re.split(r"\s/|\(", name.lower())[0]
    words = [word.strip(",.") for word in plain.split()]
    words = [word for word in words if word]
    while words and words[-1] in _NAME_ENDINGS:
        words.pop()
    if words and words[0] == "the":
        words.pop(0)
    if not words:
        return []
    forms = [" ".join(words)] if len(" ".join(words)) >= 3 else []
    first = words[0].removesuffix(".com")
    if (
        len(first) >= 4
        and first not in _GENERIC_FIRST_WORDS
        and first not in _NAME_ENDINGS
        and first not in forms
    ):
        forms.append(first)
    return forms


def _text(article: NewsArticle) -> str:
    """The words of ``article`` a company is looked for in: its headline and summary."""
    return f"{article.headline}\n{article.summary or ''}"


@dataclass(frozen=True)
class CompanyNames:
    """How headlines and summaries name a company: its ticker and its names."""

    symbol: str
    tickers: frozenset[str]
    """The ticker as it may be written: BRK-B and BRK.B."""
    ticker: re.Pattern[str] | None
    """The ticker standing alone, in capitals."""
    names: re.Pattern[str] | None
    """Any of the company's names, in any case."""
    full: re.Pattern[str] | None = None
    """Its full name alone, without its first word standing for it."""
    lookalike: re.Pattern[str] | None = None
    """Its first word as another company's name begins (:data:`_OTHERS_WORDS`)."""
    shared: bool = False
    """Whether its ticker is something else's too (:data:`FUTURES_SYMBOLS`, or a company's
    abroad, :func:`known_among`), so the ticker alone does not name it."""

    def mentions(self, text: str) -> list[int]:
        """Where ``text`` names the company, in order."""
        spots: set[int] = set()
        if self.ticker is not None and not text.isupper():
            spots.update(match.start() for match in self.ticker.finditer(text))
        # In a text on Tenet Fintech, "Tenet" alone is not Tenet Healthcare.
        other = self.lookalike is not None and self.lookalike.search(text) is not None
        names = self.full if other else self.names
        if names is not None:
            spots.update(match.start() for match in names.finditer(text))
        return sorted(spots)

    def _listed(self, exchange: str, text: str) -> bool:
        """Whether ``text`` writes this ticker after such an ``exchange``."""
        spelled = "|".join(re.escape(ticker) for ticker in self.tickers)
        return re.search(rf"{exchange}(?:{spelled})(?![\w-])", text) is not None

    def abroad(self, article: NewsArticle) -> bool:
        """Whether ``article`` writes this ticker as one listed abroad and never names the
        company: another company's, as Canada Nickel's "(TSXV: CNC)" is not Centene's."""
        text = _text(article)
        return (
            self._listed(_ABROAD, text)
            and not self._listed(_AT_HOME, text)
            and not self.named_in(text)
        )

    def named_in(self, text: str) -> bool:
        """Whether ``text`` names the company by its name, not its ticker alone."""
        other = self.lookalike is not None and self.lookalike.search(text) is not None
        names = self.full if other else self.names
        return names is not None and names.search(text) is not None

    def mistaken(self, article: NewsArticle) -> bool:
        """Whether ``article`` was filed under this company by mistake: it names another
        whose name begins alike, or, when the ticker is ``shared``, never writes the
        company's name or its ticker on an American exchange. Never for a company whose
        name is not known, which nothing could tell apart."""
        if self.names is None:
            return False
        text = _text(article)
        if self.lookalike is not None and self.lookalike.search(text):
            return not self.mentions(text)
        return self.shared and not self.named_in(text) and not self._listed(_AT_HOME, text)

    def names_another(self, headline: str) -> bool:
        """Whether ``headline`` writes another company's ticker as one, as in "(DELL)"."""
        for match in _OTHER_TICKER.finditer(headline):
            found = next(group for group in match.groups() if group)
            if found not in self.tickers and found not in _NOT_TICKERS:
                return True
        return False


def company_names(symbol: str, *names: str | None) -> CompanyNames:
    """The ticker ``symbol`` and the company ``names`` (as the SEC or a profile writes them,
    in any case) as a headline would write them. Tickers of one or two letters, such as
    ``F`` or ``ON``, count only after a dollar sign, in parentheses, or after an exchange,
    since they are also words."""
    symbol = symbol.strip().upper()
    tickers = frozenset({symbol, symbol.replace("-", "."), symbol.replace(".", "-")})
    spelled = "|".join(re.escape(ticker) for ticker in sorted(tickers, key=len, reverse=True))
    if len(symbol) <= 2:
        ticker = re.compile(rf"(?:\$|\(|:\s*)(?:{spelled})(?![\w.-])")
    else:
        ticker = re.compile(rf"(?<![\w.&-])\$?(?:{spelled})(?![\w&]|[.-]\w)")
    forms = sorted(
        {form for name in names if name for form in _name_forms(name)}, key=len, reverse=True
    )
    whole = [form for form in forms if " " in form]
    # The first word of each name, unless the word after it is the name's own next one.
    words = {word for form in forms for word in form.split()}
    others = sorted(_OTHERS_WORDS - words)
    firsts = {form.split()[0] for form in forms}
    lookalike = None
    if firsts and others:
        spelled_firsts = "|".join(map(re.escape, sorted(firsts)))
        lookalike = re.compile(
            rf"(?<![\w&])(?:{spelled_firsts})[\s-]+(?:{'|'.join(others)})\b", re.IGNORECASE
        )
    return CompanyNames(
        symbol=symbol,
        tickers=tickers,
        ticker=ticker,
        names=_spelled(forms),
        full=_spelled(whole),
        lookalike=lookalike,
        shared=symbol in FUTURES_SYMBOLS,
    )


def _spelled(forms: Sequence[str]) -> re.Pattern[str] | None:
    """Any of the names ``forms``, standing alone and in any case; ``None`` for none."""
    if not forms:
        return None
    spelled = "|".join(r"[\s-]+".join(map(re.escape, form.split())) for form in forms)
    return re.compile(rf"(?<![\w&])(?:{spelled})(?![\w&])", re.IGNORECASE)


def known_among(company: CompanyNames, articles: Sequence[NewsArticle]) -> CompanyNames:
    """``company``, its ticker taken as shared with another's when one of ``articles`` is
    another company's listed abroad under it (:meth:`CompanyNames.abroad`)."""
    if company.shared or company.names is None:
        return company
    if any(company.abroad(article) for article in articles):
        return replace(company, shared=True)
    return company


def research_ad(article: NewsArticle, company: CompanyNames | None = None) -> bool:
    """Whether ``article`` sells a market research report rather than telling news: such a
    release lists dozens of companies, is filed under each, and says nothing of any. A
    headline that begins with ``company``'s name is its own news ("Zillow's Market Report
    2026"), as is one that names it and says what a market will be worth."""
    if _RESEARCH_SELLER.search(f"{article.source}\n{_text(article)}"):
        return True
    if "researchandmarkets" in article.url.lower():
        return True
    headline = article.headline[:RESEARCH_HEADLINE_CHARS]
    spots = company.mentions(headline) if company is not None else []
    if _RESEARCH_REPORT.search(headline):
        return 0 not in spots
    return not spots and _MARKET_WORTH.search(headline) is not None


EVENT_HOURS: float = 72.0
"""Furthest apart two articles may be published and still tell of one event."""

EVENT_SHARED: float = 0.5
"""Share of the shorter headline's telling words the other must hold, two at least, for the
two to tell of one event."""

_EVENT_WORD = re.compile(r"\$?(\d[\d,.]*)\s*(b|bn|billion|m|mn|million)\b|([a-z]+|\d+)")

_SAME_WORDS: dict[str, str] = {
    **dict.fromkeys(("acquire", "acquisition", "buy", "merger", "purchase", "takeover"), "deal"),
    **dict.fromkeys(("appoint", "hire", "tap"), "name"),
    "earning": "result",
    "profit": "result",
}
"""Words headlines use for the same thing, told apart from no other here."""

_PLAIN_WORDS: frozenset[str] = frozenset(
    {"a", "after", "ahead", "all", "amid", "an", "analyst", "and", "are", "as", "at", "back",
     "be", "beat", "buyer", "by", "can", "company", "corp", "could", "cut", "day", "down",
     "drop", "fall", "for", "from", "gain", "get", "group", "ha", "high", "hold", "how", "in",
     "inc", "into", "investor", "is", "it", "jump", "low", "lower", "ltd", "market", "may",
     "more", "new", "news", "no", "not", "now", "of", "off", "on", "or", "out", "outlook",
     "over", "price", "raise", "rating", "report", "rise", "say", "see", "sell", "set",
     "share", "slip", "stock", "target", "than", "that", "the", "thi", "to", "today", "top",
     "up", "update", "upgrade", "wa", "wall", "street", "what", "why", "will", "with", "year",
     "you"}
)  # fmt: skip
"""Words that say nothing of which event a headline tells of, each without its ending."""


def _event_words(headline: str, company: CompanyNames) -> set[str]:
    """The words of ``headline`` that tell which event it is about: without the company's
    own names, plain words, and endings, and with a sum of money as one word."""
    text = headline
    for pattern in (company.names, company.ticker):
        if pattern is not None:
            text = pattern.sub(" ", text)
    words = set()
    for amount, unit, word in _EVENT_WORD.findall(text.lower()):
        if amount:
            words.add(f"{amount.rstrip('.,')}{unit[0]}")
            continue
        for ending in ("ing", "ed", "es", "s"):
            if len(word) > len(ending) + 2 and word.endswith(ending):
                word = word.removesuffix(ending)
                break
        word = next((same for full, same in _SAME_WORDS.items() if word in (full, full[:-1])), word)
        if len(word) > 1 and word not in _PLAIN_WORDS and f"{word}e" not in _PLAIN_WORDS:
            words.add(word)
    return words


def events_first(articles: Sequence[NewsArticle], company: CompanyNames) -> list[NewsArticle]:
    """``articles`` of ``company``, the most important first, with each one that tells of
    the same event as one before it (:data:`EVENT_HOURS`, :data:`EVENT_SHARED`) moved after
    the rest: the articles read are the first few, and two on one deal would cost the
    company the news of another. The repeats stay, as backups."""
    first: list[tuple[NewsArticle, set[str]]] = []
    again: list[NewsArticle] = []
    for article in articles:
        words = _event_words(article.headline, company)

        def same(other: NewsArticle, others: set[str]) -> bool:
            hours = abs((article.published_at - other.published_at).total_seconds()) / 3600
            shared = len(words & others)
            fewest = min(len(words), len(others))
            return hours <= EVENT_HOURS and shared >= 2 and shared >= EVENT_SHARED * fewest

        if any(same(other, others) for other, others in first):
            again.append(article)
        else:
            first.append((article, words))
    return [article for article, _ in first] + again


_YAHOO_STUB = re.compile(
    r"^https?://(?:[\w-]+\.)*yahoo\.com/m/([0-9a-f-]{16,})(?:/|$)", re.IGNORECASE
)
"""The address of a Yahoo page that opens another publisher's story, and the story's id."""


def _once(articles: Sequence[NewsArticle]) -> list[NewsArticle]:
    """``articles`` with one link for each story Yahoo gives the same id."""
    seen: set[str] = set()
    kept = []
    for article in articles:
        stub = _YAHOO_STUB.match(article.url)
        if stub and stub[1].lower() in seen:
            continue
        if stub:
            seen.add(stub[1].lower())
        kept.append(article)
    return kept


def company_articles(
    articles: Sequence[NewsArticle], company: CompanyNames
) -> tuple[list[NewsArticle], CompanyNames]:
    """``articles`` without those that are no news of ``company``: market research ads
    (:func:`research_ad`), and another's filed under it by mistake
    (:meth:`CompanyNames.mistaken`); and ``company`` as they show it to be known
    (:func:`known_among`). A story that only mentions the company stays, ranked low, and
    one Yahoo links twice is given once."""
    company = known_among(company, articles)
    kept = [a for a in _once(articles) if not research_ad(a, company) and not company.mistaken(a)]
    return kept, company


def company_focus(article: NewsArticle, company: CompanyNames) -> float:
    """How much ``article`` is about ``company`` rather than only mentioning it, from 0 to 1.

    Whether its headline names the company (:data:`HEADLINE_NAMED`), how early and how
    often its summary does, the provider's own relevance score where one is sent, and how
    many other companies the provider tagged it with. A headline that writes another
    company's ticker and not this one's caps it at :data:`OTHER_COMPANY_FOCUS`, and one
    that is no news of the company at all has none (:func:`company_articles`).
    """
    if company.mistaken(article) or research_ad(article, company):
        return 0.0
    named = bool(company.mentions(article.headline))
    focus = HEADLINE_NAMED if named else 0.0
    spots = company.mentions(article.summary or "")
    if spots:
        focus += SUMMARY_NAMED + SUMMARY_REPEATED * min(len(spots) - 1, 2)
        if spots[0] < EARLY_CHARS:
            focus += SUMMARY_EARLY
    if article.relevance is not None:
        share = (article.relevance - RELEVANCE_PASSING) / (RELEVANCE_FULL - RELEVANCE_PASSING)
        focus += PROVIDER_RELEVANCE * min(max(share, 0.0), 1.0)
    if article.tickers:
        others = len({ticker for ticker in article.tickers if ticker not in company.tickers})
        focus -= SHARED_TAG * min(others, 4)
    if not named and company.names_another(article.headline):
        focus = min(focus, OTHER_COMPANY_FOCUS)
    # Rounded, so sums such as 0.7 - 0.2 meet the thresholds they reach.
    return round(min(max(focus, 0.0), 1.0), 4)


def company_headline_importance(
    article: NewsArticle,
    symbol: str | CompanyNames,
    now: datetime,
    focus: NewsFocus | None = None,
) -> float:
    """Score how much ``article`` looks to matter for a company's shares, from 0 to 1.

    A heuristic, not a model. First, whether the article is about the company at all
    (:func:`company_focus`): one that is (focus of :data:`ABOUT_COMPANY` or more) scores
    from :data:`ABOUT_FLOOR` up, and one that only mentions it stays below
    :data:`ASIDE_CEILING`, whatever its topic or publisher. Within each, the focus, the
    company events its headline names (results and guidance, analyst ratings, deals,
    leadership, legal, and regulatory news), whether a major publisher ran it, and how
    recent it is, halving every :data:`NEWS_HALF_LIFE_HOURS` hours.

    With ``focus`` (:func:`app.stats.evidence.news_focus`, from the holding period), the
    recency halves over the focus's half-life instead, and the subjects it favors (coming
    events for a short hold, strategy and competition for a long one) count as well.

    Args:
        symbol: The company's ticker, or :func:`company_names` to recognize its names too.
        focus: How the holding period weighs the news; ``None`` for the usual weighing.
    """
    company = company_names(symbol) if isinstance(symbol, str) else symbol
    topics = sum(weight for pattern, weight in COMPANY_TOPICS if pattern.search(article.headline))
    topic = min(topics / COMPANY_TOPIC_SATURATION, 1.0)
    publisher = 1.0 if article.source.strip().lower() in MAJOR_PUBLISHERS else 0.4
    hours = max((now - article.published_at).total_seconds() / 3600.0, 0.0)
    half_life = NEWS_HALF_LIFE_HOURS if focus is None else focus.half_life_hours
    recency = math.pow(0.5, hours / half_life)
    if focus is not None:
        # The subjects the holding period favors share the topic's weight with the usual
        # company events, as far as the focus says they count.
        favored = focus_topic_score(article.headline, focus)
        topic = (1 - focus.topic_weight) * topic + focus.topic_weight * max(topic, favored)
    about = company_focus(article, company)
    base = (0.45 * about + 0.35 * topic + 0.2 * publisher) * (0.4 + 0.6 * recency)
    if about >= ABOUT_COMPANY:
        return round(ABOUT_FLOOR + (1 - ABOUT_FLOOR) * base, 4)
    return round(ASIDE_CEILING * base, 4)


def score_company_news(
    articles: list[NewsArticle], symbol: str, now: datetime, names: Sequence[str | None] = ()
) -> list[NewsArticle]:
    """``articles`` with each one's :func:`company_headline_importance`, and whether it is
    about the company (:data:`ABOUT_COMPANY`), in the same order; ``names`` are the
    company's names, as the SEC or a profile writes them."""
    company = known_among(company_names(symbol, *names), articles)
    return [
        article.model_copy(
            update={
                "importance": company_headline_importance(article, company, now),
                "about_company": company_focus(article, company) >= ABOUT_COMPANY,
                "sentiment": (score := article_sentiment(article)),
                "sentiment_label": sentiment_label(score),
            }
        )
        for article in articles
    ]


def own_news(news: CompanyNews, names: Sequence[str | None] = ()) -> CompanyNews:
    """``news`` with only the articles about the company (:func:`company_focus` of at least
    :data:`ABOUT_COMPANY`), for counting how much news it drew: providers tag a company in
    many stories about others."""
    company = known_among(company_names(news.symbol, *names), news.articles)
    return news.model_copy(
        update={
            "articles": [
                article
                for article in news.articles
                if company_focus(article, company) >= ABOUT_COMPANY
            ]
        }
    )
