"""Which tickers a user's nightly refresh covers, worked out from stored data alone.

The refresh rebuilds the sets of securities the person chose (every US stock or ETF,
Nasdaq, the S&P 500, the Nasdaq-100, international companies) and the tickers they added.
What each set holds is stored: the SEC's listings and the indexes' members by the shared
refresh's SEC stage, the foreign companies from their stored financials, and the ETFs the
user's own last refresh kept. So the Refresh Schedule tab can list every ticker the
settings cover, and Claude's Picks can say whether an added ticker will be fetched,
without asking any provider.
"""

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.nightly import UniverseChoice, latest_success
from app.db.screener import foreign_companies, load_listings, stored_index_members
from app.db.tables import NightlyRefreshRecord, UserScreenerStockRecord, as_utc
from app.models.nightly import (
    MAX_CUSTOM_SYMBOLS,
    RefreshSet,
    RefreshTicker,
    RefreshTickerList,
    TickerCoverage,
    TickerCoverageList,
    TickerCoverageStatus,
)

SET_ORDER: tuple[RefreshSet, ...] = (
    "added",
    "sp500",
    "nasdaq100",
    "nasdaq",
    "international",
    "us_stocks",
    "us_etfs",
)
"""The order a ticker's sets are listed in, the narrowest first."""


@dataclass
class _Covered:
    """What the refresh's settings cover, by symbol."""

    enabled: bool
    choice: UniverseChoice = field(default_factory=UniverseChoice)
    names: dict[str, str | None] = field(default_factory=dict)
    kinds: dict[str, str] = field(default_factory=dict)
    sets: dict[str, list[RefreshSet]] = field(default_factory=dict)
    held: dict[str, str] = field(default_factory=dict)
    """Symbols the stored screener holds -> their kind."""
    held_names: dict[str, str] = field(default_factory=dict)
    refreshed_at: datetime | None = None
    last_sets: set[str] = field(default_factory=set)
    """The sets and tickers the latest successful refresh was run with."""
    notes: list[str] = field(default_factory=list)


async def _covered(
    session: AsyncSession, user_id: str, only: Collection[str] | None = None
) -> _Covered:
    """Every ticker ``user_id``'s refresh covers, with what brings each in and whether the
    stored screener holds it; with ``only``, just those symbols (and the added tickers),
    read from their own rows rather than every listing and every held stock."""
    record = await session.get(NightlyRefreshRecord, user_id)
    if record is None:
        return _Covered(enabled=False)
    choice = UniverseChoice.of(record)
    covered = _Covered(enabled=True, choice=choice)
    chosen = set(choice.universes)
    wanted: set[str] | None = None
    if only is not None:
        asked = {*only, *choice.custom_symbols}
        wanted = asked | {symbol.replace(".", "-") for symbol in asked}

    def add(symbol: str, name: str | None, kind: str, reason: RefreshSet) -> None:
        covered.names.setdefault(symbol, name)
        covered.kinds.setdefault(symbol, kind)
        reasons = covered.sets.setdefault(symbol, [])
        if reason not in reasons:
            reasons.append(reason)

    listings = await load_listings(session, wanted)
    if wanted is None and chosen - {"us_etfs"} and not listings:
        covered.notes.append(
            "The SEC's list of US stocks has not been stored yet, so the sets of stocks "
            "cannot be listed; they will be after the shared refresh runs."
        )
    foreign = (
        await foreign_companies(
            session, None if wanted is None else {listing.cik for listing, _ in listings}
        )
        if "international" in chosen
        else set()
    )
    members: dict[str, set[int]] = {}
    for index in ("sp500", "nasdaq100"):
        if index in chosen:
            members[index] = set(await stored_index_members(session, index))
            if not members[index]:
                covered.notes.append(
                    f"The {'S&P 500' if index == 'sp500' else 'Nasdaq-100'}'s companies are "
                    "not stored yet, so they are not listed; the refresh reads them itself."
                )
    for listing, _ in listings:
        if "us_stocks" in chosen:
            add(listing.symbol, listing.name, "stock", "us_stocks")
        if "nasdaq" in chosen and listing.exchange == "Nasdaq":
            add(listing.symbol, listing.name, "stock", "nasdaq")
        if "international" in chosen and listing.cik in foreign:
            add(listing.symbol, listing.name, "stock", "international")
        for index, ciks in members.items():
            if listing.cik in ciks:
                add(listing.symbol, listing.name, "stock", index)  # type: ignore[arg-type]

    held_query = select(
        UserScreenerStockRecord.symbol,
        UserScreenerStockRecord.name,
        UserScreenerStockRecord.asset_type,
    ).where(UserScreenerStockRecord.user_id == user_id)
    if wanted is not None:
        held_query = held_query.where(UserScreenerStockRecord.symbol.in_(wanted))
    rows = await session.execute(held_query)
    for symbol, name, kind in rows:
        covered.held[symbol] = kind
        covered.held_names[symbol] = name
    if "us_etfs" in chosen:
        for symbol, kind in covered.held.items():
            if kind == "etf":
                add(symbol, covered.held_names.get(symbol), "etf", "us_etfs")
        covered.notes.append(
            "Every US ETF is checked once a week and kept when it trades at least $5 million "
            "a day; the ETFs listed are those your last refresh kept."
        )
    listed = {listing.symbol: listing for listing, _ in listings}
    for symbol in choice.custom_symbols:
        dashed = symbol.replace(".", "-")
        found = listed.get(symbol) or listed.get(dashed)
        if found is not None:
            add(found.symbol, found.name, "stock", "added")
        else:
            add(symbol, covered.held_names.get(symbol), covered.held.get(symbol, "etf"), "added")

    run = await latest_success(session, user_id)
    if run is not None:
        covered.refreshed_at = None if run.finished_at is None else as_utc(run.finished_at)
        stored = run.choice or {}
        covered.last_sets = {
            *stored.get("universes", []),
            *(f"+{symbol}" for symbol in stored.get("custom_symbols", [])),
        }
    return covered


