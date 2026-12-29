"""Storage of the screened universe, its fundamentals and refresh runs, and screening."""

import math
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import ColumnElement, and_, case, delete, event, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.stats.share_classes import main_class_first
from app.core.text import tidy_name
from app.core.credentials import current_provider_keys
from app.core.redact import redact
from app.data.index_members import Index, cached_index_members
from app.data.universe import Listing
from app.db.nightly import latest_success, shown_session
from app.db.tables import (
    ScreenedStockColumns,
    ScreenerCompanyRecord,
    ScreenerFundamentalsRecord,
    ScreenerIndexMemberRecord,
    ScreenerListingRecord,
    ScreenerRunRecord,
    ScreenerStockRecord,
    UserScreenerStockRecord,
    as_utc,
)
from app.models.fundamentals import Financials
from app.models.screener import (
    BROAD_MARKET_COUNT,
    LARGE_CAP_COUNT,
    LIQUID_DOLLAR_VOLUME,
    PeerGroupKind,
    RankedStock,
    ScreenedStock,
    ScreenField,
    ScreenRequest,
    ScreenResponse,
    SearchMatch,
    UniverseStatus,
)

RUNNING, SUCCEEDED, FAILED = "running", "succeeded", "failed"
"""States of a refresh run."""

MIN_PEERS: int = 10
"""Fewest other stocks an industry or sector needs to serve as a stock's peer group."""


def _column(
    field: ScreenField, table: type[ScreenedStockColumns] = ScreenerStockRecord
) -> InstrumentedAttribute[Any]:
    """The column of ``table`` holding ``field``."""
    column: InstrumentedAttribute[Any] = getattr(table, field)
    return column


@dataclass(frozen=True)
class Universe:
    """A screened universe a screen reads: the shared one, or a user's own."""

    table: type[ScreenedStockColumns]
    rows: ColumnElement[bool]
    """Selects the universe's rows in ``table``."""
    refreshed_at: datetime | None
    prices_as_of: date | None
    own: bool
    """Whether it is the user's own, built nightly from their keys."""
    loaded: dict[str, list[ScreenedStock]] = field(
        default_factory=dict, compare=False, repr=False, hash=False
    )
    """Rows already read through this universe, by what was read, so one request that
    needs them several times (a review's candidates, its holdings, and its first pass)
    reads them from the database once. A universe lives for one request or job step."""


REMEMBERED_UNIVERSES: str = "pyqxel.universes"
"""Where :func:`remembered_universe` keeps a session's universes, in ``session.info``."""


@event.listens_for(Session, "after_commit")
def _forget_universes(session: Session) -> None:
    """Forget the universes a session remembered once it commits, since what it wrote may
    have changed them."""
    session.info.pop(REMEMBERED_UNIVERSES, None)


def remembered_universe(session: AsyncSession, key: str) -> tuple[bool, Universe | None]:
    """Whether ``session`` already worked out the universe for ``key`` since its last
    commit, and that universe, so one request reuses one universe and the rows it read."""
    found: dict[str, Universe | None] = session.info.get(REMEMBERED_UNIVERSES, {})
    return (key in found, found.get(key))


def remember_universe(session: AsyncSession, key: str, universe: Universe | None) -> None:
    """Keep ``universe`` as ``key``'s for ``session`` until it commits."""
    session.info.setdefault(REMEMBERED_UNIVERSES, {})[key] = universe


async def user_universe(session: AsyncSession, user_id: str) -> Universe | None:
    """``user_id``'s own universe, if a nightly refresh of theirs has succeeded."""
    run = await latest_success(session, user_id)
    if run is None:
        return None
    return Universe(
        table=UserScreenerStockRecord,
        rows=UserScreenerStockRecord.user_id == user_id,
        refreshed_at=None if run.finished_at is None else as_utc(run.finished_at),
        prices_as_of=shown_session(run.prices_as_of),
        own=True,
    )


async def shared_universe(session: AsyncSession) -> Universe:
    """The universe every account may see, as the last full refresh built it."""
    succeeded = await _latest_run(session, SUCCEEDED, with_universe=True)
    return Universe(
        table=ScreenerStockRecord,
        rows=true(),
        refreshed_at=(
            None
            if succeeded is None or succeeded.finished_at is None
            else as_utc(succeeded.finished_at)
        ),
        prices_as_of=None if succeeded is None else shown_session(succeeded.prices_as_of),
        own=False,
    )


async def replace_listings(
    session: AsyncSession, listings: Iterable[Listing], shares: dict[str, float]
) -> int:
    """Replace the stored SEC listings, with the shares of each listing in ``shares``."""
    rows = [
        ScreenerListingRecord(
            symbol=listing.symbol,
            cik=listing.cik,
            name=listing.name,
            exchange=listing.exchange,
            shares_outstanding=shares.get(listing.symbol),
        )
        for listing in listings
    ]
    await session.execute(delete(ScreenerListingRecord))
    session.add_all(rows)
    await session.commit()
    return len(rows)


