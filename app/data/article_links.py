"""The address each article Claude outside the app reads is listed at: the publisher's own.

Finnhub's company feed links every story through ``finnhub.io/api/news?id=…``, a redirect
that Finnhub limits by address (:data:`app.data.articles.REDIRECT_HOSTS`). Other keys' news
gives the publisher's link itself, so for each story listed through such a redirect,
:func:`publisher_links` first looks for the same story (the same or nearly the same
headline, published at about the same moment) in the news of the user's other keys, the
cheapest first, and lists its link:

- Alpha Vantage's market-wide feed (a paid plan): one request, kept a quarter of an hour,
  for every stock at once;
- Tiingo's News API and FMP's company or market news (paid plans): one request a company,
  a free plan's refusal remembered a day, so a free key spends one request a day finding
  out.

Only a story none of them has is followed through Finnhub
(:func:`app.data.articles.resolved_links`). A company's story Finnhub still would not
lead to is last looked for in EODHD's company news, which its free plan gives at five of
its 20 calls a day, so those calls go only where an article would otherwise be lost.

Nothing here reads a publisher's page: only the providers are asked.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timezone

from app.core.clock import market_day, market_today
from app.data import alpha_vantage_news, keyed_news, tiingo_news
from app.data.articles import (
    WantedArticles,
    outside_links,
    outside_unreadable,
    redirecting,
    resolved_links,
    unlistable,
    without_links,
)
from app.data.fetcher import DataFetchError
from app.models.news import NewsArticle, NewsHeadline
from app.models.outside_articles import ArticleKind

logger = logging.getLogger(__name__)

SAME_STORY_HOURS: float = 36.0
"""Furthest apart two copies of one headline may be published and still be one story:
providers stamp a story at different moments, some at its first version, some at its last."""

NEAR_STORY_HOURS: float = 12.0
"""Furthest apart two nearly equal headlines may be published and still be one story."""

NEAR_CONTAINED: float = 0.9
"""Share of the shorter headline's words the other must hold for the two to be nearly the
same: a wire's headline with a word or two added ("full-year")."""

NEAR_SHARED: float = 0.6
"""Share of all the words either headline uses that both must hold, so a short headline
inside a longer, different one ("Acme earnings" in "Acme earnings preview: what to
expect") is not taken for it."""

MAX_DAYS: int = 92
"""Most days of a company's news asked for: Tiingo keeps about three months."""

MIN_DAYS: int = 14
"""Fewest days of a company's news asked for, as the stock page's news spans."""

LOOKUPS_AT_ONCE: int = 4
"""Groups whose news is asked of other keys at the same time."""

_WORD = re.compile(r"[a-z0-9]+")

Candidates = list[NewsArticle]
Source = Callable[[ArticleKind, str, int, datetime], Awaitable[Candidates]]


def _words(headline: str) -> list[str]:
    return _WORD.findall(headline.lower())


def same_story(headline: NewsHeadline, article: NewsArticle) -> bool:
    """Whether ``article`` (another key's) tells the story of ``headline``: the same
    headline within :data:`SAME_STORY_HOURS`, or nearly the same (:data:`NEAR_CONTAINED`,
    :data:`NEAR_SHARED`) within :data:`NEAR_STORY_HOURS`."""
    hours = abs((article.published_at - headline.published_at).total_seconds()) / 3600
    if hours > SAME_STORY_HOURS:
        return False
    ours, theirs = _words(headline.headline), _words(article.headline)
    if not ours or not theirs:
        return False
    if ours == theirs:
        return True
    mine, other = set(ours), set(theirs)
    common = len(mine & other)
    contained = common / min(len(mine), len(other))
    shared = common / len(mine | other)
    return hours <= NEAR_STORY_HOURS and contained >= NEAR_CONTAINED and shared >= NEAR_SHARED


def _usable(url: str) -> bool:
    """Whether another key's link can stand in for Finnhub's: the publisher's own page,
    on a site Claude outside the app can read."""
    return (
        url.startswith(("https://", "http://"))
        and not redirecting(url)
        and not (outside_unreadable(url))
    )


def matched(headlines: Sequence[NewsHeadline], articles: Sequence[NewsArticle]) -> dict[str, str]:
    """Each of ``headlines``' links whose story is among ``articles``, with that article's
    link: the nearest in time where several match."""
    found: dict[str, str] = {}
    usable = [article for article in articles if _usable(article.url)]
    for headline in headlines:
        if not headline.link:
            continue
        same = [article for article in usable if same_story(headline, article)]
        if same:
            nearest = min(same, key=lambda a: abs(a.published_at - headline.published_at))
            found[headline.link] = nearest.url
    return found


def _days(headlines: Sequence[NewsHeadline]) -> int:
    """Days of a company's news that reach back to the oldest of ``headlines``."""
    oldest = min(market_day(headline.published_at) for headline in headlines)
    return min(MAX_DAYS, max(MIN_DAYS, (market_today() - oldest).days + 1))


async def _alpha_vantage(kind: ArticleKind, name: str, days: int, now: datetime) -> Candidates:
    """Alpha Vantage's latest feed, every story in it, whoever's group asks."""
    try:
        return [item.article for item in await alpha_vantage_news.fetch_feed()]
    except DataFetchError as exc:
        logger.info("No Alpha Vantage news to find publishers' links in: %s", exc)
        return []


async def _tiingo(kind: ArticleKind, name: str, days: int, now: datetime) -> Candidates:
    if kind == "company":
        company = await tiingo_news.fetch_company_news(name, days, now)
        return [] if company is None else company.articles
    if kind == "market":
        market = await tiingo_news.fetch_market_news("general", now)
        return [] if market is None else market.articles
    return []


