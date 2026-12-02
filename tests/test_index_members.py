"""Tests for the S&P 500's and Nasdaq-100's companies, read from IVV's and QQQM's N-PORT
filings with the SEC, and stored by the screener refresh so a screen needs no live SEC
request. EDGAR's answers are recorded in ``tests/fixtures/sec`` (the filings trimmed to a
few holdings); no test reaches sec.gov."""

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from app.core.cache import configure_cache
from app.data import fund_filings, index_members
from app.data.fetcher import DataFetchError
from app.data.index_members import IndexMembers
from app.data.universe import Listing
from app.db.screener import replace_index_members, stored_index_members
from app.db.session import get_sessionmaker
from app.jobs import screener as job

FIXTURES = Path(__file__).parent / "fixtures" / "sec"
REAL_CLIENT = httpx2.AsyncClient

EDGAR_COUNTS: frozenset[str] = frozenset(
    {"10", "20", "30", "40", "50", "60", "70", "80", "90", "100", "500"}
)
"""The page sizes EDGAR's company browser accepts; any other is answered with 400, as
``count=5`` was in November 2026, which broke the S&P 500 screen."""

# The SEC's listings of the companies the recorded filings hold, as EDGAR names them.
LISTINGS = [
    Listing(symbol="AAPL", cik=320193, name="Apple Inc.", exchange="Nasdaq"),
    Listing(symbol="GOOGL", cik=1652044, name="Alphabet Inc.", exchange="Nasdaq"),
    Listing(symbol="GOOG", cik=1652044, name="Alphabet Inc.", exchange="Nasdaq"),
    Listing(symbol="BRK-B", cik=1067983, name="BERKSHIRE HATHAWAY INC", exchange="NYSE"),
    Listing(symbol="DHI", cik=882184, name="HORTON D R INC /DE/", exchange="NYSE"),
    Listing(symbol="GE", cik=40545, name="GENERAL ELECTRIC CO", exchange="NYSE"),
    Listing(symbol="USB", cik=36104, name="US BANCORP \\DE\\", exchange="NYSE"),
    Listing(symbol="MSFT", cik=789019, name="MICROSOFT CORP", exchange="Nasdaq"),
    Listing(symbol="XOM", cik=34088, name="EXXON MOBIL CORP", exchange="NYSE"),
]


def _edgar(request: httpx2.Request) -> httpx2.Response:
    """Answer as EDGAR does, from the recorded responses."""
    url = urlsplit(str(request.url))
    if url.path == "/files/company_tickers_mf.json":
        return httpx2.Response(200, content=(FIXTURES / "company_tickers_mf.json").read_bytes())
    if url.path == "/cgi-bin/browse-edgar":
        query = parse_qs(url.query)
        if query.get("count", ["40"])[0] not in EDGAR_COUNTS:
            return httpx2.Response(400, text="Invalid count")
        series = query["CIK"][0]
        return httpx2.Response(200, content=(FIXTURES / f"feed_{series}.xml").read_bytes())
    if url.path.endswith("/primary_doc.xml"):
        series = {"1100663": "S000004310", "1378872": "S000069448"}[url.path.split("/")[4]]
        return httpx2.Response(200, content=(FIXTURES / f"nport_{series}.xml").read_bytes())
    return httpx2.Response(404)


@pytest.fixture(autouse=True)
def recorded_edgar(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """EDGAR answers from the recordings, with nothing cached or remembered."""
    configure_cache(None)
    fund_filings.clear_memory()
    index_members._members_cache.clear()
    monkeypatch.setattr(
        fund_filings,
        "edgar_client",
        lambda: REAL_CLIENT(transport=httpx2.MockTransport(_edgar)),
    )
    yield
    fund_filings.clear_memory()
    index_members._members_cache.clear()


@pytest.mark.asyncio
async def test_the_feed_of_a_funds_filings_is_asked_for_a_page_size_edgar_accepts() -> None:
    filing = await fund_filings.fetch_fund_filing("IVV")

    assert filing.series_id == "S000004310"
    assert filing.as_of == date(2026, 9, 30)
    assert len(filing.stocks) == 8  # Alphabet's two classes are two holdings.


@pytest.mark.asyncio
async def test_the_sp500s_companies_are_matched_to_the_secs_listings() -> None:
    """Names written differently match (DR Horton, US Bancorp's state), a renamed company
    is found (GE Aerospace), Alphabet's two classes count twice, and a company no longer
    listed (Kenvue, taken over) is left out."""
    members = await index_members.index_members("sp500", LISTINGS)

    assert members.classes == {
        320193: 1,
        1652044: 2,
        1067983: 1,
        882184: 1,
        40545: 1,
        36104: 1,
    }
    assert members.as_of == date(2026, 9, 30)
    assert {listing.symbol for listing in members.listings} == {
        "AAPL", "GOOGL", "GOOG", "BRK-B", "DHI", "GE", "USB",
    }  # fmt: skip


@pytest.mark.asyncio
async def test_the_nasdaq_100s_companies_are_matched_to_the_secs_listings() -> None:
    members = await index_members.index_members("nasdaq100", LISTINGS)

    assert members.classes == {320193: 1, 1652044: 2, 789019: 1}
    assert members.as_of == date(2026, 8, 31)


@pytest.mark.asyncio
async def test_the_screener_refresh_stores_each_indexs_companies() -> None:
    await job._refresh_index_members(LISTINGS)

    async with get_sessionmaker()() as session:
        sp500 = await stored_index_members(session, "sp500")
        nasdaq100 = await stored_index_members(session, "nasdaq100")
    assert sp500[1652044] == 2 and len(sp500) == 6
    assert nasdaq100 == {320193: 1, 1652044: 2, 789019: 1}


@pytest.mark.asyncio
async def test_an_unreadable_filing_keeps_the_stored_companies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with get_sessionmaker()() as session:
        await replace_index_members(session, "sp500", {320193: 1}, date(2026, 6, 30))

    async def down(index: str, listings: list[Listing]) -> IndexMembers:
        raise DataFetchError("The SEC is down.")

    monkeypatch.setattr(job, "index_members", down)
    await job._refresh_index_members(LISTINGS)

    async with get_sessionmaker()() as session:
        assert await stored_index_members(session, "sp500") == {320193: 1}