async def load_listings(
    session: AsyncSession, symbols: Iterable[str] | None = None
) -> list[tuple[Listing, float | None]]:
    """The stored SEC listings, each with its shares outstanding when known; only those
    of ``symbols`` when given, so a question about a few tickers reads a few rows."""
    query = select(ScreenerListingRecord).order_by(ScreenerListingRecord.symbol)
    if symbols is not None:
        query = query.where(ScreenerListingRecord.symbol.in_(list(symbols)))
    records = await session.scalars(query)
    return [
        (
            # Listings stored before names were tidied are tidied as they are read.
            Listing(symbol=r.symbol, cik=r.cik, name=tidy_name(r.name), exchange=r.exchange),
            r.shares_outstanding,
        )
        for r in records
    ]


async def replace_universe(session: AsyncSession, stocks: Iterable[ScreenedStock]) -> int:
    """Replace the screened universe with ``stocks`` in one transaction; return the count."""
    rows = [ScreenerStockRecord(**stock.model_dump()) for stock in stocks]
    await session.execute(delete(ScreenerStockRecord))
    session.add_all(rows)
    await session.commit()
    return len(rows)


async def save_fundamentals(
    session: AsyncSession, financials: Iterable[Financials], refreshed_at: datetime
) -> int:
    """Store each company's financials, replacing any stored earlier; return the count."""
    rows = [
        ScreenerFundamentalsRecord(
            cik=item.cik,
            refreshed_at=refreshed_at,
            latest_period_end=item.latest_period_end,
            financials=item.model_dump(mode="json"),
        )
        for item in financials
    ]
    if rows:
        ciks = [row.cik for row in rows]
        await session.execute(
            delete(ScreenerFundamentalsRecord).where(ScreenerFundamentalsRecord.cik.in_(ciks))
        )
        session.add_all(rows)
    await session.commit()
    return len(rows)


async def load_fundamentals(session: AsyncSession, ciks: Iterable[int]) -> dict[int, Financials]:
    """The stored financials of each of ``ciks`` that has them."""
    wanted = list(set(ciks))
    found: dict[int, Financials] = {}
    # Chunked, since databases limit how many values one IN clause may hold.
    for first in range(0, len(wanted), 500):
        records = await session.scalars(
            select(ScreenerFundamentalsRecord).where(
                ScreenerFundamentalsRecord.cik.in_(wanted[first : first + 500])
            )
        )
        for record in records:
            found[record.cik] = Financials.model_validate(record.financials)
    return found


async def fundamentals_status(
    session: AsyncSession, ciks: Iterable[int]
) -> dict[int, tuple[date | None, str | None]]:
    """The latest period end and accounting standard of each of ``ciks`` with stored
    financials: what deciding which companies to fetch needs, without reading every
    company's whole financials, tens of megabytes in all."""
    table = ScreenerFundamentalsRecord
    wanted = list(set(ciks))
    found: dict[int, tuple[date | None, str | None]] = {}
    for first in range(0, len(wanted), 500):
        rows = await session.execute(
            select(
                table.cik,
                table.latest_period_end,
                table.financials["accounting_standard"].as_string(),
            ).where(table.cik.in_(wanted[first : first + 500]))
        )
        for cik, period_end, standard in rows:
            found[cik] = (period_end, standard)
    return found


async def foreign_companies(session: AsyncSession, ciks: Iterable[int] | None = None) -> set[int]:
    """The CIKs of foreign companies among those with stored financials (only ``ciks``
    when given): each that files as a foreign private issuer (20-F or 40-F), or reports
    in a currency other than the dollar. Only those two fields are read, not every
    company's whole financials."""
    query = select(
        ScreenerFundamentalsRecord.cik,
        ScreenerFundamentalsRecord.financials["currency"].as_string(),
        ScreenerFundamentalsRecord.financials["foreign_issuer"].as_string(),
    )
    if ciks is not None:
        query = query.where(ScreenerFundamentalsRecord.cik.in_(list(ciks)))
    rows = await session.execute(query)
    return {cik for cik, currency, foreign in rows if _is_foreign(currency, foreign)}


def _is_foreign(currency: str | None, foreign_issuer: object) -> bool:
    """Whether stored financials are a foreign company's."""
    # Postgres reads a stored true as "true", SQLite as 1.
    return bool(currency and currency != "USD") or str(foreign_issuer).lower() in ("true", "1")