def _status(covered: _Covered, symbol: str) -> TickerCoverageStatus:
    """Whether the refresh fetches ``symbol``'s data, from what :func:`_covered` found."""
    if not covered.enabled:
        return "no_refresh"
    if symbol in covered.held:
        return "in_screener"
    sets = covered.sets.get(symbol)
    if not sets:
        return "not_covered"
    if "added" in sets:
        return "left_out" if f"+{symbol}" in covered.last_sets else "next_refresh"
    # A set the last refresh already ran with left it out: too small or without figures.
    ran = [name for name in sets if name in covered.last_sets]
    return "left_out" if ran else "next_refresh"


def _sorted_sets(sets: list[RefreshSet]) -> list[RefreshSet]:
    return sorted(sets, key=SET_ORDER.index)


async def refresh_tickers(session: AsyncSession, user_id: str) -> RefreshTickerList:
    """Every ticker ``user_id``'s refresh covers, those the stored screener holds first,
    each with what brings it in and whether it is held, from stored data alone."""
    covered = await _covered(session, user_id)
    if not covered.enabled:
        return RefreshTickerList(enabled=False, tickers=[], in_screener=0)
    tickers = [
        RefreshTicker(
            symbol=symbol,
            name=covered.names.get(symbol) or covered.held_names.get(symbol),
            kind="etf" if covered.kinds.get(symbol) == "etf" else "stock",
            sets=_sorted_sets(sets),
            status=_status(covered, symbol),
            refreshed_at=covered.refreshed_at if symbol in covered.held else None,
        )
        for symbol, sets in covered.sets.items()
    ]
    # A ticker held from settings since changed is still in the screener until the next
    # refresh; it is not listed, since the settings no longer cover it.
    tickers.sort(key=lambda t: (t.status != "in_screener", "added" not in t.sets, t.symbol))
    unlisted = len(covered.held.keys() - covered.sets.keys())
    if unlisted:
        # Say so, since the screener's own count includes them.
        covered.notes.append(
            f"{unlisted:,} more {'ticker is' if unlisted == 1 else 'tickers are'} in your "
            "screener from the last refresh but not listed here, since your settings or the "
            "SEC's list of stocks no longer cover "
            f"{'it' if unlisted == 1 else 'them'}; the next refresh drops or renames "
            f"{'it' if unlisted == 1 else 'them'}."
        )
    return RefreshTickerList(
        enabled=True,
        tickers=tickers,
        in_screener=sum(1 for t in tickers if t.status == "in_screener"),
        refreshed_at=covered.refreshed_at,
        notes=covered.notes,
    )


async def ticker_coverage(
    session: AsyncSession, user_id: str, symbols: list[str]
) -> TickerCoverageList:
    """Whether ``user_id``'s refresh fetches each of ``symbols``, and whether adding it by
    hand would bring it in."""
    covered = await _covered(session, user_id, symbols)
    room = MAX_CUSTOM_SYMBOLS - len(covered.choice.custom_symbols)
    tickers = []
    for symbol in dict.fromkeys(symbols):
        status = _status(covered, symbol)
        tickers.append(
            TickerCoverage(
                symbol=symbol,
                status=status,
                refreshed_at=covered.refreshed_at if status == "in_screener" else None,
                can_add=covered.enabled
                and status in ("left_out", "not_covered")
                and symbol not in covered.choice.custom_symbols
                and room > 0,
            )
        )
    return TickerCoverageList(enabled=covered.enabled, tickers=tickers)
