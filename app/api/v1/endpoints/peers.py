"""Peer table routes: a stock beside a few named competitors, with the figures that
compare them, as the Stock page shows them and stock reports give them to Claude."""

import asyncio
import logging
from dataclasses import dataclass

from fastapi import APIRouter
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.endpoints.stocks import Symbol
from app.core.text import listed
from app.data.fetcher import (
    DataFetchError,
    ProviderNotConfiguredError,
    finnhub_key,
    fmp_key,
)
from app.data.finnhub import fetch_key_metrics
from app.data.keyed_metrics import fetch_company_metrics
from app.data.peers import fetch_fmp_peers
from app.db.screener import PeerGroup, peer_group, universe_stocks, visible_universe
from app.db.session import get_sessionmaker
from app.models.metrics import CompanyMetrics, KeyMetrics
from app.models.peers import ListedPeer, PeerRow, PeerTable
from app.models.screener import ScreenedStock
from app.stats.peers import (
    PEER_TABLE_SIZE,
    PeerCandidate,
    bare_row,
    choose_peers,
    finnhub_row,
    ordered_rows,
    screener_row,
)

logger = logging.getLogger(__name__)

router = APIRouter()

PEER_FINNHUB_REQUESTS: int = PEER_TABLE_SIZE
"""Finnhub requests a peer table sends at most, before caches: one for the key metrics of
each peer the screener does not hold. The stock's own and Finnhub's list of its peers come
with its key metrics, which the Stock page and the report fetch anyway."""


@dataclass(frozen=True)
class ScreenedPeers:
    """What the screener the request may read holds of a stock and its listed peers."""

    group: PeerGroup | None
    stocks: dict[str, ScreenedStock]


async def screened_peers(
    symbol: str, listed_symbols: list[str], group: PeerGroup | None = None
) -> ScreenedPeers:
    """``symbol``'s peer group (``group`` when the caller has read it already) and the
    screener's figures of ``listed_symbols``, from the user's own screener, else a shared
    one that may be shown; empty when there is neither or the database is down."""
    try:
        async with get_sessionmaker()() as session:
            universe = await visible_universe(session)
            if universe is None:
                return ScreenedPeers(group=group, stocks={})
            if group is None:
                group = await peer_group(session, symbol, universe)
            stocks = await universe_stocks(session, universe, listed_symbols)
    except (SQLAlchemyError, OSError) as exc:
        logger.error("Could not read the screener for %s's peers: %s", symbol, exc)
        return ScreenedPeers(group=group, stocks={})
    return ScreenedPeers(group=group, stocks=stocks)


def _industry(group: PeerGroup | None) -> list[ScreenedStock]:
    """The stocks of ``group`` in the stock's own industry, whichever group it is."""
    if group is None or group.stock.industry is None:
        return []
    return [peer for peer in group.peers if peer.industry == group.stock.industry]


async def _figures(
    chosen: list[PeerCandidate], screened: dict[str, ScreenedStock]
) -> tuple[list[PeerRow], list[str]]:
    """A row for each chosen peer, from the screener where it holds the company, else from
    Finnhub's key metrics, else its name and FMP's market cap alone; and the peers whose
    figures Finnhub could not give."""
    rows: dict[str, PeerRow] = {}
    wanted: list[PeerCandidate] = []
    for candidate in chosen:
        stock = screened.get(candidate.symbol)
        if stock is not None:
            rows[candidate.symbol] = screener_row(stock, candidate.reasons)
        else:
            wanted.append(candidate)
    missed: list[str] = []
    if wanted and finnhub_key() is not None:
        found = await asyncio.gather(
            *(fetch_key_metrics(candidate.symbol) for candidate in wanted),
            return_exceptions=True,
        )
        for candidate, result in zip(wanted, found, strict=True):
            if isinstance(result, KeyMetrics):
                rows[candidate.symbol] = finnhub_row(
                    candidate.symbol, result, candidate.name, candidate.reasons
                )
            elif isinstance(result, DataFetchError):
                logger.info("No Finnhub figures for peer %s: %s", candidate.symbol, result)
                missed.append(candidate.symbol)
            else:
                raise result
    for candidate in wanted:
        rows.setdefault(candidate.symbol, bare_row(candidate))
    return [rows[candidate.symbol] for candidate in chosen], missed