async def reporting_currencies(session: AsyncSession, symbols: Iterable[str]) -> dict[str, str]:
    """The currency each of ``symbols``' companies reports in, for the foreign ones alone,
    as :func:`foreign_companies` tells them (one filing a 20-F may still report in
    dollars). Only the few fields it needs are read."""
    wanted = sorted(set(symbols))
    found: dict[str, str] = {}
    # Databases limit how many values one IN clause may hold.
    for start in range(0, len(wanted), 500):
        rows = await session.execute(
            select(
                ScreenerListingRecord.symbol,
                ScreenerFundamentalsRecord.financials["currency"].as_string(),
                ScreenerFundamentalsRecord.financials["foreign_issuer"].as_string(),
            )
            .join(
                ScreenerFundamentalsRecord,
                ScreenerFundamentalsRecord.cik == ScreenerListingRecord.cik,
            )
            .where(ScreenerListingRecord.symbol.in_(wanted[start : start + 500]))
        )
        found.update(
            {
                symbol: currency or "USD"
                for symbol, currency, foreign in rows
                if _is_foreign(currency, foreign)
            }
        )
    return found


async def save_companies(
    session: AsyncSession, codes: dict[int, tuple[int | None, str | None]], fetched_at: datetime
) -> None:
    """Store each company's SEC industry code and title, replacing any stored earlier."""
    for cik, (sic, description) in codes.items():
        record = await session.get(ScreenerCompanyRecord, cik)
        if record is None:
            record = ScreenerCompanyRecord(cik=cik)
            session.add(record)
        record.sic = sic
        record.sic_description = description[:160] if description else None
        record.fetched_at = fetched_at
    await session.commit()


async def load_companies(
    session: AsyncSession, ciks: Iterable[int]
) -> dict[int, tuple[int | None, str | None, datetime]]:
    """Each stored company's SEC industry code, its title, and when it was read."""
    wanted = sorted(set(ciks))
    found: dict[int, tuple[int | None, str | None, datetime]] = {}
    # Databases limit how many values one IN clause may hold.
    for start in range(0, len(wanted), 500):
        records = await session.scalars(
            select(ScreenerCompanyRecord).where(
                ScreenerCompanyRecord.cik.in_(wanted[start : start + 500])
            )
        )
        found.update({r.cik: (r.sic, r.sic_description, as_utc(r.fetched_at)) for r in records})
    return found


async def fundamentals_refreshed_at(session: AsyncSession) -> datetime | None:
    """When the stored fundamentals were last refreshed in bulk, if ever."""
    latest = await session.scalar(
        select(func.max(ScreenerRunRecord.started_at)).where(
            ScreenerRunRecord.fundamentals_refreshed.is_(True),
            ScreenerRunRecord.status == SUCCEEDED,
        )
    )
    return None if latest is None else as_utc(latest)


async def previous_share_counts(session: AsyncSession) -> dict[str, float]:
    """Shares outstanding implied by the stored universe's market caps from the provider."""
    rows = await session.execute(
        select(
            ScreenerStockRecord.symbol, ScreenerStockRecord.market_cap, ScreenerStockRecord.price
        ).where(ScreenerStockRecord.market_cap_source == "provider")
    )
    return {symbol: cap / price for symbol, cap, price in rows if cap and price > 0}


async def start_run(session: AsyncSession) -> str:
    """Record a refresh as started; return its ID."""
    run_id = str(uuid4())
    session.add(ScreenerRunRecord(id=run_id, started_at=datetime.now(timezone.utc), status=RUNNING))
    await session.commit()
    return run_id


async def finish_run(
    session: AsyncSession,
    run_id: str,
    *,
    error: str | None = None,
    stocks: int | None = None,
    prices_as_of: date | None = None,
    fundamentals_refreshed: bool = False,
    factor_data_end: date | None = None,
    licensed: bool = False,
) -> None:
    """Record a refresh as finished: failed with ``error``, or succeeded with its results,
    and whether it used licensed market data alone."""
    run = await session.get(ScreenerRunRecord, run_id)
    if run is None:
        return
    run.finished_at = datetime.now(timezone.utc)
    run.status = FAILED if error else SUCCEEDED
    # An error can quote a request's address, and some providers take the key in it.
    run.error = redact(error) if error else error
    run.stocks = stocks
    run.prices_as_of = prices_as_of
    run.fundamentals_refreshed = fundamentals_refreshed
    run.factor_data_end = factor_data_end
    run.licensed = licensed
    await session.commit()


async def _latest_run(
    session: AsyncSession, status: str | None = None, with_universe: bool = False
) -> ScreenerRunRecord | None:
    """The most recently started refresh, optionally only one in ``status``, and only one
    that built the shared universe rather than just the SEC first stage."""
    query = select(ScreenerRunRecord)
    if status is not None:
        query = query.where(ScreenerRunRecord.status == status)
    if with_universe:
        query = query.where(ScreenerRunRecord.stocks.is_not(None))
    run: ScreenerRunRecord | None = await session.scalar(
        query.order_by(ScreenerRunRecord.started_at.desc()).limit(1)
    )
    return run


async def universe_is_licensed(session: AsyncSession) -> bool:
    """Whether the stored universe was built from licensed market data alone, and so may be
    shown to every account; ``False`` when it has never been built."""
    succeeded = await _latest_run(session, SUCCEEDED, with_universe=True)
    return succeeded is not None and succeeded.licensed


