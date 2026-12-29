"""The text of news articles, read from their publishers' pages, for Claude.

A provider's news feed gives a headline, a link, and at most a short summary. Claude
writes better reports from the articles themselves, so :func:`read_articles` follows the
links of the articles that matter most, keeps the story (the page's ``<article>`` or
``<main>``, without its menus, footers, and side columns), and returns it as Markdown
(:mod:`app.data.markdown`), within a length: a longer article is written up shorter by
Claude on the user's key where one was sent (:func:`use_condenser`), else cut.

Publishers' terms do not clearly allow their pages to be read by a paid product's
server, so the server reads them itself only where the admin allows it
(:func:`app.db.app_settings.article_pages_allowed`). Otherwise each article is read by
Anthropic's web fetch tool on the user's own Anthropic key and written up in Claude's
words (:func:`app.ai.articles.read_with_web_fetch`, registered by the app at startup with
:func:`use_remote_reader`, since this layer makes no AI requests itself). A page that
cannot be read (a paywall, a refusal, a timeout, too little text) is left out quietly:
the headline and summary are still given.

The links come from providers, and a link or a redirect could point inside the server's
own network, such as the cloud's metadata service. Every hop is resolved first and
refused unless every address it names is a public one.
"""

import asyncio
import hashlib
import ipaddress
import logging
import socket
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from urllib.parse import urljoin, urlsplit
from weakref import WeakKeyDictionary

import httpx2
from bs4 import BeautifulSoup

from app.core.cache import cache_get, cache_set
from app.data.markdown import html_to_markdown
from app.data.pacing import shared_pacer
from app.models.news import NewsHeadline
from app.models.outside_articles import ArticleKind
from app.stats.sentiment import balance_sentiment

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS: float = 8.0
"""How long one page may take; a slow publisher is left out rather than waited for."""

PAGE_SECONDS: float = 15.0
"""How long one page may take in all, redirects included."""

MAX_PAGE_BYTES: int = 3_000_000
"""Pages larger than this are not read."""

MAX_REDIRECTS: int = 5
"""Redirects followed from a provider's link, which often passes through a tracker."""

PAGES_AT_ONCE: int = 8
"""Pages fetched together."""

MIN_ARTICLE_CHARS: int = 400
"""Less text than this is a paywall, a cookie notice, or a video page, not an article."""

CACHE_SIZE: int = 512
"""Articles kept in memory, so the same story is not fetched for every report."""

USER_AGENT: str = "Mozilla/5.0 (compatible; PyQxel news reader)"

PAGE_FURNITURE: list[str] = [
    "nav",
    "header",
    "footer",
    "aside",
    "figure",
    "figcaption",
]
"""Parts of a page that are not the story."""

_cache: OrderedDict[str, str | None] = OrderedDict()
"""Link -> the article's full Markdown, or ``None`` when the page could not be read."""


MAX_READ_ROUNDS: int = 4
"""Rounds of reading for one request: the articles chosen, then, three times at most, the
next most important in place of each that could not be read."""

SERVER_UNREADABLE: frozenset[str] = frozenset({"chartmill", "fintel"})
"""Publishers (as :func:`publisher` names them) whose pages the server never reads: in
December 2026 not one of 28 of their articles held a story the server could find."""

WEB_FETCH_UNREADABLE: frozenset[str] = frozenset({"benzinga", "chartmill", "cnbc", "fintel"})
"""Publishers whose pages Anthropic's web fetch tool never reads: in December 2026 it was
refused every page of Benzinga, CNBC, and ChartMill (``url_not_accessible``), and given
only Fintel's menus. Their headlines are still given; only reading them is skipped."""