async def build_peer_table(
    symbol: str,
    group: PeerGroup | None,
    company: CompanyMetrics | None,
    fmp: list[ListedPeer] | None,
) -> PeerTable:
    """``symbol`` beside up to :data:`~app.stats.peers.PEER_TABLE_SIZE` peers: those
    Finnhub (in ``company``) and FMP (``fmp``) list, then the screener's stocks of the same
    industry and nearest size (``group``, when the screener holds the stock). Figures come
    from the screener, else from Finnhub, one request a peer; what is missing is said in
    the table's notice."""
    symbol = symbol.upper()
    finnhub_peers = [] if company is None else company.peers
    listed_symbols = [*finnhub_peers, *(peer.symbol for peer in fmp or [])]
    screened = await screened_peers(symbol, listed_symbols, group)
    group = screened.group
    stocks = dict(screened.stocks)
    for stock in [] if group is None else group.peers:
        stocks.setdefault(stock.symbol, stock)
    own_cap = (
        group.stock.market_cap
        if group is not None
        else None if company is None else company.metrics.market_cap
    )
    chosen = choose_peers(
        symbol,
        own_cap,
        _industry(group),
        finnhub_peers,
        fmp or [],
        stocks,
        own_cik=None if group is None else group.stock.cik,
    )
    peers, missed = await _figures(chosen, stocks)
    if group is not None:
        subject = screener_row(group.stock)
    elif company is not None:
        subject = finnhub_row(symbol, company.metrics)
    else:
        subject = PeerRow(symbol=symbol, source="none")

    notices: list[str] = []
    if not chosen:
        notices.append(
            f"No peers were found for {symbol}."
            if finnhub_key() or fmp_key()
            else "No peers were found: they come from a Finnhub or FMP key, or from your own "
            "screener (the nightly refresh)."
        )
    if missed:
        notices.append(
            f"Finnhub could not give the figures of {listed(missed)} (a plan's limit or "
            "a company it does not cover)."
        )
    elif finnhub_key() is None and any(row.source in ("fmp", "none") for row in peers):
        notices.append("A Finnhub key would add the figures of peers the screener lacks.")
    return PeerTable(
        symbol=symbol,
        industry=None if group is None else group.stock.industry,
        rows=ordered_rows(subject, peers),
        screener_as_of=None if group is None else group.prices_as_of,
        notice=" ".join(notices) or None,
    )


@router.get("/{symbol}/peers", response_model=PeerTable, summary="A stock beside its peers")
async def get_peers(symbol: Symbol) -> PeerTable:
    """Return ``symbol`` beside a few of its competitors, with figures that compare them:
    market cap, valuation multiples, growth, margins, return on equity, recent returns,
    volatility, and beta.

    Peers are the companies Finnhub and Financial Modeling Prep list as its peers (on your
    own keys, ``X-Finnhub-Key`` and ``X-FMP-Key``), then the stocks of the same industry
    nearest in market cap in your screener. Figures come from the screener where it holds a
    company, which costs no request, else from Finnhub's key metrics, one request a peer,
    reused for six hours. Whatever cannot be had is left out and ``notice`` says why, so
    the route always answers 200.
    """
    symbol = symbol.upper()
    found_company, found_fmp = await asyncio.gather(
        fetch_company_metrics(symbol), fetch_fmp_peers(symbol), return_exceptions=True
    )
    company: CompanyMetrics | None = None
    if isinstance(found_company, CompanyMetrics):
        company = found_company
    elif not isinstance(found_company, DataFetchError):
        raise found_company
    fmp: list[ListedPeer] | None = None
    if isinstance(found_fmp, list):
        fmp = found_fmp
    elif not isinstance(found_fmp, DataFetchError):
        raise found_fmp
    elif not isinstance(found_fmp, ProviderNotConfiguredError):
        logger.info("No FMP peers for %s: %s", symbol, found_fmp)
    return await build_peer_table(symbol, None, company, fmp)