async def shows_universe(session: AsyncSession) -> bool:
    """Whether the stored shared universe may be shown: to every account when it was built
    from licensed data, as every refresh since yfinance was removed is, and to no one
    otherwise."""
    return await universe_is_licensed(session)


async def universe_status(
    session: AsyncSession, universe: Universe | None = None
) -> UniverseStatus:
    """The size of ``universe`` (the shared one by default) and what refreshed it."""
    universe = universe or await shared_universe(session)
    table = universe.table
    sector: InstrumentedAttribute[Any] = getattr(table, "sector")
    stocks = await session.scalar(select(func.count()).select_from(table).where(universe.rows))
    latest = await _latest_run(session)
    fundamentals = await fundamentals_refreshed_at(session)
    succeeded = None if universe.own else await _latest_run(session, SUCCEEDED, with_universe=True)
    sectors = await session.scalars(
        select(sector).where(universe.rows, sector.is_not(None)).distinct().order_by(sector)
    )
    return UniverseStatus(
        stocks=stocks or 0,
        refreshed_at=universe.refreshed_at,
        prices_as_of=universe.prices_as_of,
        fundamentals_refreshed_at=fundamentals,
        factor_data_end=None if succeeded is None else succeeded.factor_data_end,
        last_error=(
            None if universe.own or latest is None or latest.status != FAILED else latest.error
        ),
        sectors=[name for name in sectors if name is not None],
        own=universe.own,
    )


async def universe_listings(session: AsyncSession, universe: Universe) -> list[Listing]:
    """The companies' listings in ``universe``, to match an index's holdings against when
    the SEC's listings have not been stored."""
    table = universe.table
    rows = await session.execute(
        select(
            getattr(table, "symbol"),
            getattr(table, "cik"),
            getattr(table, "name"),
            getattr(table, "exchange"),
        ).where(universe.rows, getattr(table, "cik").is_not(None))
    )
    return [
        Listing(symbol=symbol, cik=cik, name=name, exchange=exchange)
        for symbol, cik, name, exchange in rows
    ]


async def replace_index_members(
    session: AsyncSession, index: Index, classes: Mapping[int, int], as_of: date
) -> None:
    """Replace the stored companies of ``index``: CIK -> share classes the fund holds."""
    await session.execute(
        delete(ScreenerIndexMemberRecord).where(ScreenerIndexMemberRecord.index_name == index)
    )
    session.add_all(
        ScreenerIndexMemberRecord(index_name=index, cik=cik, classes=count, as_of=as_of)
        for cik, count in classes.items()
    )
    await session.commit()


async def stored_index_members(session: AsyncSession, index: Index) -> dict[int, int]:
    """The stored companies of ``index`` (CIK -> share classes held); empty before the
    screener refresh has read the index's fund filing."""
    rows = await session.execute(
        select(ScreenerIndexMemberRecord.cik, ScreenerIndexMemberRecord.classes).where(
            ScreenerIndexMemberRecord.index_name == index
        )
    )
    return {cik: classes for cik, classes in rows}


async def index_classes(
    session: AsyncSession, index: Index, universe: Universe | None = None
) -> dict[int, int]:
    """The companies of ``index`` (CIK -> share classes held): those the screener refresh
    stored, else read from the fund's SEC filing now and matched to the stored SEC
    listings, or to ``universe``'s when none are stored.

    Raises:
        DataFetchError: If none are stored and the fund's filing cannot be read.
    """
    stored = await stored_index_members(session, index)
    if stored:
        return stored
    listings = [listing for listing, _ in await load_listings(session)]
    if not listings and universe is not None:
        listings = await universe_listings(session, universe)
    return (await cached_index_members(index, listings)).classes


async def index_symbols(
    session: AsyncSession, universe: Universe, classes: Mapping[int, int]
) -> set[str]:
    """The symbols in ``universe`` of the companies an index holds, ``classes`` giving
    how many of each company's share classes it holds (CIK -> count): those most traded,
    so Alphabet's two classes are kept and a company's notes or preferreds are not."""
    table = universe.table
    cik: InstrumentedAttribute[Any] = getattr(table, "cik")
    rows = await session.execute(
        select(getattr(table, "symbol"), cik, getattr(table, "avg_dollar_volume")).where(
            universe.rows, cik.in_(list(classes))
        )
    )
    by_company: dict[int, list[tuple[float, str]]] = {}
    for symbol, company, volume in rows:
        by_company.setdefault(company, []).append((-(volume or 0.0), symbol))
    return {
        symbol
        for company, listed in by_company.items()
        for _, symbol in sorted(listed)[: classes.get(company, 1)]
    }