OUTSIDE_UNREADABLE_HOSTS: frozenset[str] = frozenset(
    {
        "news.google.com",
        "bloomberg.com",
        "seekingalpha.com",
        "barchart.com",
        "proactiveinvestors.com",
    }
)
"""Sites whose links claude.ai's web fetch tool never read in the batches of December 21,
2026, never listed for Claude outside the app: Google News's redirecting links (Reuters's
stories in Finnhub's market feed), too long or refused by its robots rules, and which the
server cannot follow (they lead to another Google address, and the publisher's needs
Google's undocumented decoding); Bloomberg's, blocked; and Seeking Alpha's (nearly all of
Finnhub's deal feed), refused with a client error in every batch. Barchart's (13 of 13 not
found) and Proactive's (4 of 4 blocked) joined them after the ten batches of December 27.
Their headlines and summaries are still given."""

YAHOO_STUBS: str = "/m/"
"""How the path of a Yahoo Finance page begins that only opens another publisher's story:
claude.ai was refused all 6 of them on December 27, 2026, while Yahoo's own pages, the most
read of any site, open."""


def outside_unreadable(link: str | None) -> bool:
    """Whether ``link`` is on a site in :data:`OUTSIDE_UNREADABLE_HOSTS`, or one of its
    subdomains, or is one of Yahoo's pages that only open another's story
    (:data:`YAHOO_STUBS`)."""
    parts = urlsplit(link or "")
    host = (parts.hostname or "").lower()

    def on(site: str) -> bool:
        return host == site or host.endswith(f".{site}")

    return any(on(site) for site in OUTSIDE_UNREADABLE_HOSTS) or (
        on("yahoo.com") and parts.path.startswith(YAHOO_STUBS)
    )


def publisher(source: str) -> str:
    """A news source's name compared without case, spaces, or punctuation:
    ``"Seeking Alpha"`` and ``"SeekingAlpha"`` are both ``"seekingalpha"``."""
    return "".join(character for character in source.lower() if character.isalnum())


async def unreadable_publishers() -> frozenset[str]:
    """The publishers the reader the current request uses never gets an article from."""
    from app.db.app_settings import article_pages_allowed  # Imports the database.

    return SERVER_UNREADABLE if await article_pages_allowed() else WEB_FETCH_UNREADABLE


def clear_article_cache() -> None:
    """Forget every article read, for tests."""
    _cache.clear()


async def _public(url: str) -> bool:
    """Whether ``url`` is http(s) and every address its host resolves to is public."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            parts.hostname,
            parts.port or (443 if parts.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except OSError:
        return False
    for *_, address in infos:
        ip = ipaddress.ip_address(address[0])
        if not ip.is_global or ip.is_multicast:
            return False
    return bool(infos)


def _reached_public(response: httpx2.Response) -> bool:
    """Whether the connection behind ``response`` reached a public address; true when the
    transport does not say, as a test's does not."""
    stream = response.extensions.get("network_stream")
    peer = None if stream is None else stream.get_extra_info("server_addr")
    if not peer:
        return True
    try:
        ip = ipaddress.ip_address(peer[0])
    except ValueError:
        return False
    return ip.is_global and not ip.is_multicast


def story_markdown(html: str) -> str:
    """The story on an article page as Markdown: its ``<article>`` (the longest, when a
    page has several), else its ``<main>``, else its body, without menus and footers."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(PAGE_FURNITURE):
        tag.decompose()
    articles = soup.find_all("article")
    root = (
        max(articles, key=lambda tag: len(tag.get_text()))
        if articles
        else soup.find("main") or soup.body or soup
    )
    return html_to_markdown(root)


async def _page(client: httpx2.AsyncClient, url: str) -> str | None:
    """The HTML at ``url``, following redirects that stay on public addresses."""
    for _ in range(MAX_REDIRECTS + 1):
        if not await _public(url):
            return None
        async with client.stream("GET", url) as response:
            # The name was checked above, but the connection resolved it again: a host
            # that answers differently the second time (DNS rebinding) is refused here,
            # by the address actually reached, before anything is read.
            if not _reached_public(response):
                return None
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    return None
                url = urljoin(url, location)
                continue
            if response.status_code != 200:
                return None
            if "html" not in response.headers.get("content-type", ""):
                return None
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_PAGE_BYTES:
                    return None
            return body.decode(response.encoding or "utf-8", errors="replace")
    return None


async def _read(client: httpx2.AsyncClient, url: str, slots: asyncio.Semaphore) -> str | None:
    """One article's Markdown, from memory or its page; ``None`` when it cannot be read."""
    if url in _cache:
        _cache.move_to_end(url)
        return _cache[url]
    async with slots:
        try:
            # A page that trickles in is cut off as a whole, not only between bytes.
            html = await asyncio.wait_for(_page(client, url), PAGE_SECONDS)
            text = None if html is None else await asyncio.to_thread(story_markdown, html)
        except (httpx2.HTTPError, TimeoutError, UnicodeError, ValueError) as exc:
            logger.info("The article at %s could not be read: %s", url, exc)
            text = None
    if text is not None and len(text) < MIN_ARTICLE_CHARS:
        text = None
    _cache[url] = text
    while len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)
    return text


