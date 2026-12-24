"""Tests for reading the articles behind the news for Claude: which are chosen, how a page
becomes Markdown, and that no link can reach inside the server's own network."""

import asyncio
import gzip
import tracemalloc
from datetime import datetime, timezone

import httpx2
import pytest

from app.data import articles
from app.data.markdown import html_to_markdown
from app.models.news import NewsHeadline


def _headline(name: str, rank: int) -> NewsHeadline:
    return NewsHeadline(
        published_at=datetime(2026, 11, 23, tzinfo=timezone.utc), source="Wire", headline=name
    ).linked(f"https://news.example/{name}", rank)


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/computeMetadata/v1/",
        "http://127.0.0.1:8000/health",
        "http://10.0.0.5/",
        "file:///etc/passwd",
        "http://[::1]/",
    ],
)
def test_links_inside_the_servers_network_are_refused(url: str) -> None:
    assert not asyncio.run(articles._public(url))


def test_each_groups_first_article_is_read_before_any_groups_second(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    async def read(urls: list[str], max_chars: int) -> dict[str, str]:
        asked.extend(urls)
        return {url: f"text of {url.rsplit('/', 1)[-1]}" for url in urls}

    monkeypatch.setattr(articles, "read_articles", read)
    groups = [[_headline("a2", 1), _headline("a1", 0)], [_headline("b1", 0), _headline("b2", 1)]]

    read_groups = asyncio.run(articles.with_article_texts(groups, 2, 100, total=3))

    assert [url.rsplit("/", 1)[-1] for url in asked] == ["a1", "b1", "a2"]
    assert [h.text for h in read_groups[0]] == ["text of a2", "text of a1"]
    assert [h.text for h in read_groups[1]] == ["text of b1", None]
    assert "url" not in read_groups[0][0].model_dump(), "the link is never stored"


def test_a_page_keeps_its_story_as_markdown_without_its_menus() -> None:
    html = """<html><body><nav><a>Home</a><a>Markets</a></nav>
    <article><h1>Acme beats estimates</h1><p>Revenue rose 12%.</p>
    <table><tr><th>Quarter</th><th>Revenue</th></tr><tr><td>Q3</td><td>$1.2B</td></tr>
    <tr><td>Q2</td><td>$1.1B</td></tr></table></article><footer>© News</footer></body></html>"""

    text = articles.story_markdown(html)

    assert text.startswith("# Acme beats estimates")
    assert "| Q3 | $1.2B |" in text and "Home" not in text and "© News" not in text


def test_a_filing_table_keeps_its_columns_with_signs_joined_to_numbers() -> None:
    html = """<table><tr><td></td><td colspan="3">2025</td><td colspan="3">2024</td></tr>
    <tr><td>Revenue</td><td>$</td><td>1,234</td><td></td><td>$</td><td>1,000</td><td></td></tr>
    <tr><td>Net loss</td><td></td><td>(12</td><td>)</td><td></td><td>(3</td><td>)</td></tr>
    </table>"""

    assert html_to_markdown(html).splitlines() == [
        "| | 2025 | 2024 |",
        "| --- | --- | --- |",
        "| Revenue | $1,234 | $1,000 |",
        "| Net loss | (12) | (3) |",
    ]


class _Stream:
    """Stands in for the connection behind a response, at ``address``."""

    def __init__(self, address: str) -> None:
        self.address = address

    def get_extra_info(self, name: str) -> object:
        return (self.address, 443) if name == "server_addr" else None


@pytest.mark.parametrize(
    ("address", "public"),
    [("23.14.92.70", True), ("10.0.0.7", False), ("169.254.169.254", False), ("::1", False)],
)
def test_a_connection_that_reached_a_private_address_is_refused(address: str, public: bool) -> None:
    """A host that resolves to a public address when checked and a private one when
    connected to (DNS rebinding) is caught by where the connection actually went."""
    from app.data.articles import _reached_public

    response = httpx2.Response(200, extensions={"network_stream": _Stream(address)})
    assert _reached_public(response) is public
    assert _reached_public(httpx2.Response(200)) is True


def _labeled(name: str, rank: int, sentiment: str | None, source: str = "Wire") -> NewsHeadline:
    return NewsHeadline(
        published_at=datetime(2026, 11, 23, tzinfo=timezone.utc),
        source=source,
        headline=name,
        sentiment=sentiment,  # type: ignore[arg-type]
    ).linked(f"https://news.example/{name}", rank)


def _reader_that_fails(
    monkeypatch: pytest.MonkeyPatch, unreadable: set[str], skipped: frozenset[str] = frozenset()
) -> list[list[str]]:
    """Reads every article but those named in ``unreadable``, recording each round's
    links; ``skipped`` publishers are never tried."""
    rounds: list[list[str]] = []

    async def read(urls: list[str], max_chars: int) -> dict[str, str]:
        rounds.append([url.rsplit("/", 1)[-1] for url in urls])
        return {url: "text" for url in urls if url.rsplit("/", 1)[-1] not in unreadable}

    async def none_skipped() -> frozenset[str]:
        return skipped

    monkeypatch.setattr(articles, "read_articles", read)
    monkeypatch.setattr(articles, "unreadable_publishers", none_skipped)
    return rounds


def test_an_unread_article_gives_its_place_to_the_next_of_the_same_side(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rounds = _reader_that_fails(monkeypatch, {"bad1"})
    group = [
        _labeled("good1", 0, "positive"),
        _labeled("bad1", 1, "negative"),
        _labeled("good2", 2, "positive"),
        _labeled("bad2", 3, "negative"),
    ]

    [read] = asyncio.run(articles.with_article_texts([group], 2, 100))

    assert rounds == [["good1", "bad1"], ["bad2"]], "the next bad story, not the next story"
    assert [h.headline for h in read if h.text] == ["good1", "bad2"]
    assert len(read) == 4, "every headline is kept, read or not"


def test_reading_stops_when_a_company_has_no_more_articles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rounds = _reader_that_fails(monkeypatch, {"a", "b", "c"})
    group = [_labeled(name, rank, None) for rank, name in enumerate("abc")]

    [read] = asyncio.run(articles.with_article_texts([group], 1, 100))

    assert rounds == [["a"], ["b"], ["c"]]
    assert all(h.text is None for h in read) and len(read) == 3


def test_publishers_the_reader_never_gets_are_not_tried_but_keep_their_headlines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rounds = _reader_that_fails(monkeypatch, set(), frozenset({"benzinga"}))
    group = [_labeled("blocked", 0, None, "Benzinga"), _labeled("open", 1, None, "Yahoo")]

    [read] = asyncio.run(articles.with_article_texts([group], 1, 100))

    assert rounds == [["open"]]
    assert [(h.headline, h.text) for h in read] == [("blocked", None), ("open", "text")]


def test_publisher_names_match_however_a_feed_writes_them() -> None:
    assert articles.publisher("Seeking Alpha") == articles.publisher("SeekingAlpha")
    assert articles.publisher("CNBC") in articles.WEB_FETCH_UNREADABLE


def test_a_long_page_the_server_read_is_written_up_shorter_else_cut() -> None:
    long_text = "First paragraph.\n\n" + "word " * 400
    written: list[str] = []

    async def condense(texts: dict[str, str], max_chars: int) -> dict[str, str]:
        written.extend(texts)
        return {url: "A short write-up." for url in texts}

    async def failing(texts: dict[str, str], max_chars: int) -> dict[str, str]:
        raise RuntimeError("no key")

    pages = {"https://news.example/long": long_text, "https://news.example/short": "Short."}
    try:
        articles.use_condenser(condense)
        found = asyncio.run(articles._condensed(pages, 200))
        assert found == {
            "https://news.example/long": "A short write-up.",
            "https://news.example/short": "Short.",
        }
        assert written == ["https://news.example/long"], "a short page is given as it is"
        articles.use_condenser(failing)
        cut = asyncio.run(articles._condensed(pages, 200))
        assert cut["https://news.example/long"].endswith("[…the rest of the article is left out]")
    finally:
        articles.use_condenser(None)


def test_the_stocks_that_matter_most_are_read_first_and_more_deeply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rounds = _reader_that_fails(monkeypatch, set())
    likeliest = [
        _labeled("t1", 0, "positive"),
        _labeled("t2", 1, "positive"),
        _labeled("t3", 2, "negative"),
        _labeled("t4", 3, "positive"),
        _labeled("t5", 4, "positive"),
    ]
    others = [[_labeled(f"o{n}a", 0, None), _labeled(f"o{n}b", 1, None)] for n in range(4)]

    read = asyncio.run(
        articles.with_article_texts(
            [likeliest, *others], 1, 100, total=6, first_groups=1, first_each=4
        )
    )

    # The likeliest pick's four (its bad story among them) come first; the rest get one
    # each as far as the total allows.
    assert rounds == [["t1", "t2", "t3", "t4", "o0a", "o1a"]]
    assert [h.headline for h in read[0] if h.text] == ["t1", "t2", "t3", "t4"]
    assert [h.text for h in read[3]] == [None, None]


@pytest.mark.asyncio
async def test_a_page_that_unpacks_to_far_more_is_given_up_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A few hundred kilobytes can unpack to hundreds of megabytes; reading stops at the
    limit on a page instead of unpacking it all first."""

    async def public(url: str) -> bool:
        return True

    packed = gzip.compress(b"<p>" + b"a" * 100_000_000)
    monkeypatch.setattr(articles, "_public", public)
    headers = {"content-type": "text/html", "content-encoding": "gzip"}
    transport = httpx2.MockTransport(
        lambda request: httpx2.Response(200, headers=headers, stream=httpx2.ByteStream(packed))
    )
    tracemalloc.start()
    try:
        async with httpx2.AsyncClient(transport=transport) as client:
            assert await articles._page(client, "https://example.com/story") is None
        assert tracemalloc.get_traced_memory()[1] < 5 * articles.MAX_PAGE_BYTES
    finally:
        tracemalloc.stop()