async def screen(
    session: AsyncSession,
    request: ScreenRequest,
    universe: Universe | None = None,
    index_classes: Mapping[int, int] | None = None,
    skips: Callable[[str], bool] | None = None,
) -> ScreenResponse:
    """Return the page of stocks in ``universe`` (the shared one by default) matching
    ``request``, in its sort order. A screen of the S&P 500 needs ``index_classes``, the
    share classes of each company in it (CIK -> count). ``skips``, given a security's
    name, leaves out those it is true for before the results are ranked and paged; it
    reads every match's name, so pass it only for screens with few matches, such as ETFs'.

    Results are counted, ranked, and paged by company, so a page of 50 holds 50
    companies, with the matching share classes of each together under one rank."""
    universe = universe or await shared_universe(session)
    table = universe.table

    def column(field: str) -> InstrumentedAttribute[Any]:
        found: InstrumentedAttribute[Any] = getattr(table, field)
        return found

    query = select(table).where(universe.rows)
    if request.universe == "sp500":
        symbols = await index_symbols(session, universe, index_classes or {})
        query = query.where(column("symbol").in_(sorted(symbols)))
    elif request.universe == "nasdaq":
        query = query.where(column("exchange") == "Nasdaq")
    elif request.universe == "large_cap":
        query = query.where(column("market_cap_rank") <= LARGE_CAP_COUNT)
    elif request.universe == "broad_market":
        query = query.where(column("market_cap_rank") <= BROAD_MARKET_COUNT)
    elif request.universe == "liquid":
        query = query.where(column("avg_dollar_volume") >= LIQUID_DOLLAR_VOLUME)
    if request.asset_types:
        query = query.where(column("asset_type").in_(request.asset_types))
    if request.symbols:
        query = query.where(
            column("symbol").in_(sorted({symbol.strip().upper() for symbol in request.symbols}))
        )
    if request.sectors:
        query = query.where(column("sector").in_(request.sectors))
    if request.industries:
        query = query.where(column("industry").in_(request.industries))
    for condition in request.filters:
        field = _column(condition.field, table)
        query = query.where(field.is_not(None))
        minimum = condition.min
        if condition.field == "pe_ratio" and minimum is None:
            # A P/E bound means a profitable company; screening for losses takes a negative min.
            minimum = 0.0
        if minimum is not None:
            query = query.where(field >= minimum)
        if condition.max is not None:
            query = query.where(field <= condition.max)

    order = _column(request.sort.field, table)
    # A negative P/E is a loss, not a bargain: losses follow every profitable company.
    pe = column("pe_ratio")
    losses_last = case((pe.is_(None), 2), (pe < 0, 1), else_=0)
    matches = await session.execute(
        query.with_only_columns(
            column("symbol"),
            column("cik"),
            column("avg_dollar_volume"),
            *([column("name")] if skips is not None else []),
        ).order_by(
            *([losses_last] if request.sort.field == "pe_ratio" else []),
            (order.desc() if request.sort.descending else order.asc()).nulls_last(),
            column("symbol"),
        )
    )
    # A company's share classes, such as Alphabet's GOOGL and GOOG, are one result: the
    # company takes the place of its first class in the order, and its classes are listed
    # there together, sharing its rank, the most traded first, as the one that stands for
    # the company (app.stats.share_classes).
    companies: dict[int | str, list[str]] = {}
    volumes: dict[str, float] = {}
    for symbol, cik, volume, *name in matches:
        if skips is not None and skips(name[0] or ""):
            continue
        companies.setdefault(symbol if cik is None else cik, []).append(symbol)
        volumes[symbol] = volume or 0.0
    page = [
        main_class_first(classes, volumes)
        for classes in list(companies.values())[request.offset : request.offset + request.limit]
    ]
    wanted = [symbol for classes in page for symbol in classes]
    found = {
        getattr(record, "symbol"): record
        for record in await session.scalars(
            select(table).where(universe.rows, column("symbol").in_(wanted))
        )
    }
    items = [
        RankedStock(
            **ScreenedStock.model_validate(found[symbol], from_attributes=True).model_dump(),
            rank=request.offset + position + 1,
        )
        for position, classes in enumerate(page)
        for symbol in classes
        if symbol in found
    ]
    return ScreenResponse(
        items=items,
        total=len(companies),
        limit=request.limit,
        offset=request.offset,
        refreshed_at=universe.refreshed_at,
        own=universe.own,
    )


def _sort_value(value: float | None) -> float | None:
    """A figure as the database orders and compares it: NaN above every number."""
    if value is None:
        return None
    return math.inf if value != value else value


def _matches(row: Mapping[str, Any], request: ScreenRequest) -> bool:
    """Whether ``row`` passes ``request``'s filters, as :func:`screen` applies them."""
    for condition in request.filters:
        value = _sort_value(row[condition.field])
        if value is None:
            return False
        minimum = condition.min
        if condition.field == "pe_ratio" and minimum is None:
            minimum = 0.0
        if minimum is not None and not value >= minimum:
            return False
        if condition.max is not None and not value <= condition.max:
            return False
    return True