async def _fmp(kind: ArticleKind, name: str, days: int, now: datetime) -> Candidates:
    if kind == "company":
        company = await keyed_news.fetch_fmp_company_news(name, days, now)
        return [] if company is None else company.articles
    if kind == "market":
        market = await keyed_news.fetch_fmp_market_news("general", now)
        return [] if market is None else market.articles
    return []


async def _eodhd(kind: ArticleKind, name: str, days: int, now: datetime) -> Candidates:
    if kind != "company":
        return []
    found = await keyed_news.fetch_eodhd_company_news(name, days, now)
    return [] if found is None else found.articles


FIRST_SOURCES: tuple[Source, ...] = (_alpha_vantage, _tiingo, _fmp)
"""The keys' news asked before Finnhub's redirect, the cheapest first; each is asked only
for the stories the ones before it lacked."""

LAST_SOURCES: tuple[Source, ...] = (_eodhd,)
"""The keys' news asked only for a story Finnhub would not lead to."""


class _Shared:
    """One fetch of a source shared by every group that asks for it at once: Alpha
    Vantage's single feed, which the first group to ask fetches for all."""

    def __init__(self, source: Source) -> None:
        self._source = source
        self._task: asyncio.Task[Candidates] | None = None

    async def __call__(self, kind: ArticleKind, name: str, days: int, now: datetime) -> Candidates:
        if self._task is None:
            self._task = asyncio.ensure_future(self._source(kind, name, days, now))
        return await asyncio.shield(self._task)


async def _direct(
    sources: Sequence[Source],
    kind: ArticleKind,
    name: str,
    headlines: Sequence[NewsHeadline],
    now: datetime,
) -> dict[str, str]:
    """The publisher's link of each of one group's ``headlines`` that ``sources`` have,
    each source asked only for the stories the ones before it lacked."""
    found: dict[str, str] = {}
    if not headlines:
        return found
    days = _days(headlines)
    for source in sources:
        wanted = [headline for headline in headlines if headline.link not in found]
        if not wanted:
            break
        try:
            articles = await source(kind, name, days, now)
        except DataFetchError as exc:  # A key's failure leaves Finnhub's redirect to try.
            logger.info("No news from a key to find %s's publishers' links in: %s", name, exc)
            continue
        found.update(matched(wanted, articles))
    return found


MAX_PLACING_ROUNDS: int = 8
"""Most rounds :func:`publisher_links` makes: each places the links the choice made again
without the ones still unplaced lists in their stead, which a few rounds exhaust."""


async def publisher_links(wanted: WantedArticles, unattended: bool = False) -> dict[str, str]:
    """Where each link Claude outside the app may be given for ``wanted`` is to be listed,
    by link: a redirecting provider link at the publisher's own address from another key's
    news, else where the provider's redirect leads (asked patiently when ``unattended``),
    else, for a company, from EODHD's news; a link no step could place keeps its own
    address, and is then never listed (:func:`~app.data.articles.unlistable`). Since such
    a link gives its place to the stock's next backup, the choice is made again without it
    and the new links placed in turn, until every link the choice lists is placed. Every
    other link is listed as it is."""
    found: dict[str, str] = {}
    failing = await failing_publishers()
    current = without_links(wanted, unlistable(wanted, found, failing, judged_only=True))
    for _ in range(MAX_PLACING_ROUNDS):
        new = [link for link in outside_links(current) if link not in found]
        if not new:
            break
        found.update(await _placed(current, set(new), unattended))
        current = without_links(wanted, unlistable(wanted, found, failing, judged_only=True))
    return found


async def failing_publishers() -> frozenset[str]:
    """The publishers' sites claude.ai has nearly always failed to read, whose links are
    never listed (:func:`app.db.publisher_outcomes.failing_hosts`)."""
    from app.db.publisher_outcomes import failing_hosts  # Imports the database.

    return await failing_hosts()


async def _placed(wanted: WantedArticles, links: set[str], unattended: bool) -> dict[str, str]:
    """Where each of ``links`` (among ``wanted``'s) is to be listed, as
    :func:`publisher_links` places them, in one round."""
    found = {link: link for link in links}
    by_group = [
        [h for h in group if h.link in links and redirecting(h.link)] for group in wanted.ranked
    ]
    if not any(by_group):
        return found
    now = datetime.now(timezone.utc)
    slots = asyncio.Semaphore(LOOKUPS_AT_ONCE)
    first = tuple(
        _Shared(source) if source is _alpha_vantage else source for source in FIRST_SOURCES
    )

    async def lookup(
        sources: Sequence[Source], name: str, group: list[NewsHeadline]
    ) -> dict[str, str]:
        async with slots:
            return await _direct(sources, wanted.kind, name, group, now)

    direct: dict[str, str] = {}
    for part in await asyncio.gather(
        *(lookup(first, name, group) for name, group in zip(wanted.names, by_group, strict=True))
    ):
        direct.update(part)
    rest = [h.link for group in by_group for h in group if h.link and h.link not in direct]
    followed = await resolved_links(rest, unattended)
    unplaced = [
        [h for h in group if h.link in followed and redirecting(followed[h.link])]
        for group in by_group
    ]
    for part in await asyncio.gather(
        *(
            lookup(LAST_SOURCES, name, group)
            for name, group in zip(wanted.names, unplaced, strict=True)
            if group
        )
    ):
        direct.update(part)
    found.update(followed)
    found.update(direct)
    return found