WRITE_UP_SLACK: float = 1.3
"""How far past its length Claude's write-up of an article may run before it is cut: a
write-up is asked for in words, which come out a little long or short, and cutting one
loses its last facts for a few hundred characters' saving."""


def write_up(text: str, limit: int) -> str:
    """Claude's write-up of an article, cut only well past ``limit``."""
    return _cut(text, round(limit * WRITE_UP_SLACK))


_write_up = write_up


def _cut(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters at a paragraph or word boundary, marked."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    boundary = head.rfind("\n\n")
    if boundary < limit // 2:
        boundary = head.rfind(" ")
    return head[: max(boundary, 1)].rstrip() + "\n\n[…the rest of the article is left out]"


RemoteReader = Callable[[list[str], int], Awaitable[dict[str, str]]]
"""Reads articles by link without the server downloading them: the web fetch tool."""

_remote_reader: RemoteReader | None = None

Condenser = Callable[[dict[str, str], int], Awaitable[dict[str, str]]]
"""Writes up articles the server read (link -> full text) at most a length each, by link:
Claude, on the request's Anthropic key."""

_condenser: Condenser | None = None

REDIRECT_HOSTS: frozenset[str] = frozenset({"finnhub.io"})
"""Providers whose news links only redirect to the publisher's page, asked once for where
they lead, so the tool is handed the article's own address."""

REDIRECTS_PER_SECOND: int = 8
"""Redirecting links asked a second, across the whole server. Finnhub limits its news links
by address, apart from any key: 16 at once, 33 of 40 were refused with 429, and refusals
began after about a dozen at 25 a second, while 300 in a row at 10 a second were all
answered (measured December 23, 2026)."""

REDIRECT_ATTEMPTS: int = 5
"""Times one redirecting link is asked, while a person waits, before it is given up: a
refusal holds every lookup on the server for its wait (``Retry-After``, else 1, 2, 4, then 8
seconds) and asks again."""

UNATTENDED_REDIRECT_SECONDS: float = 30 * 60
"""How long a run no one waits on (a scheduled or background list) keeps asking one refused
redirecting link, its waits growing to :data:`MAX_RETRY_SECONDS`: such a run has hours, and a
link given up is an article lost."""

MAX_RETRY_SECONDS: float = 60.0
"""Longest wait before a refused link is asked again."""

REDIRECT_KEEP_SECONDS: float = 180 * 24 * 60 * 60
"""How long where a redirecting link leads is kept, in memory and in Redis when it is set: a
story's link always leads to the same page, so each is asked of the provider once across
runs, users, and instances. Half a year is far past the news any prompt reads."""


def use_remote_reader(reader: RemoteReader | None) -> None:
    """Read articles with ``reader`` when the server does not read pages itself."""
    global _remote_reader
    _remote_reader = reader


def use_condenser(condenser: Condenser | None) -> None:
    """Write up the articles the server reads that are too long with ``condenser``."""
    global _condenser
    _condenser = condenser


async def _condensed(texts: dict[str, str], max_chars: int) -> dict[str, str]:
    """``texts`` (link -> an article the server read) within ``max_chars`` each: a longer
    one written up shorter by the condenser, else cut at a paragraph."""
    long = {url: text for url, text in texts.items() if len(text) > max_chars}
    written: dict[str, str] = {}
    if long and _condenser is not None:
        try:
            written = await _condenser(long, max_chars)
        except Exception as exc:  # Articles add to a report; a failure never stops it.
            logger.warning("Articles could not be condensed: %s", exc)
    return {
        url: _write_up(written[url], max_chars) if written.get(url) else _cut(text, max_chars)
        for url, text in texts.items()
    }


def _retry_seconds(response: httpx2.Response, attempt: int) -> float:
    """How long to wait before asking a refused link again: the provider's ``Retry-After``
    where it gives one in seconds, else 1, 2, 4, 8 seconds and on, at most
    :data:`MAX_RETRY_SECONDS` either way."""
    try:
        return min(float(response.headers.get("retry-after", "")), MAX_RETRY_SECONDS)
    except ValueError:
        return min(float(2**attempt), MAX_RETRY_SECONDS)


def redirecting(link: str | None) -> bool:
    """Whether ``link`` is a provider's link that only redirects (:data:`REDIRECT_HOSTS`)."""
    return (urlsplit(link or "").hostname or "").lower() in REDIRECT_HOSTS


def _followed_key(url: str) -> str:
    """Where the page a redirecting link leads to is kept: a hash of the public link."""
    return "newslink:" + hashlib.sha256(url.encode()).hexdigest()[:32]


async def _resolved(client: httpx2.AsyncClient, url: str, patient: bool = False) -> str:
    """Where a provider's redirecting news link leads; ``url`` itself otherwise, or when it
    cannot be learned. A link followed before is answered from the cache
    (:data:`REDIRECT_KEEP_SECONDS`). Otherwise only the provider is asked, never the
    publisher, no faster than :data:`REDIRECTS_PER_SECOND` across the server; a refusal
    (429) holds every lookup for its wait, then the link is asked again, up to
    :data:`REDIRECT_ATTEMPTS` times, or for :data:`UNATTENDED_REDIRECT_SECONDS` when
    ``patient`` (no one waits on the run)."""
    if not redirecting(url):
        return url
    key = _followed_key(url)
    kept = await cache_get(key)
    if kept:
        return kept
    pacer = shared_pacer("redirects", REDIRECTS_PER_SECOND)
    loop = asyncio.get_running_loop()
    give_up = loop.time() + UNATTENDED_REDIRECT_SECONDS
    attempt = 0
    while True:
        await pacer.wait()
        try:
            response = await client.get(url)
        except httpx2.HTTPError:
            return url
        if response.status_code != 429:
            break
        wait = _retry_seconds(response, attempt)
        attempt += 1
        if (loop.time() + wait > give_up) if patient else attempt >= REDIRECT_ATTEMPTS:
            logger.warning("A redirecting news link was refused %d times", attempt)
            return url
        pacer.hold(wait)
        await asyncio.sleep(wait)
    location = response.headers.get("location") if response.is_redirect else None
    target = urljoin(url, location) if location else url
    if urlsplit(target).scheme not in ("http", "https"):
        return url
    if not redirecting(target):
        await cache_set(key, target, REDIRECT_KEEP_SECONDS)
    return target


async def _read_remotely(urls: list[str], max_chars: int) -> dict[str, str]:
    """The articles at ``urls``, read by the remote reader, by their links as given."""
    if _remote_reader is None:
        return {}
    async with httpx2.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
        targets = await asyncio.gather(*(_resolved(client, url) for url in urls))
    by_target = dict(zip(targets, urls, strict=True))
    try:
        texts = await _remote_reader(list(by_target), max_chars)
    except Exception as exc:  # Articles add to a report; a failure never stops it.
        logger.warning("Articles could not be read remotely: %s", exc)
        return {}
    return {by_target[target]: _write_up(text, max_chars) for target, text in texts.items() if text}


RESOLVING_AT_ONCE: int = 16
"""Providers' redirecting links waiting on the pacer together, for Claude outside the app."""

_following: "WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Future[str]]]" = (
    WeakKeyDictionary()
)
"""Each event loop's redirecting links being followed now, so a link asked twice at once
(the gathering's early start and the batches' making) goes to the provider once."""

_early: set[asyncio.Task[dict[str, str]]] = set()
"""Placings started while a prompt is still gathered, kept until they end."""


async def resolved_links(urls: Sequence[str], patient: bool = False) -> dict[str, str]:
    """Where each of ``urls`` leads, by link: a provider's redirecting link
    (:data:`REDIRECT_HOSTS`) asked of the provider alone, never the publisher, as the app
    does before its own reader (:func:`_resolved`, patiently when ``patient``); any other
    link as it is. A link already being followed is waited for, not asked again. For the
    article prompts pasted into Claude outside the app, whose web fetch tool is then handed
    the publisher's page."""
    wanted = list(dict.fromkeys(urls))
    found = {url: url for url in wanted}
    links = [url for url in wanted if redirecting(url)]
    if not links:
        return found
    loop = asyncio.get_running_loop()
    flights = _following.setdefault(loop, {})
    mine: dict[str, asyncio.Future[str]] = {}
    theirs: dict[str, asyncio.Future[str]] = {}
    for url in links:
        if url in flights:
            theirs[url] = flights[url]
        else:
            mine[url] = flights[url] = loop.create_future()
    slots = asyncio.Semaphore(RESOLVING_AT_ONCE)

    async def lead(client: httpx2.AsyncClient, url: str) -> str:
        target = url
        try:
            async with slots:
                target = await _resolved(client, url, patient)
        finally:
            _settle(flights, url, mine[url], target)
        return target

    async def one(client: httpx2.AsyncClient, url: str) -> str:
        if url in mine:
            return await lead(client, url)
        return await asyncio.shield(theirs[url])

    try:
        async with httpx2.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
            targets = await asyncio.gather(*(one(client, url) for url in links))
    finally:
        # A lookup cancelled before it began still answers whoever waits on it.
        for url, flight in mine.items():
            _settle(flights, url, flight, url)
    found.update(zip(links, targets, strict=True))
    return found


def _settle(
    flights: dict[str, asyncio.Future[str]], url: str, flight: asyncio.Future[str], target: str
) -> None:
    """End one link's lookup with ``target``, for whoever waits on it."""
    if flights.get(url) is flight:
        del flights[url]
    if not flight.done():
        flight.set_result(target)


def place_early(record: "WantedArticles", unattended: bool = False) -> None:
    """Begin finding where each of ``record``'s links is to be listed now, in the
    background (:func:`app.data.article_links.publisher_links`), so a prompt's links are
    mostly placed while the rest of it is gathered rather than all at once when its
    batches are made, which then take the result (:func:`placed_links`)."""
    if not any(redirecting(link) for link in outside_links(record)):
        return
    from app.data.article_links import publisher_links  # Imports the keys' news modules.

    task = asyncio.get_running_loop().create_task(publisher_links(record, unattended))
    record.placing.append(task)
    _early.add(task)
    task.add_done_callback(_early.discard)


async def placed_links(record: "WantedArticles", unattended: bool = False) -> dict[str, str]:
    """Where each of ``record``'s links is to be listed: what :func:`place_early` found,
    or found now when it began on another event loop or did not finish."""
    from app.data.article_links import publisher_links  # Imports the keys' news modules.

    loop = asyncio.get_running_loop()
    for task in record.placing:
        if task.get_loop() is loop and not task.cancelled():
            try:
                return await asyncio.shield(task)
            except Exception as exc:  # Placing links again is better than none.
                logger.warning("Finding publishers' links early failed: %s", exc)
    return await publisher_links(record, unattended)


async def read_articles(urls: list[str], max_chars: int) -> dict[str, str]:
    """The text of each article in ``urls`` that could be read, as Markdown of at most
    ``max_chars``, by link: read by the server itself where the admin allows it (and
    written up shorter by Claude when it is longer, else cut), else by the remote reader
    (Anthropic's web fetch tool on the user's key)."""
    from app.db.app_settings import article_pages_allowed  # Imports the database.

    wanted = list(dict.fromkeys(url for url in urls if url))
    if not wanted:
        return {}
    if not await article_pages_allowed():
        return await _read_remotely(wanted, max_chars)
    slots = asyncio.Semaphore(PAGES_AT_ONCE)
    async with httpx2.AsyncClient(
        timeout=TIMEOUT_SECONDS,
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html"},
    ) as client:
        texts = await asyncio.gather(*(_read(client, url, slots) for url in wanted))
    return await _condensed({url: text for url, text in zip(wanted, texts) if text}, max_chars)


def _turns(
    ranked: list[list[NewsHeadline]], each: int, failed: set[str]
) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    """The links to read from each group's ``ranked`` headlines, ``each`` a group and
    leaving out those in ``failed``, so the next most important article (of the same side,
    by :func:`~app.stats.sentiment.balance_sentiment`) takes the place of one that could
    not be read: every group's first; the second of each company with good and bad news,
    with its first (the two hold both sides); and the rest, in turns."""
    picks: list[list[str]] = []
    both: list[bool] = []
    for group in ranked:
        readable = [h for h in group if h.link not in failed]
        labels = [h.sentiment for h in readable]
        positions = balance_sentiment(labels, each)
        picks.append([readable[position].link or "" for position in positions])
        both.append("positive" in labels and "negative" in labels)
    first = [links[0] for links in picks if links]
    second = [(links[0], links[1]) for links, mixed in zip(picks, both) if mixed and len(links) > 1]
    rest: list[str] = []
    for round_ in range(1, max((len(links) for links in picks), default=0)):
        rest.extend(
            links[round_]
            for links, mixed in zip(picks, both)
            if round_ < len(links) and not (mixed and round_ == 1)
        )
    return first, second, rest


def _chosen(
    ranked: list[list[NewsHeadline]],
    each: int,
    total: int | None,
    failed: set[str],
    first_groups: int = 0,
    first_each: int = 0,
) -> list[str]:
    """The links to read, most important first, as far as ``total`` allows: the first
    ``first_groups`` groups' (the stocks that matter most), ``first_each`` each, then the
    other groups', ``each`` each (:func:`_turns`). The first groups' first articles, and
    the second of each of them with both good and bad news, are always read, as is the
    second of any other such company whose first is, beyond ``total`` if need be."""
    top_first, top_second, top_rest = _turns(ranked[:first_groups], first_each, failed)
    first, second, rest = _turns(ranked[first_groups:], each, failed)
    always = top_first + [link for pair in top_second for link in pair[1:]]
    if total is None:
        return always + top_rest + first + [b for _, b in second] + rest
    room = max(0, total - len(always))
    taken = (top_rest + first)[:room]
    read = set(taken)
    seconds = [b for a, b in second if a in read]
    room = max(0, room - len(taken) - len(seconds))
    return always + taken + seconds + rest[:room]


@dataclass(frozen=True)
class WantedArticles:
    """One call of :func:`with_article_texts` made while articles are left for Claude
    outside the app (:func:`articles_left_unread`): what it would have read, and from what."""

    kind: ArticleKind
    names: list[str]
    """Each group's name: its ticker, or the market's or the deals'."""
    ranked: list[list[NewsHeadline]]
    """Each group's headlines that may be read, the most important first."""
    each: int
    max_chars: int
    total: int | None
    first_groups: int
    first_each: int
    placing: list[asyncio.Task[dict[str, str]]] = field(
        default_factory=list, compare=False, repr=False
    )
    """Where its links are to be listed, being found since it was recorded
    (:func:`place_early`)."""


_left_unread: ContextVar[list[WantedArticles] | None] = ContextVar(
    "articles_left_unread", default=None
)

_unattended: ContextVar[bool] = ContextVar("articles_left_unattended", default=False)
"""Whether no one waits on the prompt whose articles are left unread, so its links are
followed patiently (:data:`UNATTENDED_REDIRECT_SECONDS`)."""


@contextmanager
def articles_left_unread(
    on: bool = True, unattended: bool = False
) -> Iterator[list[WantedArticles]]:
    """Within it (when ``on``), :func:`with_article_texts` reads nothing: each call records
    what it would have read in the list yielded and gives its headlines back as they were,
    for Claude outside the app to write up, and begins following the providers'
    redirecting links it would list (:func:`place_early`), patiently when ``unattended``.
    Tasks started inside share the list."""
    wanted: list[WantedArticles] = []
    if not on:
        yield wanted
        return
    token = _left_unread.set(wanted)
    patience = _unattended.set(unattended)
    try:
        yield wanted
    finally:
        _unattended.reset(patience)
        _left_unread.reset(token)


def outside_choice(
    wanted: WantedArticles,
) -> list[tuple[list[NewsHeadline], list[NewsHeadline]]]:
    """For each of ``wanted``'s groups, the articles the app would read first, and the
    backups it would read in their place, as far as :data:`MAX_READ_ROUNDS` goes, were
    every page unreadable: everything it could try, the most important first. Claude
    outside the app reads the first choices, and a backup only for one it cannot read."""
    args = (wanted.each, wanted.total)
    tops = (wanted.first_groups, wanted.first_each)
    first = set(_chosen(wanted.ranked, *args, set(), *tops))
    tried = set(first)
    for _ in range(MAX_READ_ROUNDS - 1):
        new = [link for link in _chosen(wanted.ranked, *args, tried, *tops) if link not in tried]
        if not new:
            break
        tried.update(new)
    return [
        (
            [h for h in group if h.link in first],
            [h for h in group if h.link in tried and h.link not in first],
        )
        for group in wanted.ranked
    ]


def without_links(wanted: WantedArticles, dropped: Collection[str]) -> WantedArticles:
    """``wanted`` with the headlines linked to any of ``dropped`` left out, so the stock's
    next backup of the same side takes each one's place, as an unreadable page's would."""
    if not dropped:
        return wanted
    return replace(
        wanted,
        ranked=[[h for h in group if h.link not in dropped] for group in wanted.ranked],
        placing=[],
    )


def publisher_host(link: str | None) -> str:
    """The site of ``link`` as publishers' outcomes are counted by: its host name in lower
    case, without a leading ``www.``."""
    host = (urlsplit(link or "").hostname or "").lower()
    return host.removeprefix("www.")


def unlistable(
    wanted: WantedArticles,
    placed: Mapping[str, str],
    failing: Collection[str] = (),
    judged_only: bool = False,
) -> set[str]:
    """``wanted``'s links never to be listed for Claude outside the app, at the address
    ``placed`` gives them (or their own, when it gives none): a provider's redirect
    (:data:`REDIRECT_HOSTS`), since claude.ai's fetch tool would ask the provider in turn,
    whose limit then refuses it, a page claude.ai never reads wherever a redirect led to it
    (:func:`outside_unreadable`), and one on a site in ``failing``, whose pages claude.ai
    has nearly always failed to read (:mod:`app.db.publisher_outcomes`). With
    ``judged_only``, a redirect not yet in ``placed`` is left to be placed first."""
    unlisted = set()
    for group in wanted.ranked:
        for h in group:
            if judged_only and h.link not in placed and redirecting(h.link):
                continue
            address = placed.get(h.link or "", h.link)
            if h.link and (
                redirecting(address)
                or outside_unreadable(address)
                or publisher_host(address) in failing
            ):
                unlisted.add(h.link)
    return unlisted


def outside_links(wanted: WantedArticles) -> list[str]:
    """Every link :func:`outside_choice` would list for ``wanted``, first choices and backups."""
    return [
        headline.link
        for first, backups in outside_choice(wanted)
        for headline in (*first, *backups)
        if headline.link
    ]


MAX_KEPT_ROUNDS: int = 64
"""Most rounds :func:`kept_among` makes its choice again, well past a company's headlines."""


def kept_among(
    ranked: list[list[NewsHeadline]],
    each: int,
    total: int | None,
    first_groups: int,
    first_each: int,
    readable: set[str],
) -> list[str]:
    """The links whose write-ups the app would keep had exactly ``readable`` of
    ``ranked``'s pages been readable: its choice made again in place of each that was not,
    until nothing new is chosen, so write-ups pasted back from outside the app are chosen
    among as the app chooses among the pages it read."""
    tried: set[str] = set()
    failed: set[str] = set()
    chosen: list[str] = []
    # Each round tries every group's next choice together, so a company's few dozen
    # headlines settle in as many rounds; the cap only bounds what a crafted list can cost.
    for _ in range(MAX_KEPT_ROUNDS):
        chosen = _chosen(ranked, each, total, failed, first_groups, first_each)
        new = [link for link in chosen if link not in tried]
        if not new:
            break
        tried.update(new)
        failed.update(link for link in new if link not in readable)
    return [link for link in dict.fromkeys(chosen) if link in readable]


async def with_article_texts(
    groups: list[list[NewsHeadline]],
    each: int,
    max_chars: int,
    total: int | None = None,
    first_groups: int = 0,
    first_each: int = 0,
    kind: ArticleKind = "company",
    names: Sequence[str] | None = None,
) -> list[list[NewsHeadline]]:
    """``groups`` of headlines (one company's, or the market's), with the text of the
    ``each`` articles that matter most in every group, as far as ``total`` articles in all
    allows, filled in where their pages could be read. Every group's first article is
    read before any group's second.

    A company's articles are balanced by sentiment: when none of those to be read is bad
    news (or good) and one is among its headlines, the least important makes way for the
    most important such one, and a company with both is read twice even when ``each`` is
    one (:func:`app.stats.sentiment.balance_sentiment`), beyond ``total`` if need be.

    The first ``first_groups`` groups (the stocks that matter most) get ``first_each``
    articles each, read before any other group's, so a ``total`` too small for all is
    spent on them first.

    An article that cannot be read gives its place to the next most important one, chosen
    the same way, so each company still gets its count and both sides of its news where
    its headlines allow, in up to :data:`MAX_READ_ROUNDS` rounds. Publishers whose pages
    the reader in use never gets (:func:`unreadable_publishers`) are not tried. Every
    headline is kept either way: one whose article was not read keeps its headline and
    the provider's summary.

    Within :func:`articles_left_unread`, nothing is read: what would have been is
    recorded under ``kind`` and ``names`` (each group's name), for Claude outside the app,
    whose web fetch tool never reads :data:`WEB_FETCH_UNREADABLE`'s publishers or the sites
    in :data:`OUTSIDE_UNREADABLE_HOSTS` either."""
    left = _left_unread.get()
    skipped = WEB_FETCH_UNREADABLE if left is not None else await unreadable_publishers()
    ranked = [
        sorted(
            (
                h
                for h in group
                if h.rank is not None
                and h.link
                and publisher(h.source) not in skipped
                and not (left is not None and outside_unreadable(h.link))
            ),
            key=lambda h: h.rank or 0,
        )
        for group in groups
    ]
    if left is not None:
        record = WantedArticles(
            kind=kind,
            names=list(names) if names is not None else [kind] * len(groups),
            ranked=ranked,
            each=each,
            max_chars=max_chars,
            total=total,
            first_groups=first_groups,
            first_each=first_each,
        )
        left.append(record)
        place_early(record, _unattended.get())
        return groups
    texts: dict[str, str] = {}
    failed: set[str] = set()
    chosen: list[str] = []
    for _ in range(MAX_READ_ROUNDS):
        chosen = _chosen(ranked, each, total, failed, first_groups, first_each)
        wanted = [link for link in chosen if link not in texts]
        if not wanted:
            break
        found = await read_articles(wanted, max_chars)
        texts.update(found)
        failed.update(link for link in wanted if link not in found)
    kept = {link: texts[link] for link in chosen if link in texts}
    if not kept:
        return groups
    return [
        [
            (
                headline.model_copy(update={"text": kept[headline.link]})
                if headline.link is not None and headline.link in kept
                else headline
            )
            for headline in group
        ]
        for group in groups
    ]