def _order(row: Mapping[str, Any], request: ScreenRequest) -> tuple[Any, ...]:
    """Where ``row`` falls in ``request``'s order, as :func:`screen` sorts: losses after
    every profitable company on a P/E sort, figures missing last, then by symbol."""
    value = _sort_value(row[request.sort.field])
    losses: tuple[int, ...] = ()
    if request.sort.field == "pe_ratio":
        pe = _sort_value(row["pe_ratio"])
        losses = (2 if pe is None else 1 if pe < 0 else 0,)
    if value is None:
        return (*losses, 1, 0.0, row["symbol"])
    return (*losses, 0, -value if request.sort.descending else value, row["symbol"])


async def screen_leaders(
    session: AsyncSession,
    universe: Universe,
    screens: Sequence[tuple[ScreenRequest, Callable[[str], bool] | None]],
) -> list[list[RankedStock]]:
    """The items :func:`screen` would give for each of ``screens`` (a request over the
    whole universe, of kinds of security, with bounds and a sort, and its ``skips``),
    from two reads in place of two for each: the figures they filter and sort on for every
    security of those kinds (names for ETFs alone, the only ones skipped by name), then
    the rows of every security any of them lists.

    Raises:
        ValueError: For a request that narrows the universe some other way, which
            :func:`screen` alone handles.
    """
    for request, _ in screens:
        if request.universe != "all" or request.symbols or request.sectors or request.industries:
            raise ValueError("screen_leaders takes screens of the whole universe alone.")
    table = universe.table

    def column(name: str) -> InstrumentedAttribute[Any]:
        found: InstrumentedAttribute[Any] = getattr(table, name)
        return found

    kinds = sorted({kind for request, _ in screens for kind in request.asset_types})
    fields = sorted(
        {request.sort.field for request, _ in screens}
        | {condition.field for request, _ in screens for condition in request.filters}
        | {"pe_ratio"}
    )
    kind = column("asset_type")
    query = select(
        column("symbol"),
        column("cik"),
        kind,
        column("avg_dollar_volume").label("_volume"),
        case((kind == "etf", column("name")), else_=None).label("_name"),
        *(column(name) for name in fields),
    ).where(universe.rows)
    if kinds and all(request.asset_types for request, _ in screens):
        query = query.where(kind.in_(kinds))
    rows = [dict(row._mapping) for row in await session.execute(query)]
    pages: list[list[tuple[int, list[str]]]] = []
    for request, skips in screens:
        chosen = sorted(
            (
                row
                for row in rows
                if (not request.asset_types or row["asset_type"] in request.asset_types)
                and _matches(row, request)
            ),
            key=lambda row: _order(row, request),
        )
        companies: dict[int | str, list[str]] = {}
        volumes: dict[str, float] = {}
        for row in chosen:
            if skips is not None and skips(row["_name"] or ""):
                continue
            symbol = row["symbol"]
            companies.setdefault(symbol if row["cik"] is None else row["cik"], []).append(symbol)
            volumes[symbol] = row["_volume"] or 0.0
        pages.append(
            [
                (request.offset + position + 1, main_class_first(classes, volumes))
                for position, classes in enumerate(
                    list(companies.values())[request.offset : request.offset + request.limit]
                )
            ]
        )
    wanted = sorted({symbol for page in pages for _, classes in page for symbol in classes})
    found = (
        {
            stock.symbol: stock
            for stock in (
                ScreenedStock.model_validate(record, from_attributes=True)
                for record in await session.scalars(
                    select(table).where(universe.rows, column("symbol").in_(wanted))
                )
            )
        }
        if wanted
        else {}
    )
    return [
        [
            RankedStock(**found[symbol].model_dump(), rank=rank)
            for rank, classes in page
            for symbol in classes
            if symbol in found
        ]
        for page in pages
    ]


async def universe_stocks(
    session: AsyncSession, universe: Universe, symbols: Iterable[str]
) -> dict[str, ScreenedStock]:
    """The stocks of ``universe`` among ``symbols``, by symbol; those it does not hold are
    left out."""
    wanted = sorted({symbol.strip().upper() for symbol in symbols})
    if not wanted:
        return {}
    table = universe.table
    symbol: InstrumentedAttribute[Any] = getattr(table, "symbol")
    records = await session.scalars(select(table).where(universe.rows, symbol.in_(wanted)))
    stocks = [ScreenedStock.model_validate(record, from_attributes=True) for record in records]
    return {stock.symbol: stock for stock in stocks}


async def company_classes(
    session: AsyncSession, universe: Universe, ciks: Iterable[int]
) -> list[ScreenedStock]:
    """Every share class ``universe`` holds of the companies with ``ciks``, the SEC's
    registrant numbers, so the class that stands for each company can be chosen."""
    wanted = sorted(set(ciks))
    if not wanted:
        return []
    table = universe.table
    cik: InstrumentedAttribute[Any] = getattr(table, "cik")
    records = await session.scalars(select(table).where(universe.rows, cik.in_(wanted)))
    return [ScreenedStock.model_validate(record, from_attributes=True) for record in records]


async def universe_companies(session: AsyncSession, universe: Universe) -> list[ScreenedStock]:
    """Every company's stock in ``universe``, ETFs left out: what a sector's figures are
    summarized from. Read once per universe, or taken from its securities when those
    were read already."""
    if "companies" not in universe.loaded:
        if "securities" in universe.loaded:
            universe.loaded["companies"] = [
                stock for stock in universe.loaded["securities"] if stock.asset_type == "stock"
            ]
        else:
            table = universe.table
            kind: InstrumentedAttribute[Any] = getattr(table, "asset_type")
            records = await session.scalars(select(table).where(universe.rows, kind == "stock"))
            universe.loaded["companies"] = [
                ScreenedStock.model_validate(record, from_attributes=True) for record in records
            ]
    return list(universe.loaded["companies"])


SECURITIES_TTL_SECONDS: float = 30 * 60
"""How long a universe's every security, once read, is kept in this server's memory for the
next request that reads them all (the first pass's estimate, asked each time the picks
form opens), so a few megabytes are not read from the database again each time. It is
kept only while the universe is not refreshed, which its key names."""

_securities_memory: OrderedDict[tuple[object, ...], tuple[float, list[ScreenedStock]]] = (
    OrderedDict()
)

SECURITIES_KEPT: int = 2
"""Most universes kept in :data:`_securities_memory` at once."""


def clear_securities_memory() -> None:
    """Forget the universes' securities kept in memory."""
    _securities_memory.clear()


async def universe_securities(session: AsyncSession, universe: Universe) -> list[ScreenedStock]:
    """Every security ``universe`` holds, stocks and ETFs: what a first pass over the whole
    screener reads. Read once per universe, and kept for :data:`SECURITIES_TTL_SECONDS`
    while it is not refreshed (a user's own for that user alone)."""
    if "securities" not in universe.loaded:
        owner = current_provider_keys().user_id if universe.own else None
        key: tuple[object, ...] | None = (
            None
            if universe.refreshed_at is None or (universe.own and owner is None)
            else (universe.table.__name__, universe.own, owner, universe.refreshed_at)
        )
        kept = _securities_memory.get(key) if key is not None else None
        if key is not None and kept and time.monotonic() - kept[0] < SECURITIES_TTL_SECONDS:
            _securities_memory.move_to_end(key)
            universe.loaded["securities"] = kept[1]
        else:
            records = await session.scalars(select(universe.table).where(universe.rows))
            universe.loaded["securities"] = [
                ScreenedStock.model_validate(record, from_attributes=True) for record in records
            ]
            if key is not None:
                _securities_memory[key] = (time.monotonic(), universe.loaded["securities"])
                while len(_securities_memory) > SECURITIES_KEPT:
                    _securities_memory.popitem(last=False)
    return list(universe.loaded["securities"])


async def universe_counts(session: AsyncSession, universe: Universe) -> tuple[int, int]:
    """How many securities ``universe`` holds, and how many of them are ETFs."""
    table = universe.table
    kind: InstrumentedAttribute[Any] = getattr(table, "asset_type")
    total = await session.scalar(select(func.count()).select_from(table).where(universe.rows))
    etfs = await session.scalar(
        select(func.count()).select_from(table).where(universe.rows, kind == "etf")
    )
    return total or 0, etfs or 0


def _like_pattern(text: str) -> str:
    """Escape ``LIKE`` wildcards in ``text`` so it matches literally (escape ``\\``)."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def visible_universe(session: AsyncSession) -> Universe | None:
    """The universe the current request may read figures from: the user's own, built
    nightly from their keys, else the shared one when it may be shown, else ``None``."""
    user_id = current_provider_keys().user_id
    own = None if user_id is None else await user_universe(session, user_id)
    if own is not None:
        return own
    return await shared_universe(session) if await shows_universe(session) else None


async def search_stocks(
    session: AsyncSession, query: str, limit: int, universe: Universe | None
) -> list[SearchMatch]:
    """Return up to ``limit`` securities in ``universe`` whose symbol starts with or name
    contains ``query``; none without a universe.

    An exact symbol comes first, then symbols starting with ``query``, then names
    containing it; within each, larger companies first. Matching ignores case.
    """
    text = query.strip().lower()
    if not text or universe is None:
        return []
    table = universe.table
    escaped = _like_pattern(text)
    symbol = func.lower(getattr(table, "symbol"))
    name = func.lower(getattr(table, "name"))
    starts = symbol.like(f"{escaped}%", escape="\\")
    contains = name.like(f"%{escaped}%", escape="\\")
    relevance = case((symbol == text, 0), (starts, 1), else_=2)
    size: InstrumentedAttribute[Any] = getattr(table, "market_cap")
    records = await session.scalars(
        select(table)
        .where(universe.rows, or_(starts, contains))
        .order_by(relevance, size.desc().nulls_last(), getattr(table, "symbol"))
        .limit(limit)
    )
    return [SearchMatch.model_validate(record, from_attributes=True) for record in records]


async def market_caps(
    session: AsyncSession, symbols: Iterable[str], universe: Universe
) -> dict[str, tuple[str, float]]:
    """The name and market cap of each of ``symbols`` in ``universe``."""
    table = universe.table
    column: InstrumentedAttribute[Any] = getattr(table, "symbol")
    wanted = sorted(set(symbols))
    found: dict[str, tuple[str, float]] = {}
    # SQLite allows a limited number of bound parameters per statement.
    for start in range(0, len(wanted), 500):
        rows = await session.execute(
            select(column, getattr(table, "name"), getattr(table, "market_cap")).where(
                universe.rows, column.in_(wanted[start : start + 500])
            )
        )
        found.update({symbol: (name, cap) for symbol, name, cap in rows if cap is not None})
    return found


@dataclass(frozen=True)
class PeerGroup:
    """A stock in a screened universe and the stocks it is compared with."""

    stock: ScreenedStock
    market_cap_rank: int
    kind: PeerGroupKind
    name: str
    peers: list[ScreenedStock]
    universe_size: int
    prices_as_of: date | None


async def peer_group(session: AsyncSession, symbol: str, universe: Universe) -> PeerGroup | None:
    """``symbol`` and its peers in ``universe``: its industry, else its sector, else the
    whole universe's companies.

    The narrowest group with at least :data:`MIN_PEERS` other stocks is used. Returns
    ``None`` when ``symbol`` is not a company's stock in ``universe``.
    """
    table = universe.table
    symbols: InstrumentedAttribute[Any] = getattr(table, "symbol")
    ciks: InstrumentedAttribute[Any] = getattr(table, "cik")
    kinds: InstrumentedAttribute[Any] = getattr(table, "asset_type")
    record = await session.scalar(select(table).where(universe.rows, symbols == symbol))
    if record is None:
        return None
    stock = ScreenedStock.model_validate(record, from_attributes=True)
    if stock.market_cap_rank is None:
        # An ETF is no company, so it has no peers among companies.
        return None
    companies = and_(universe.rows, kinds == "stock")
    universe_size = await session.scalar(select(func.count()).select_from(table).where(companies))
    # The stock's other share classes are the same company, not a peer.
    others = and_(
        companies,
        symbols != symbol,
        true() if stock.cik is None else or_(ciks.is_(None), ciks != stock.cik),
    )

    kind: PeerGroupKind = "universe"
    name = "screened universe"
    condition = others
    groups: tuple[tuple[PeerGroupKind, InstrumentedAttribute[Any], str | None], ...] = (
        ("industry", getattr(table, "industry"), stock.industry),
        ("sector", getattr(table, "sector"), stock.sector),
    )
    for group, column, value in groups:
        if value is None:
            continue
        in_group = and_(others, column == value)
        members = await session.scalar(select(func.count()).select_from(table).where(in_group))
        if (members or 0) >= MIN_PEERS:
            kind, name, condition = group, value, in_group
            break

    records = await session.scalars(select(table).where(condition))
    return PeerGroup(
        stock=stock,
        market_cap_rank=stock.market_cap_rank,
        kind=kind,
        name=name,
        peers=[ScreenedStock.model_validate(peer, from_attributes=True) for peer in records],
        universe_size=universe_size or 1,
        prices_as_of=universe.prices_as_of,
    )


@dataclass(frozen=True)
class CompanyFigures:
    """The stocks a request may see figures of, for weighting a fund's holdings: those of
    the user's own universe, else of the shared one when it may be shown, and the SEC's
    names of every listed company, which are public."""

    stocks: list[ScreenedStock]
    refreshed_at: datetime | None
    own: bool
    listings: list[tuple[str, str]]
    """(symbol, name) of every listed company on the SEC's list, for matching names."""


async def company_figures(session: AsyncSession) -> CompanyFigures:
    """The figures the current request may be shown, and the SEC's listed company names."""
    user_id = current_provider_keys().user_id
    universe = None if user_id is None else await user_universe(session, user_id)
    if universe is None and await shows_universe(session):
        universe = await shared_universe(session)
    stocks: list[ScreenedStock] = []
    if universe is not None:
        records = await session.scalars(
            select(universe.table).where(universe.rows, universe.table.asset_type == "stock")
        )
        stocks = [ScreenedStock.model_validate(r, from_attributes=True) for r in records]
    listings = [
        (symbol, name)
        for symbol, name in await session.execute(
            select(ScreenerListingRecord.symbol, ScreenerListingRecord.name)
        )
    ]
    return CompanyFigures(
        stocks=stocks,
        refreshed_at=None if universe is None else universe.refreshed_at,
        own=universe is not None and universe.own,
        listings=listings,
    )
