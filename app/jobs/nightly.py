"""Refresh the own screeners of the users who opted in to a nightly refresh.

Run it with::

    python -m app.jobs.nightly

In production the service starts it only when some user's refresh is due, on Cloud
Scheduler's hourly call (:mod:`app.api.internal`); running it when no one is due does
nothing.

Each run refreshes every user whose chosen time has come since their last refresh (see
:func:`app.db.nightly.due_refreshes`), several at once, each on their own keys alone:

1. Starts from the shared SEC first stage that :mod:`app.jobs.screener` stores: every
   listed common stock, its shares outstanding, and its company's financials. A user who
   chose a smaller universe keeps only the stocks listed on Nasdaq, or the companies in
   the S&P 500 or the Nasdaq-100 (:mod:`app.data.index_members`), and gets no ETFs, so
   the refresh sends far fewer requests and finishes sooner.
2. Reads each stock's market cap, valuation, margins, growth, 26- and 52-week returns,
   three-month volatility, beta, and volume from Finnhub's free basic financials on the
   user's Finnhub key, one request per stock, paced under the key's own limit as Finnhub
   reports it: about an hour and a half for every listed stock on the free plan's 60 a
   minute, and a fraction of that on a paid plan's 150 to 900.
3. Keeps stocks above the market cap floor, and fetches daily prices for them, largest
   first, on the price-history keys they let it use (Tiingo, FMP, EODHD, or Alpha
   Vantage, cheapest first), each key up to the number the user chose for it, or until
   its plan stops answering for the night, several at once under the key's pace a
   minute (:data:`app.data.screener_metrics.HISTORY_PER_MINUTE`). The requests sent on
   each key are recorded with the run. Those stocks get the price-history columns:
   one-month return, 12-1 momentum, volatility, drawdown, and Carhart factor betas. The
   rest keep Finnhub's stand-ins (see
   :func:`app.stats.screening.user_screen_metrics`), and those whose price is unknown
   take one from Tiingo's snapshot of the latest prices, one request for every US stock
   and ETF (:func:`_price_snapshot`), or else from a Finnhub quote.
4. Adds the ETFs listed on US exchanges. Once every :data:`ETF_SCAN_DAYS` days it checks
   them all, from Finnhub's free symbol list; on the other nights only those already in
   the user's universe, so a refresh takes about two hours rather than four, and a new or
   newly traded ETF joins within the week. Each costs one request for its basic
   financials (its returns, volatility, beta, and volume; an ETF has no market cap or
   company figures). Those that could clear the dollar
   volume floor even at their 52-week high share the price histories with the stocks, in
   proportion to their number, most traded first, and the rest take a price as stocks do.
5. Takes sectors and industries from the companies' SEC industry codes, keeps stocks and
   ETFs above the price and dollar volume floors, and replaces the user's own universe
   with them, shown only to that user.

A running refresh checks every :data:`STOP_CHECK_SECONDS` whether its user turned it off,
or unticked, removed, or changed a key it is using, and if so stops at once, recorded as
stopped, keeping the universe from before, so no further request goes out on that key.

Each refresh runs in its own task with only its user's keys and the same data access as
that user's own requests (see :mod:`app.core.credentials`), so no user's data reaches
another.

With ``NIGHTLY_BURSTS`` on, steps 2 and 4's Finnhub requests go out in one-minute bursts
instead (:func:`run_burst`): each sends one minute's allowance in seconds and stores what
came back with the run's progress (:mod:`app.db.refresh_progress`), so the server works,
and is paid, only for those seconds rather than the hours spent waiting on Finnhub's limit.
The nightly job then finishes the refresh from what the bursts stored
(:func:`finish_ready_runs`), as a refresh run whole does from step 3 on. A refresh that
makes no progress for half an hour is ended as failed, keeping the user's universe
(:func:`end_stalled_runs`). Run here, ``python -m app.jobs.nightly`` sends the bursts itself,
a minute apart (:func:`refresh_in_bursts`); ``python -m app.jobs.nightly finish`` only
finishes the refreshes whose bursts are done.

On a server that bills (``STRIPE_SECRET_KEY`` set), a refresh runs only for a user with
credit left or a usage subscription, and each costs its user its share of the job's time
at Cloud Run's rates (:func:`run_cost_micros`), shared with the refreshes running beside
it (:class:`JobClock`), and the commands it sent the shared cache
(:func:`cache_cost_micros`), paid as :mod:`app.db.billing` explains. A faster Finnhub plan
makes a refresh shorter, and so cheaper.
"""

import argparse
import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, TypeVar

import pandas as pd
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import market_day
from app.api.auth import uses_restricted_sources
from app.api.v1.endpoints.picks import (
    RUN_LIMIT,
    UNATTENDED,
    gather_candidates,
    make_scheduled_picks,
    without_first_pass,
    make_picks_prompt,
)
from app.api.v1.endpoints.research import check_ai_limits
from app.core.cache import cache_get, cache_set, cache_shared, track_commands
from app.core.config import get_settings
from app.core.credentials import ProviderKeys, use_provider_keys
from app.core.security import CredentialsUnavailableError
from app.core.redact import install_log_redaction
from app.core.text import listed as listed_text
from app.data import usage
from app.data.exchange_rates import fetch_exchange_rates
from app.data.factors import fetch_factors
from app.data.fetcher import (
    DataFetchError,
    finnhub_minute_limit,
    finnhub_requests_per_minute,
    note_finnhub_limit,
    recall_finnhub_limit,
    symbol_kind,
    tiingo_symbol,
    us_listings,
)
from app.data.fetcher import ProviderNotConfiguredError
from app.data.index_members import INDEX_NAMES, index_members
from app.data.screener_metrics import (
    FINNHUB_NIGHTLY_SHARE,
    EtfListing,
    MetricKind,
    all_in_dollars,
    fetch_metrics_burst,
    throttled_ceiling,
    fetch_etf_listings,
    fetch_non_common,
    fetch_etf_metrics,
    fetch_bulk_last_prices,
    fetch_histories,
    fetch_last_prices,
    fetch_quote_prices,
    fetch_screen_metrics,
)
from app.data.universe import Listing
from app.db.billing import (
    PICKS_RUN_SECONDS,
    burst_cost_micros,
    charge_usage,
    database_cost_micros,
    cache_cost_micros,
    database_run_micros,
    refresh_paid_for,
    run_budget,
    run_cost_micros,
)
from app.db import hourly_work  # noqa: F401  (ends the hourly check's quiet on a charge)
from app.db import refresh_progress
from app.db.nightly import (
    RUNNING,
    DueRefresh,
    PriceLimits,
    UniverseChoice,
    due_refreshes,
    finish_run,
    mark_etfs_scanned,
    refresh_for,
    replace_user_universe,
    run_choice,
    start_run,
    stop_reason,
    user_etfs,
)
from app.db.background_picks import (
    BACKGROUND_RUN_SECONDS,
    DueBackgroundPicks,
    claim_background,
    due_background,
    finish_background,
)
from app.db.scheduled_picks import (
    DuePicks,
    due_picks,
    finish_picks_run,
    horizon_for,
    start_picks_run,
)
from app.db.estimate_revisions import with_estimate_revisions
from app.db.holdings import get_holdings
from app.db.refresh_progress import (
    BURST_SPACING,
    BURST_STAGES,
    FINISHING_STAGES,
    PLAN_LIMIT,
    Progress,
    Stage,
)
from app.db.saved_state import load_key_plans
from app.db.screener import (
    foreign_companies,
    load_companies,
    load_fundamentals,
    load_listings,
    stored_index_members,
    user_universe,
)
from app.db.session import close_database, get_sessionmaker, init_db
from app.db.tables import UserScreenerRunRecord
from app.db.users import User, get_user
from app.jobs.screener import PRICE_HISTORY_DAYS, completed_sessions
from app.models.fundamentals import Financials
from app.models.nightly import STORED_PROVIDERS
from app.models.picks import PicksRequest
from app.models.screener import ProviderScreenMetrics, ScreenedStock, ScreenMetrics
from app.stats.screening import etf_screen_metrics, market_cap_ranks, user_screen_metrics
from app.stats.sectors import industry_name, sector_for_company
from app.stats.schedule import latest_session

logger = logging.getLogger(__name__)

ETF_SCAN_DAYS: int = 7
"""Days between the refreshes that check every US ETF; the nights between check only the
ETFs already in the user's universe."""


@dataclass(frozen=True)
class UserRefreshResult:
    """What one user's refresh built."""

    stocks: int
    """Stocks and ETFs in the universe."""
    priced: int
    """Those with price-history columns."""
    prices_as_of: date | None
    scanned_etfs: bool = False
    """Whether it checked every US ETF, rather than those already in the universe."""
    notes: list[str] = field(default_factory=list)
    """What it could not do as asked, and what it did instead."""


@dataclass(frozen=True)
class _Stock:
    """A listed stock with its provider metrics, ready to score."""

    listing: Listing
    shares: float | None
    metrics: ProviderScreenMetrics


@dataclass(frozen=True)
class _Etf:
    """A listed ETF with its provider metrics, ready to score."""

    listing: EtfListing
    metrics: ProviderScreenMetrics

    @property
    def dollar_volume_bound(self) -> float:
        """The most its average dollar volume can be: its volume at its 52-week high."""
        return (self.metrics.average_volume or 0.0) * (self.metrics.week_52_high or 0.0)


def interleave(first: list[str], second: list[str]) -> list[str]:
    """``first`` and ``second`` merged, each in its own order, so that any leading part of
    the result holds them in proportion to their lengths: the stocks and ETFs that share a
    limited number of price histories."""
    total = len(first) + len(second)
    merged: list[str] = []
    taken_first = taken_second = 0
    for position in range(total):
        # Take from whichever list is furthest behind its share of the first ``position``.
        due_first = (position + 1) * len(first) / total if total else 0
        if taken_first < len(first) and (taken_second >= len(second) or taken_first < due_first):
            merged.append(first[taken_first])
            taken_first += 1
        else:
            merged.append(second[taken_second])
            taken_second += 1
    return merged


def _score(
    stocks: list[_Stock],
    histories: dict[str, pd.DataFrame],
    financials: dict[int, Financials],
    companies: dict[int, tuple[int | None, str | None, datetime]],
    factors: pd.DataFrame | None,
    exchange_rates: dict[str, float],
    today: date,
    etfs: list[_Etf] | None = None,
    added: set[str] | None = None,
) -> list[ScreenedStock]:
    """Every stock's and ETF's metrics, keeping those above the price and dollar volume
    floors, and those the user ``added`` by ticker whatever the floors (blocking)."""
    added = added or set()
    settings = get_settings()
    scored: list[tuple[_Stock, ScreenMetrics]] = []
    for stock in stocks:
        metrics = user_screen_metrics(
            stock.metrics,
            histories.get(stock.listing.symbol),
            stock.shares,
            financials.get(stock.listing.cik),
            factors,
            today,
            exchange_rates,
        )
        if metrics is None:
            continue
        if stock.listing.symbol not in added and (
            metrics.price < settings.screener_min_price
            or metrics.avg_dollar_volume < settings.screener_min_dollar_volume
        ):
            continue
        scored.append((stock, metrics))
    ranks = market_cap_ranks(
        {stock.listing.symbol: metrics.market_cap or 0.0 for stock, metrics in scored},
        {stock.listing.symbol: stock.listing.cik for stock, _ in scored},
    )
    universe: list[ScreenedStock] = []
    for stock, metrics in scored:
        listing = stock.listing
        company = financials.get(listing.cik)
        sic, sic_title = companies.get(listing.cik, (None, None, None))[:2]
        universe.append(
            ScreenedStock(
                symbol=listing.symbol,
                name=listing.name,
                exchange=listing.exchange,
                sector=sector_for_company(listing.cik, sic),
                industry=industry_name(sic_title),
                cik=listing.cik,
                market_cap_source="provider",
                market_cap_rank=ranks[listing.symbol],
                fundamentals_period_end=None if company is None else company.latest_period_end,
                **metrics.model_dump(),
            )
        )
    for etf in etfs or []:
        found = etf_screen_metrics(etf.metrics, histories.get(etf.listing.symbol), factors)
        if found is None or (
            etf.listing.symbol not in added
            and (
                found.price < settings.screener_min_price
                or found.avg_dollar_volume < settings.screener_min_dollar_volume
            )
        ):
            continue
        universe.append(
            ScreenedStock(
                symbol=etf.listing.symbol,
                name=etf.listing.name,
                exchange=etf.listing.exchange,
                asset_type="etf",
                market_cap_source="provider",
                **found.model_dump(),
            )
        )
    return universe


def scans_every_etf(scanned_at: datetime | None, now: datetime) -> bool:
    """Whether tonight's refresh checks every US ETF: when it never has, or last did
    :data:`ETF_SCAN_DAYS` or more days ago (less an hour, so a refresh that ran a little
    later last week does not wait another week)."""
    return scanned_at is None or now - scanned_at >= timedelta(days=ETF_SCAN_DAYS, hours=-1)


async def _known_etfs(
    user_id: str, etfs_scanned_at: datetime | None, now: datetime
) -> list[EtfListing] | None:
    """The ETFs in ``user_id``'s universe, which the nights between weekly scans check;
    ``None`` when tonight checks every US ETF (:func:`scans_every_etf`), or when none were
    kept last time, as when that refresh failed."""
    if scans_every_etf(etfs_scanned_at, now):
        return None
    async with get_sessionmaker()() as session:
        known = [EtfListing(*row) for row in await user_etfs(session, user_id)]
    return known or None


async def _etf_listings(skip: set[str], kept: list[EtfListing] | None) -> list[EtfListing] | None:
    """The ETFs to ask Finnhub about: those in ``kept``, or, when it is ``None``, every one
    on Finnhub's symbol list (one request), leaving out the symbols in ``skip``. ``None``,
    with a warning, when Finnhub's symbol list fails, so the stocks are still refreshed.

    Raises:
        ProviderNotConfiguredError: If the user's Finnhub key is missing or rejected.
    """
    try:
        found = kept if kept is not None else await fetch_etf_listings()
    except ProviderNotConfiguredError:
        raise
    except DataFetchError as exc:
        logger.warning("ETFs are left out: Finnhub's symbol list failed: %s", exc)
        return None
    return [etf for etf in found if etf.symbol not in skip]


def _kept_etfs(
    listings: list[EtfListing], provided: Mapping[str, ProviderScreenMetrics]
) -> list[_Etf]:
    """Those of ``listings`` Finnhub had metrics for (``provided``) that could clear the
    dollar volume floor, most traded first."""
    settings = get_settings()
    by_symbol = {etf.symbol: etf for etf in listings}
    etfs = [_Etf(by_symbol[symbol], metrics) for symbol, metrics in provided.items()]
    etfs = [
        etf
        for etf in etfs
        if etf.metrics.week_52_high is None
        or etf.dollar_volume_bound >= settings.screener_min_dollar_volume
    ]
    etfs.sort(key=lambda etf: -etf.dollar_volume_bound)
    logger.info(
        "Finnhub had metrics for %d of %d ETFs; %d could clear the dollar volume floor.",
        len(provided),
        len(listings),
        len(etfs),
    )
    return etfs


async def _etfs(skip: set[str], kept: list[EtfListing] | None = None) -> list[_Etf]:
    """The ETFs on US exchanges that could clear the dollar volume floor, most traded
    first, with Finnhub's metrics, on the user's key: those in ``kept``, or, when it is
    ``None``, every one on Finnhub's symbol list. Empty, with a warning, when Finnhub's
    symbol list fails, so the stocks are still refreshed.

    Raises:
        ProviderNotConfiguredError: If the user's Finnhub key is missing or rejected.
    """
    listings = await _etf_listings(skip, kept)
    if listings is None:
        return []
    provided = await fetch_etf_metrics({etf.symbol: etf for etf in listings})
    return _kept_etfs(listings, provided)


def main_classes(stocks: list[_Stock], classes: dict[int, int], only: set[str]) -> list[_Stock]:
    """``stocks``, keeping of each company whose listings are in ``only`` (those chosen
    through an index alone) the ``classes[cik]`` most traded: its share classes in the
    index (both of Alphabet's), not its notes and preferreds."""
    by_company: dict[int, list[_Stock]] = {}
    for stock in stocks:
        if stock.listing.symbol in only:
            by_company.setdefault(stock.listing.cik, []).append(stock)
    kept = {stock.listing.symbol for stock in stocks if stock.listing.symbol not in only}
    for cik, listed in by_company.items():
        listed.sort(key=lambda stock: -(stock.metrics.average_volume or 0.0))
        kept |= {stock.listing.symbol for stock in listed[: classes.get(cik, 1)]}
    return [stock for stock in stocks if stock.listing.symbol in kept]


@dataclass(frozen=True)
class _Chosen:
    """The listings a refresh's choice picks, each once, and what it found doing so."""

    listings: list[tuple[Listing, float | None]]
    """The stocks to ask Finnhub about, with their SEC shares outstanding."""
    index_only: set[str] = field(default_factory=set)
    """Those picked through an index alone, so trimmed to its share classes."""
    classes: dict[int, int] = field(default_factory=dict)
    """CIK -> share classes of the company an index holds."""
    added: set[str] = field(default_factory=set)
    """Stocks the user added by ticker, kept whatever the floors."""
    added_etfs: list[str] = field(default_factory=list)
    """Tickers the user added that are not stocks on the SEC's list: ETFs, if any."""
    notes: list[str] = field(default_factory=list)


async def _common_only(chosen: _Chosen) -> _Chosen:
    """``chosen`` without the listings Finnhub describes as preferreds, units, rights, or
    warrants, which the SEC lists under the company's own name (Alphabet's preferred
    depositary shares GOOGM beside GOOGL), unless the person added the ticker themselves.
    All are kept, with a warning, when Finnhub's symbol list fails.

    Raises:
        ProviderNotConfiguredError: If the user's Finnhub key is missing or rejected.
    """
    try:
        non_common = await fetch_non_common()
    except ProviderNotConfiguredError:
        raise
    except DataFetchError as exc:
        logger.warning("Preferred shares may be included: Finnhub's symbol list failed: %s", exc)
        return chosen
    dropped = non_common - chosen.added
    return replace(
        chosen,
        listings=[
            (listing, count) for listing, count in chosen.listings if listing.symbol not in dropped
        ],
    )


async def choose_listings(
    choice: UniverseChoice, listings: list[tuple[Listing, float | None]]
) -> _Chosen:
    """The listings (with their SEC shares outstanding) the sets and tickers in ``choice``
    pick, combined, so a stock in several sets is asked about once.

    Raises:
        RuntimeError: If an index's companies could not be read from its fund's filing.
    """
    by_symbol = {listing.symbol: (listing, count) for listing, count in listings}
    chosen = set(choice.universes)
    broad: set[str] = set()
    if "us_stocks" in chosen:
        broad = set(by_symbol)
    else:
        if "nasdaq" in chosen:
            broad |= {
                symbol for symbol, (listing, _) in by_symbol.items() if listing.exchange == "Nasdaq"
            }
        if "international" in chosen:
            async with get_sessionmaker()() as session:
                foreign = await foreign_companies(session)
            broad |= {
                symbol for symbol, (listing, _) in by_symbol.items() if listing.cik in foreign
            }
    in_indexes: set[str] = set()
    classes: dict[int, int] = {}
    # Every index company is already among the US stocks.
    for index in ("sp500", "nasdaq100") if "us_stocks" not in chosen else ():
        if index not in chosen:
            continue
        async with get_sessionmaker()() as session:
            members = await stored_index_members(session, index)
        if not members:
            try:
                members = (await index_members(index, (listing for listing, _ in listings))).classes
            except DataFetchError as exc:
                raise RuntimeError(
                    f"The {INDEX_NAMES[index]}'s companies could not be read from the SEC "
                    f"({exc}); your universe was kept."
                ) from exc
        in_indexes |= {
            symbol for symbol, (listing, _) in by_symbol.items() if listing.cik in members
        }
        for cik, count in members.items():
            classes[cik] = max(classes.get(cik, 0), count)

    added: set[str] = set()
    added_etfs: list[str] = []
    notes: list[str] = []
    for symbol in choice.custom_symbols:
        # BRK.B as some sites write it is BRK-B on the SEC's list.
        listed = next((s for s in (symbol, symbol.replace(".", "-")) if s in by_symbol), None)
        if listed is not None:
            added.add(listed)
        elif symbol_kind(symbol) == "international":
            try:
                stand_ins = [s for s in await us_listings(symbol) if s in by_symbol]
            except DataFetchError:
                stand_ins = []
            if stand_ins:
                added.update(stand_ins)
                notes.append(
                    f"{symbol}: free plans have no figures for listings abroad, so its "
                    f"company's US listing, {listed_text(stand_ins)}, was refreshed instead."
                )
            else:
                notes.append(
                    f"{symbol}: free plans have no figures for listings abroad, and no US "
                    "listing of its company was found, so it was left out. A Finnhub plan "
                    "covering its exchange would include it."
                )
        else:
            added_etfs.append(symbol)
    picked = broad | in_indexes | added
    return _Chosen(
        listings=[(listing, count) for listing, count in listings if listing.symbol in picked],
        index_only=in_indexes - broad - added,
        classes=classes,
        added=added,
        added_etfs=added_etfs,
        notes=notes,
    )


async def _added_etf_listings(symbols: list[str], notes: list[str]) -> dict[str, EtfListing]:
    """The ETFs among ``symbols``, tickers the user added, by symbol, from Finnhub's list
    of US symbols (one request); a note in ``notes`` for each that is not one, or for them
    all when the list fails.

    Raises:
        ProviderNotConfiguredError: If the user's Finnhub key is missing or rejected.
    """
    try:
        listed = {etf.symbol: etf for etf in await fetch_etf_listings()}
    except ProviderNotConfiguredError:
        raise
    except DataFetchError as exc:
        notes.append(
            f"{listed_text(symbols)} could not be looked up, since Finnhub's list of ETFs "
            f"failed ({exc})."
        )
        return {}
    found = {symbol: listed[symbol] for symbol in symbols if symbol in listed}
    for symbol in symbols:
        if symbol not in found:
            notes.append(
                f"{symbol} is not a stock or ETF listed in the US that PyQxel could find, so "
                "it was left out."
            )
    return found


def _added_etf_results(
    found: Mapping[str, EtfListing],
    provided: Mapping[str, ProviderScreenMetrics],
    notes: list[str],
) -> list[_Etf]:
    """The added ETFs ``found`` with Finnhub's metrics (``provided``), kept whatever the
    floors; a note in ``notes`` for each Finnhub had no figures for."""
    for symbol in found:
        if symbol not in provided:
            notes.append(f"Finnhub had no figures for {symbol}, so it was left out.")
    return [_Etf(found[symbol], metrics) for symbol, metrics in provided.items()]


async def _added_etfs(symbols: list[str], notes: list[str]) -> list[_Etf]:
    """The ETFs among ``symbols``, tickers the user added, with Finnhub's metrics, kept
    whatever the floors; a note in ``notes`` for each that is not one.

    Raises:
        ProviderNotConfiguredError: If the user's Finnhub key is missing or rejected.
    """
    found = await _added_etf_listings(symbols, notes)
    provided = await fetch_etf_metrics(found) if found else {}
    return _added_etf_results(found, provided, notes)


PORTFOLIOS: int = 5
"""Saved portfolios an account may hold, whose holdings get price histories first."""


async def history_priorities(user_id: str) -> list[str]:
    """The symbols whose price histories matter most, when free plans allow only some a
    night: what the person holds in any portfolio, then the candidates Claude's Picks
    would weigh in the screener as last built, those that led on the most measures first,
    then the largest. Their momentum, volatility, drawdown, and betas are then measured
    rather than estimated. Empty when the database cannot be read."""
    try:
        async with get_sessionmaker()() as session:
            held = [
                holding.symbol
                for number in range(1, PORTFOLIOS + 1)
                for holding in await get_holdings(session, user_id, number)
            ]
            universe = await user_universe(session, user_id)
            candidates = (
                []
                if universe is None or universe.refreshed_at is None
                else (await gather_candidates(session, universe, PicksRequest()))[0]
            )
    except SQLAlchemyError as exc:
        logger.warning("Price histories go to the largest first: %s", exc)
        return []
    likeliest = sorted(candidates, key=lambda c: (-len(c.lenses), -(c.market_cap or 0.0), c.symbol))
    return list(dict.fromkeys([*held, *(candidate.symbol for candidate in likeliest)]))


async def _price_snapshot(
    choice: UniverseChoice, price_history_limits: PriceLimits | None
) -> dict[str, float]:
    """Tiingo's snapshot of the latest prices (:func:`fetch_last_prices`), for a refresh of
    every US stock or ETF; empty for a smaller one, or when the user's Tiingo key may fetch
    no price histories.

    Every US stock and ETF would otherwise take thousands of Finnhub quotes, about an hour
    and a half at the free plan's pace, for prices the snapshot gives in one request. It is
    taken as the refresh starts, hours before the price histories in such a refresh, so it
    does not take one of a free Tiingo plan's 50 requests an hour from them. A smaller
    refresh asks few quotes, and keeps its Tiingo requests for histories.
    """
    if not {"us_stocks", "us_etfs"} & set(choice.universes):
        return {}
    if price_history_limits is not None and price_history_limits.get("tiingo") == 0:
        return {}
    return await fetch_last_prices()


async def _choose(choice: UniverseChoice) -> tuple[_Chosen, set[str]]:
    """The listings ``choice`` picks, without preferreds and the like
    (:func:`_common_only`), and every symbol on the SEC's list.

    Raises:
        RuntimeError: If the SEC first stage has not stored any listings yet, or an index's
            companies could not be read.
        ProviderNotConfiguredError: If the user's Finnhub key is missing or rejected.
    """
    async with get_sessionmaker()() as session:
        listings = await load_listings(session)
    if not listings:
        raise RuntimeError("The shared SEC stage has not run yet; try again tomorrow.")
    chosen = await choose_listings(choice, listings)
    return await _common_only(chosen), {listing.symbol for listing, _ in listings}


@dataclass(frozen=True)
class _Gathered:
    """What a refresh gathered from Finnhub and Tiingo before its finishing stage, whether
    it ran whole or in bursts."""

    chosen: _Chosen
    snapshot: dict[str, float]
    """Tiingo's latest prices, by Tiingo's symbol; empty when none was taken."""
    snapshot_at: datetime | None
    """When the snapshot was taken, since it was one of a Tiingo plan's requests that hour."""
    provided: dict[str, ProviderScreenMetrics]
    """Finnhub's metrics of the stocks, by symbol, with market caps in dollars."""
    etfs: list[_Etf]
    """The ETFs that could clear the dollar volume floor, most traded first, then those the
    user added."""
    scanned_etfs: bool
    """Whether it checked every US ETF, rather than those already in the universe."""
    etf_notes: list[str] = field(default_factory=list)
    """What it found about the ETFs the user added."""


async def build_user_universe(
    user_id: str,
    now: datetime,
    price_history_limits: PriceLimits | None = None,
    etfs_scanned_at: datetime | None = None,
    choice: UniverseChoice | None = None,
) -> UserRefreshResult:
    """Build and store ``user_id``'s own universe of the sets and tickers in ``choice``
    (every US stock and ETF unless given) on the current provider keys, in one go.

    Raises:
        RuntimeError: If the SEC first stage has not stored any listings yet, or an index's
            companies could not be read.
        ProviderNotConfiguredError: If the user's Finnhub key is missing or rejected.
    """
    choice = choice or UniverseChoice()
    chosen, every_symbol = await _choose(choice)
    by_symbol = {listing.symbol: listing for listing, _ in chosen.listings}

    snapshot_at = datetime.now(timezone.utc)
    snapshot = await _price_snapshot(choice, price_history_limits)
    from_tiingo = bool(snapshot)
    if not snapshot and {"us_stocks", "us_etfs"} & set(choice.universes):
        # Without Tiingo's snapshot, a paid EODHD or FMP plan's prices of every US listing
        # save as many Finnhub quotes.
        snapshot = await fetch_bulk_last_prices()
    provided = await fetch_screen_metrics(by_symbol) if by_symbol else {}

    known_etfs: list[EtfListing] | None = None
    etfs: list[_Etf] = []
    etf_notes: list[str] = []
    every_etf = "us_etfs" in choice.universes
    if every_etf:
        known_etfs = await _known_etfs(user_id, etfs_scanned_at, now)
        # The ETFs the user added are asked about once, below.
        etfs = await _etfs(every_symbol | set(chosen.added_etfs), known_etfs)
    if chosen.added_etfs:
        etfs += await _added_etfs(chosen.added_etfs, etf_notes)
    gathered = _Gathered(
        chosen=chosen,
        snapshot=snapshot,
        snapshot_at=snapshot_at if from_tiingo else None,
        provided=provided,
        etfs=etfs,
        scanned_etfs=every_etf and known_etfs is None,
        etf_notes=etf_notes,
    )
    return await _finish(user_id, now, price_history_limits, gathered)


async def _finish(
    user_id: str,
    now: datetime,
    price_history_limits: PriceLimits | None,
    gathered: _Gathered,
    at_stage: Callable[[Stage], Awaitable[object]] | None = None,
) -> UserRefreshResult:
    """Finish a refresh from what it ``gathered``: fetch price histories, price the
    securities left without one, score them, and store the user's universe, keeping the
    stocks above the market cap floor. ``now`` is when the refresh started. ``at_stage`` is
    told when it starts asking quotes, for a refresh run in bursts to record.

    Raises:
        RuntimeError: If no stock passed the baseline filters.
        ProviderNotConfiguredError: If the user's Finnhub key is missing or rejected.
    """
    settings = get_settings()
    today = market_day(now)
    chosen, provided, snapshot = gathered.chosen, gathered.provided, gathered.snapshot
    shares = {listing.symbol: count for listing, count in chosen.listings}
    by_symbol = {listing.symbol: listing for listing, _ in chosen.listings}
    notes = list(chosen.notes)
    stocks = [
        _Stock(by_symbol[symbol], shares[symbol], metrics)
        for symbol, metrics in provided.items()
        if symbol in by_symbol
        and (
            (metrics.market_cap or 0.0) >= settings.screener_min_market_cap
            or symbol in chosen.added
        )
    ]
    for symbol in sorted(chosen.added - set(provided)):
        notes.append(f"Finnhub had no figures for {symbol}, so it was left out.")
    notes += gathered.etf_notes
    stocks = main_classes(stocks, chosen.classes, chosen.index_only)
    stocks.sort(key=lambda stock: -(stock.metrics.market_cap or 0.0))
    logger.info(
        "User %s: Finnhub had metrics for %d of %d stocks; %d pass the market cap floor.",
        user_id,
        len(provided),
        len(chosen.listings),
        len(stocks),
    )
    etfs = gathered.etfs
    added = chosen.added | set(chosen.added_etfs)

    # The user chose how many stocks and ETFs each price-history key fetches histories
    # for: one request each, which free plans allow only so many of a day. Those they
    # added by ticker come first, then their holdings and the picks' likeliest candidates,
    # then the largest stocks and most traded ETFs.
    ranked = interleave(
        [stock.listing.symbol for stock in stocks], [etf.listing.symbol for etf in etfs]
    )
    listed_now = set(ranked)
    important = [s for s in await history_priorities(user_id) if s in listed_now]
    first = list(dict.fromkeys([*(s for s in ranked if s in added), *important]))
    chosen_first = set(first)
    priced_first = [*first, *(symbol for symbol in ranked if symbol not in chosen_first)]
    history_limits = price_history_limits
    tiingo_limit = (price_history_limits or {}).get("tiingo")
    if (
        gathered.snapshot_at is not None
        and tiingo_limit
        and datetime.now(timezone.utc) - gathered.snapshot_at < timedelta(hours=1)
    ):
        # The snapshot was one of the Tiingo plan's requests this hour.
        history_limits = {**(price_history_limits or {}), "tiingo": tiingo_limit - 1}
    histories = await fetch_histories(
        priced_first, today - timedelta(days=PRICE_HISTORY_DAYS), history_limits
    )
    histories = completed_sessions(histories, now)

    # A stock with neither price history nor SEC shares outstanding takes a price, so it
    # is not left out, as does every ETF without a history: from Tiingo's snapshot where it
    # has one, and otherwise from a Finnhub quote.
    unpriced = [
        stock.listing.symbol
        for stock in stocks
        if stock.listing.symbol not in histories and not stock.shares
    ]
    unpriced += [etf.listing.symbol for etf in etfs if etf.listing.symbol not in histories]
    prices = {
        symbol: price
        for symbol in unpriced
        if (price := snapshot.get(tiingo_symbol(symbol))) is not None
    }
    quoted = [symbol for symbol in unpriced if symbol not in prices]
    if quoted:
        if at_stage is not None:
            await at_stage("quotes")
        prices |= await fetch_quote_prices(quoted)
    logger.info(
        "User %s: %d prices from Tiingo's snapshot, %d asked of Finnhub's quotes.",
        user_id,
        len(unpriced) - len(quoted),
        len(quoted),
    )
    etfs = [
        (
            replace(etf, metrics=etf.metrics.model_copy(update={"price": price}))
            if (price := prices.get(etf.listing.symbol)) is not None
            else etf
        )
        for etf in etfs
    ]
    stocks = [
        (
            replace(stock, metrics=stock.metrics.model_copy(update={"price": price}))
            if (price := prices.get(stock.listing.symbol)) is not None
            else stock
        )
        for stock in stocks
    ]

    ciks = {stock.listing.cik for stock in stocks}
    async with get_sessionmaker()() as session:
        financials = await load_fundamentals(session, ciks)
        companies = await load_companies(session, ciks)
    factors: pd.DataFrame | None = None
    if histories:
        try:
            factors = await fetch_factors("carhart4")
        except DataFetchError as exc:
            logger.warning("Factor betas are left out: %s", exc)
    exchange_rates = await fetch_exchange_rates(
        {company.currency for company in financials.values()} - {"USD"}
    )
    screened = await asyncio.to_thread(
        _score,
        stocks,
        histories,
        financials,
        companies,
        factors,
        exchange_rates,
        today,
        etfs,
        added,
    )
    if not screened:
        raise RuntimeError("No stock passed the baseline filters; your universe was kept.")
    async with get_sessionmaker()() as session:
        screened = await with_estimate_revisions(session, screened, today)
        count = await replace_user_universe(session, user_id, screened)
    kept = {stock.symbol for stock in screened}
    priced = [symbol for symbol in histories if symbol in kept]
    last_closes = [pd.Timestamp(histories[symbol].index[-1]).date() for symbol in priced]
    return UserRefreshResult(
        stocks=count,
        priced=len(priced),
        prices_as_of=latest_session(last_closes),
        scanned_etfs=gathered.scanned_etfs,
        notes=notes,
    )


class JobClock:
    """Splits the job's time among the refreshes running in it, so the whole time is paid.

    Each moment of the job is shared equally by the refreshes running then: while three
    run, each pays a third of every second, and once two finish, the one still running pays
    for all of its seconds, since the job runs, and costs, until it finishes.
    """

    def __init__(self) -> None:
        self._shares: dict[object, float] = {}
        self._last = time.monotonic()

    def _advance(self) -> None:
        """Share the seconds since the last start or stop among the refreshes running."""
        now = time.monotonic()
        if self._shares:
            each = (now - self._last) / len(self._shares)
            for refresh in self._shares:
                self._shares[refresh] += each
        self._last = now

    def start(self) -> object:
        """Start counting a refresh's share; return the token that stops it."""
        self._advance()
        token = object()
        self._shares[token] = 0.0
        return token

    def seconds(self, token: object) -> float:
        """The share the refresh ``token`` names has run up so far, in seconds."""
        self._advance()
        return self._shares[token]

    def stop(self, token: object) -> float:
        """Stop counting the refresh ``token`` names; return its share, in seconds."""
        self._advance()
        return self._shares.pop(token)


STOP_CHECK_SECONDS: float = 5.0
"""How often a running refresh checks whether the user turned it off, or unticked or
changed a key it is using, so it stops within seconds of either."""


class RefreshStopped(Exception):
    """The user turned their refresh off, or withdrew a key it was using, while it ran."""


T = TypeVar("T")


OUT_OF_CREDIT: str = (
    "It was stopped when its cost reached your credit; add credit or a usage subscription "
    "in Settings to refresh again."
)
"""Why a refresh stopped at the user's credit, for them to read."""


async def _unless_stopped(
    work: Coroutine[Any, Any, T],
    due: DueRefresh,
    spent: Callable[[], int] | None = None,
    budget: int | None = None,
    beat: Callable[[], Awaitable[object]] | None = None,
) -> T:
    """Run ``work``, checking every :data:`STOP_CHECK_SECONDS` whether the user stopped
    the refresh, and cancel it at once if they did, so it sends no further request on a
    key they withdrew. With a ``budget`` (the credit of a user without a subscription), it
    is canceled too once what it has ``spent`` reaches it, so no run costs more than the
    credit left. ``beat``, if given, is called at each check: a refresh run in bursts
    records there that its finishing stage is still making progress.

    Raises:
        RefreshStopped: Saying why, when the user stopped it or the credit ran out.
    """
    task = asyncio.create_task(work)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=STOP_CHECK_SECONDS)
            if done:
                return task.result()
            if budget is not None and spent is not None and spent() >= budget:
                raise RefreshStopped(OUT_OF_CREDIT)
            try:
                if beat is not None:
                    await beat()
                async with get_sessionmaker()() as session:
                    reason = await stop_reason(session, due.user_id, due.keys)
            except Exception as exc:  # A database blip does not stop the refresh.
                logger.warning("Could not check whether a refresh was stopped: %s", exc)
                continue
            if reason is not None:
                raise RefreshStopped(reason)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task


async def refresh_user(
    due: DueRefresh, now: datetime | None = None, clock: JobClock | None = None
) -> None:
    """Run one user's refresh on their own keys, recording how it went and what it cost.

    A failure is recorded for the user to see in Settings, never raised, so one user's
    rejected key does not stop anyone else's refresh. Its cost is the refresh's share of
    the job's time, as ``clock`` counts it (all of its own time, if it runs alone). It is
    charged to the user (:func:`app.db.billing.charge_usage`) whether the refresh
    succeeded or failed, since the job ran either way, except to the owner's account,
    which pays the cloud bill.
    """
    now = now or datetime.now(timezone.utc)
    clock = clock or JobClock()
    counting = clock.start()
    async with get_sessionmaker()() as session:
        user = await get_user(session, due.user_id)
        plans = await load_key_plans(session, due.user_id)
        budget = await run_budget(session, due.user_id)
        run_id = await start_run(
            session, due.user_id, now, run_choice(due.choice, due.price_history_limits)
        )
    # The user's stored keys, with the same data access their own requests have. Its
    # thousands of price histories are not kept in the user's stored prices.
    use_provider_keys(
        replace(
            due.keys,
            restricted_sources=user is not None and uses_restricted_sources(user),
            user_id=due.user_id,
            plans=plans,
            store_history=False,
        )
    )
    with usage.track() as sent, track_commands() as cached:
        try:
            result = await _unless_stopped(
                build_user_universe(
                    due.user_id, now, due.price_history_limits, due.etfs_scanned_at, due.choice
                ),
                due,
                lambda: (
                    run_cost_micros(clock.seconds(counting))
                    + _database_so_far(now)
                    + cache_cost_micros(cached.sent)
                ),
                budget,
            )
        except Exception as exc:
            stopped = isinstance(exc, RefreshStopped)
            if stopped:
                logger.info("User %s's nightly refresh was stopped: %s", due.user_id, exc)
            else:
                logger.warning("User %s's nightly refresh failed: %s", due.user_id, exc)
            cost = run_cost_micros(clock.stop(counting)) + cache_cost_micros(cached.sent)
            async with get_sessionmaker()() as session:
                cost += await database_run_micros(session, run_id, now, _now())
                await finish_run(
                    session,
                    run_id,
                    error=str(exc) or type(exc).__name__,
                    usage=dict(sent),
                    cost_micros=cost,
                    stopped=stopped,
                )
                await _charge(session, user, run_id, cost)
            await usage.flush()
            return
    cost = run_cost_micros(clock.stop(counting)) + cache_cost_micros(cached.sent)
    async with get_sessionmaker()() as session:
        cost += await database_run_micros(session, run_id, now, _now())
        if result.scanned_etfs:
            await mark_etfs_scanned(session, due.user_id, now)
        await finish_run(
            session,
            run_id,
            stocks=result.stocks,
            priced=result.priced,
            prices_as_of=result.prices_as_of,
            usage=dict(sent),
            notes=result.notes,
            cost_micros=cost,
        )
        await _charge(session, user, run_id, cost)
    await usage.flush()
    logger.info(
        "User %s: %d stocks, %d with price history.", due.user_id, result.stocks, result.priced
    )


def _database_so_far(started: datetime) -> int:
    """What the database's time since ``started`` has cost, were the refresh alone in
    keeping it awake: the most it can owe so far, against which its credit is checked as
    it runs. What it is charged at the end is its share (:func:`database_run_micros`)."""
    return database_cost_micros(max(0.0, (_now() - started).total_seconds()))


async def _charge(session: AsyncSession, user: User | None, run_id: str, cost: int) -> None:
    """Charge ``user`` ``cost`` for a refresh, unless they are the owner."""
    if user is None or user.is_admin:
        return
    await charge_usage(session, user.id, cost, run_id)


async def run_scheduled_picks(due: DuePicks, after: "asyncio.Task[None] | None" = None) -> None:
    """Make one user's scheduled picks on their stored keys, after their screener refresh
    ``after`` when one runs in the same job, so the picks come from the new universe.

    When both the weekly and the monthly picks are due they are made one after the other,
    the second reusing what the first gathered while it is cached. A failure is recorded
    for the user to see, never raised. On a server that bills, the run needs credit or a
    subscription, as a refresh does, and its time is charged at Cloud Run's rates, except
    to the owner's account.
    """
    if after is not None:
        await after
    started_at = datetime.now(timezone.utc)
    async with get_sessionmaker()() as session:
        user = await get_user(session, due.user_id)
        plans = await load_key_plans(session, due.user_id)
        paid = await refresh_paid_for(
            session, due.user_id, run_cost_micros(PICKS_RUN_SECONDS * len(due.which))
        )
        await start_picks_run(session, due.user_id, due.which, started_at)
    if user is None:
        return
    if not paid or due.keys.anthropic is None:
        async with get_sessionmaker()() as session:
            await finish_picks_run(
                session,
                due.user_id,
                (
                    "Scheduled picks run in the nightly job, which needs a usage subscription "
                    "or enough credit to cover them in Settings."
                    if not paid
                    else "No Anthropic key is stored: turn scheduled picks off and on again."
                ),
            )
        return
    use_provider_keys(
        replace(
            due.keys,
            restricted_sources=uses_restricted_sources(user),
            admin=user.is_admin,
            user_id=due.user_id,
            plans=plans,
        )
    )
    errors: list[str] = []
    clock = time.monotonic()
    # No one waits on it, so it waits out providers' limits rather than leave data out.
    unattended = UNATTENDED.set(True)
    with track_commands() as cached:
        for which in due.which:
            profile = due.request.profile.model_copy(update={"horizon": horizon_for(which)})
            # A schedule never runs the paid first pass; the score leaders stand in for it.
            request = without_first_pass(due.request).model_copy(update={"profile": profile})
            try:
                await check_ai_limits(user)
                await make_scheduled_picks(user.id, request, due.keys.anthropic)
            except HTTPException as exc:
                errors.append(f"The {which} picks were not made: {exc.detail}")
            except Exception as exc:  # Recorded for the user, never stopping anyone else's run.
                logger.warning("User %s's %s picks failed: %s", due.user_id, which, exc)
                errors.append(f"The {which} picks were not made: {exc or type(exc).__name__}")
    UNATTENDED.reset(unattended)
    cost = run_cost_micros(time.monotonic() - clock) + cache_cost_micros(cached.sent)
    async with get_sessionmaker()() as session:
        await finish_picks_run(session, due.user_id, " ".join(errors) or None)
        if not user.is_admin:
            await charge_usage(session, user.id, cost, None)
    await usage.flush()


async def run_background_picks(due: DueBackgroundPicks) -> None:
    """Make one user's list asked for in the background, on the keys stored for it, with
    as long as :data:`BACKGROUND_RUN_SECONDS` to gather all the data; record how it went
    and delete the keys. A failure is recorded for the user to see, never raised. On a
    server that bills, its time is charged at Cloud Run's rates, except to the owner's
    account."""
    async with get_sessionmaker()() as session:
        if not await claim_background(session, due.user_id, datetime.now(timezone.utc)):
            return
        user = await get_user(session, due.user_id)
        plans = await load_key_plans(session, due.user_id)
    if user is None or (due.kind == "picks" and due.keys.anthropic is None):
        async with get_sessionmaker()() as session:
            await finish_background(session, due.user_id, None, "No Anthropic key was stored.")
        return
    use_provider_keys(
        replace(
            due.keys,
            restricted_sources=uses_restricted_sources(user),
            admin=user.is_admin,
            user_id=due.user_id,
            plans=plans,
        )
    )
    limit = RUN_LIMIT.set(BACKGROUND_RUN_SECONDS)
    unattended = UNATTENDED.set(True)
    clock = time.monotonic()
    picks_id: str | None = None
    prompt: dict[str, Any] | None = None
    error: str | None = None
    # "The prompt was not made" or "The picks were not made".
    failed = "The prompt was not made" if due.kind == "prompt" else "The picks were not made"
    try:
        with track_commands() as cached:
            if due.kind == "prompt":
                # The same prompt a list made in the app sends, from the same data; no Claude.
                # It holds no database session through the hours it gathers, so the database
                # cannot close one under it (:func:`make_picks_prompt`).
                exported = await make_picks_prompt(user.id, due.request)
                prompt = exported.model_dump(mode="json")
            else:
                assert due.keys.anthropic is not None
                await check_ai_limits(user)
                made = await make_scheduled_picks(
                    user.id, due.request, due.keys.anthropic, handoff=False
                )
                picks_id = None if made.id is None else str(made.id)
    except HTTPException as exc:
        error = f"{failed}: {exc.detail}"
    except Exception as exc:  # Recorded for the user, never stopping anyone else's run.
        logger.warning("User %s's %s in the background failed: %s", due.user_id, due.kind, exc)
        error = f"{failed}: {exc or type(exc).__name__}"
    finally:
        RUN_LIMIT.reset(limit)
        UNATTENDED.reset(unattended)
    cost = run_cost_micros(time.monotonic() - clock) + cache_cost_micros(cached.sent)
    async with get_sessionmaker()() as session:
        await finish_background(session, due.user_id, picks_id, error, prompt)
        if not user.is_admin:
            await charge_usage(session, user.id, cost, None)
    await usage.flush()


async def run_background_picks_due() -> int:
    """Make every list waiting to be made in the background, all at once; return how many
    were started."""
    async with get_sessionmaker()() as session:
        waiting = await due_background(session)
    await asyncio.gather(*(run_background_picks(item) for item in waiting))
    return len(waiting)


# Refreshes run in one-minute bursts (``NIGHTLY_BURSTS``).
#
# A refresh spends almost all its time waiting on Finnhub's limit a minute. Run in bursts,
# each minute's allowance is sent in seconds and the answers are staged in the database
# (:mod:`app.db.refresh_progress`), so the server is busy, and paid, only for those seconds.
# The first burst chooses the listings and takes Tiingo's snapshot, as a refresh run whole
# does as it starts; the bursts then ask Finnhub about the stocks and then the ETFs, in the
# same order and at the same pace. Once they are done, the nightly job finishes the refresh
# (:func:`finish_ready_runs`), exactly as a refresh run whole does: price histories, quotes
# for the securities still unpriced, scores, the user's universe, and their scheduled picks.


def _now() -> datetime:
    """The time now, in UTC; tests replace it with a fake clock."""
    return datetime.now(timezone.utc)


async def _sleep(seconds: float) -> None:
    """Wait ``seconds``; tests replace it to move a fake clock on instead."""
    await asyncio.sleep(seconds)


STALLED: str = (
    "The refresh made no progress for 30 minutes, so it was ended there; your universe "
    "from before was kept, and the next refresh starts over."
)
"""Why a refresh run in bursts that stopped making progress was ended, for its user."""

UNREADABLE_KEYS: str = (
    "Your stored keys could not be read ({error}). Turn the nightly refresh off and on "
    "again in Settings."
)

CHANGED_KEY: str = "changed"
"""Stands for a key the run started on that has since been changed, matching no key."""


def _key_ids(keys: ProviderKeys) -> dict[str, str]:
    """A one-way hash of each stored kind of key in ``keys``, never the key itself."""
    return {
        provider: usage.key_id(secret.get_secret_value())
        for provider in STORED_PROVIDERS
        if (secret := getattr(keys, provider)) is not None
    }


def _running_on(stored: ProviderKeys, key_ids: Mapping[str, str]) -> ProviderKeys:
    """The keys a run started on (``key_ids``), taken from those stored now: a key since
    changed or removed stands as :data:`CHANGED_KEY`, so :func:`stop_reason` stops the run
    rather than let it go on with a key the user withdrew, and a key added since is not
    used."""

    def started_on(provider: str) -> SecretStr | None:
        digest = key_ids.get(provider)
        if digest is None:
            return None
        secret: SecretStr | None = getattr(stored, provider, None)
        if secret is not None and usage.key_id(secret.get_secret_value()) == digest:
            return secret
        return SecretStr(CHANGED_KEY)

    return ProviderKeys(
        finnhub=started_on("finnhub"),
        tiingo=started_on("tiingo"),
        fmp=started_on("fmp"),
        eodhd=started_on("eodhd"),
        alpha_vantage=started_on("alpha_vantage"),
    )


def _stored_choice(choice: Mapping[str, Any] | None) -> tuple[UniverseChoice, PriceLimits]:
    """What a run rebuilds, and its price-history limits, as stored when it started
    (:func:`run_choice`), so a change to the settings partway applies from the next run."""
    choice = choice or {}
    return (
        UniverseChoice(
            universes=tuple(choice.get("universes") or ()),
            custom_symbols=tuple(choice.get("custom_symbols") or ()),
        ),
        dict(choice.get("price_history_limits") or {}),
    )


def _plan_of(chosen: _Chosen, every_etf: bool) -> dict[str, Any]:
    """``chosen`` as stored between bursts."""
    return {
        "listings": [
            [listing.symbol, listing.cik, listing.name, listing.exchange, shares]
            for listing, shares in chosen.listings
        ],
        "index_only": sorted(chosen.index_only),
        "classes": {str(cik): count for cik, count in chosen.classes.items()},
        "added": sorted(chosen.added),
        "added_etfs": list(chosen.added_etfs),
        "notes": list(chosen.notes),
        "every_etf": every_etf,
    }


def _chosen_of(plan: Mapping[str, Any]) -> _Chosen:
    """The listings a run chose, as :func:`_plan_of` stored them."""
    return _Chosen(
        listings=[
            (Listing(symbol=symbol, cik=int(cik), name=name, exchange=exchange), shares)
            for symbol, cik, name, exchange, shares in plan.get("listings", [])
        ],
        index_only=set(plan.get("index_only", [])),
        classes={int(cik): int(count) for cik, count in plan.get("classes", {}).items()},
        added=set(plan.get("added", [])),
        added_etfs=list(plan.get("added_etfs", [])),
        notes=list(plan.get("notes", [])),
    )


def _burst_rate(api_key: str, ceiling: int | None) -> int:
    """The Finnhub requests one burst may send: a minute's share of the key's limit as
    Finnhub last reported it (:data:`FINNHUB_NIGHTLY_SHARE`), lowered to ``ceiling`` after
    Finnhub refused requests at its limit."""
    rate = finnhub_requests_per_minute(api_key, FINNHUB_NIGHTLY_SHARE)
    return rate if ceiling is None else max(1, min(rate, ceiling))


async def _etf_plan(progress: Progress, due: DueRefresh) -> dict[str, Any]:
    """Which ETFs a run asks about, chosen as its stocks are done, as a refresh run whole
    does then: every US ETF on a weekly scan night (one request for Finnhub's list), else
    those already in the user's universe, and the ETFs the user added (one request)."""
    plan = progress.plan or {}
    chosen = _chosen_of(plan)
    found: dict[str, Any] = {"listings": [], "added": [], "notes": [], "scanned": False}
    if plan.get("every_etf"):
        known = await _known_etfs(progress.user_id, due.etfs_scanned_at, progress.started_at)
        async with get_sessionmaker()() as session:
            every_symbol = {listing.symbol for listing, _ in await load_listings(session)}
        listings = await _etf_listings(every_symbol | set(chosen.added_etfs), known)
        found["listed"] = listings is not None
        found["listings"] = [[etf.symbol, etf.name, etf.exchange] for etf in listings or []]
        found["scanned"] = known is None
    if chosen.added_etfs:
        notes: list[str] = []
        added = await _added_etf_listings(chosen.added_etfs, notes)
        found["added"] = [[etf.symbol, etf.name, etf.exchange] for etf in added.values()]
        found["notes"] = notes
    return found


async def _advance(
    progress: Progress,
    run_choice_stored: Mapping[str, Any] | None,
    due: DueRefresh,
    now: datetime,
    staged: list[tuple[str, MetricKind, ProviderScreenMetrics]],
    sent: Mapping[str, int],
) -> None:
    """Advance ``progress`` by one burst at ``now``, adding the metrics found to
    ``staged``: in the first, choose the listings and take Tiingo's snapshot; then ask
    Finnhub about as many of the stocks, and then the ETFs, as one minute allows, counting
    every Finnhub request the burst sent (``sent``, and the metrics asked), so the burst
    stays within the minute.

    Raises:
        RuntimeError: If the SEC first stage has not stored any listings yet, or an index's
            companies could not be read.
        ProviderNotConfiguredError: If the user's Finnhub key is missing or rejected.
    """
    if due.keys.finnhub is None:
        raise ProviderNotConfiguredError("The nightly refresh needs your Finnhub key.")
    api_key = due.keys.finnhub.get_secret_value()
    if progress.stage == "snapshot":
        choice, limits = _stored_choice(run_choice_stored)
        chosen, _ = await _choose(choice)
        progress.snapshot = await _price_snapshot(choice, limits)
        progress.snapshot_at = now if progress.snapshot else None
        progress.snapshot_loaded = True
        progress.plan = _plan_of(chosen, "us_etfs" in choice.universes)
        progress.plan_loaded = True
        progress.remaining = [listing.symbol for listing, _ in chosen.listings]
        progress.stage = "stocks"
    await _recall_plan(api_key, progress)
    asked = 0
    # The ETFs still to ask are set from the plan's ETFs as they are chosen, so ETFs left
    # to ask mean they were chosen, and the plan need not be read to know it.
    etfs_chosen = progress.stage == "etfs" and bool(progress.remaining)
    while progress.stage in ("stocks", "etfs"):
        if progress.stage == "etfs" and not etfs_chosen:
            await _read_plan(progress)
        plan = progress.plan or {}
        if progress.stage == "etfs" and not etfs_chosen:
            etfs_chosen = True
            if "etfs" not in plan:
                etfs = await _etf_plan(progress, due)
                progress.plan = {**plan, "etfs": etfs}
                progress.remaining = [row[0] for row in [*etfs["listings"], *etfs["added"]]]
        if not progress.remaining:
            progress.stage = "etfs" if progress.stage == "stocks" else "finishing"
            continue
        rate = _burst_rate(api_key, progress.ceiling)
        allowance = rate - max(sent.get("finnhub", 0), asked)
        if allowance <= 0:
            break
        kind: MetricKind = "stock" if progress.stage == "stocks" else "etf"
        burst = await fetch_metrics_burst(progress.remaining, kind, allowance, progress.retries)
        asked += len(burst.done) + len(burst.retry)
        staged.extend((symbol, kind, metrics) for symbol, metrics in burst.found.items())
        for symbol in burst.retry:
            progress.retries[symbol] = progress.retries.get(symbol, 0) + 1
        settled = set(burst.done) | set(burst.retry)
        # Those refused at the limit go first next time, as a refresh run whole asks them
        # again after a minute's wait.
        progress.remaining = [
            *burst.retry,
            *(symbol for symbol in progress.remaining if symbol not in settled),
        ]
        if burst.throttled:
            progress.ceiling = throttled_ceiling(rate)
            break
        if not settled:
            break
    if (limit := finnhub_minute_limit(api_key)) is not None:
        if not progress.plan_loaded and limit != progress.stored_limit:
            await _read_plan(progress)
        if progress.plan_loaded and progress.plan is not None:
            progress.plan = {**progress.plan, PLAN_LIMIT: limit}


async def _read_plan(progress: Progress) -> None:
    """Read the run's stored plan into ``progress``, if its burst has not read it yet."""
    if progress.plan_loaded:
        return
    async with get_sessionmaker()() as session:
        progress.plan = await refresh_progress.load_plan(session, progress.run_id)
    progress.plan_loaded = True


async def _recall_plan(api_key: str, progress: Progress) -> None:
    """Make the limit of the run's Finnhub plan known before a burst is sized: as this
    instance knows it, as another shared it through Redis, or as the run's earlier bursts
    stored it. Without any, the burst starts at the free plan's pace and grows to the
    plan's own as soon as Finnhub's first answer reports it."""
    if await recall_finnhub_limit(api_key) is not None:
        return
    if progress.plan_loaded:
        stored = (progress.plan or {}).get(PLAN_LIMIT)
    else:
        stored = progress.stored_limit
    if isinstance(stored, int) and stored > 0:
        note_finnhub_limit(api_key, stored)


async def start_burst_runs(now: datetime | None = None) -> int:
    """Start, in bursts, the refresh of every user whose refresh is due at ``now``: record
    each run as started, with its progress at its first stage, for the bursts to take on.
    Return how many started."""
    now = now or _now()
    async with get_sessionmaker()() as session:
        due = await due_refreshes(session, now)
        for refresh in due:
            run_id = await start_run(
                session,
                refresh.user_id,
                now,
                run_choice(refresh.choice, refresh.price_history_limits),
            )
            await refresh_progress.create(
                session, run_id, refresh.user_id, now, _key_ids(refresh.keys)
            )
    if due:
        await mark_bursts_active()
    return len(due)


BURSTS_ACTIVE_KEY: str = "nightly:bursts-active"
"""The cache key that says refreshes are in progress in bursts, so the once-a-minute tick
reads the database; without it, the tick does nothing, and Neon's compute can sleep."""

BURSTS_ACTIVE_SECONDS: float = 15 * 60
"""How long the mark lasts unless renewed: each tick that finds work renews it, and the
hourly check sets it again if it was lost while a refresh was in progress."""


async def mark_bursts_active() -> None:
    """Mark refreshes as in progress in bursts, for every instance's tick to see."""
    await cache_set(BURSTS_ACTIVE_KEY, "1", BURSTS_ACTIVE_SECONDS)


async def bursts_may_be_active() -> bool:
    """Whether a tick should look in the database for work: refreshes were marked in
    progress, or no shared cache answers to say they were not (without Redis, or while it
    is down), so a refresh never stalls for want of the mark."""
    return await cache_get(BURSTS_ACTIVE_KEY) is not None or not cache_shared()


@dataclass(frozen=True)
class Tick:
    """What one tick did."""

    idle: bool = False
    """Whether it found no refresh in progress without reading the database."""
    bursts: int = 0
    """Bursts it sent."""
    ended: int = 0
    """Refreshes it ended for making no progress."""
    finishing: int = 0
    """Refreshes whose bursts are done, waiting for the nightly job it should start."""


async def tick(now: datetime | None = None) -> Tick:
    """The once-a-minute work of refreshes in bursts: end those that stalled, send a burst
    of each that is due one, and mark those whose bursts are done as waiting for the
    nightly job, which the caller starts once for them all. Nothing is read from the
    database while no refresh is marked in progress (:func:`bursts_may_be_active`)."""
    now = now or _now()
    if not await bursts_may_be_active():
        return Tick(idle=True)
    ended = await end_stalled_runs(now)
    sent = await run_bursts(now)
    async with get_sessionmaker()() as session:
        finishing = await refresh_progress.claim_for_job(session, now)
        in_progress = await refresh_progress.runs_in(session, refresh_progress.STAGES)
    if in_progress:
        await mark_bursts_active()
    return Tick(bursts=sent, ended=ended, finishing=finishing)


def _add_usage(progress: Progress, sent: Mapping[str, int]) -> None:
    """Add the requests counted in ``sent`` to ``progress``'s."""
    for provider, count in sent.items():
        progress.usage[provider] = progress.usage.get(provider, 0) + count


async def _end_run(
    progress: Progress,
    error: str,
    *,
    stopped: bool = False,
    job_micros: int = 0,
) -> None:
    """End a refresh run in bursts as failed with ``error`` (or ``stopped``, saying why),
    keeping the user's universe from before, charging what its bursts (and ``job_micros``
    of the nightly job), its share of the database's time, and its cache commands cost, and
    deleting its progress and staged metrics."""
    cost = burst_cost_micros(progress.burst_seconds) + job_micros
    cost += cache_cost_micros(progress.cache_commands)
    async with get_sessionmaker()() as session:
        cost += await database_run_micros(session, progress.run_id, progress.started_at, _now())
        user = await get_user(session, progress.user_id)
        await finish_run(
            session,
            progress.run_id,
            error=error,
            usage=progress.usage,
            cost_micros=cost,
            stopped=stopped,
        )
        await _charge(session, user, progress.run_id, cost)
        await refresh_progress.clear(session, progress.run_id)
    await usage.flush()


async def run_burst(
    run_id: str, now: datetime | None = None, clock: JobClock | None = None
) -> bool:
    """Send one burst of run ``run_id``'s refresh at ``now``, if it is due one: claim the
    run (:func:`app.db.refresh_progress.claim_burst`), so a burst started less than
    :data:`BURST_SPACING` ago, or one another caller is sending, means nothing is sent;
    check that the user has not stopped the refresh and that its cost has not reached their
    credit; then send one minute's Finnhub allowance and store what came back.

    The burst's time is its share of the time the bursts sent beside it took (``clock``),
    since they share the server. A failure ends the run as failed, keeping the user's
    universe, as for a refresh run whole; a database error leaves the run to the next burst
    once its lease runs out. Return whether the run was claimed.
    """
    now = now or _now()
    async with get_sessionmaker()() as session:
        token = await refresh_progress.claim_burst(session, run_id, now)
        if token is None:
            return False
        progress = await refresh_progress.load_for_burst(session, run_id)
        run = await session.get(UserScreenerRunRecord, run_id, populate_existing=True)
    if progress is None:
        return False
    if run is None or run.status != RUNNING:
        # Ended elsewhere, as when it was taken to have stopped: nothing is left to do.
        async with get_sessionmaker()() as session:
            await refresh_progress.clear(session, run_id)
        return True
    try:
        async with get_sessionmaker()() as session:
            due = await refresh_for(session, progress.user_id)
            running_on = _running_on(due.keys if due else ProviderKeys(), progress.key_ids)
            reason = await stop_reason(session, progress.user_id, running_on)
            user = await get_user(session, progress.user_id)
            plans = await load_key_plans(session, progress.user_id)
            budget = await run_budget(session, progress.user_id)
    except (CredentialsUnavailableError, ValueError) as exc:
        await _end_run(progress, UNREADABLE_KEYS.format(error=exc))
        return True
    if reason is None and budget is not None:
        so_far = (
            burst_cost_micros(progress.burst_seconds)
            + database_cost_micros(max(0.0, (now - progress.started_at).total_seconds()))
            + cache_cost_micros(progress.cache_commands)
        )
        if so_far >= budget:
            reason = OUT_OF_CREDIT
    if reason is not None or due is None:
        logger.info("User %s's nightly refresh was stopped: %s", progress.user_id, reason)
        await _end_run(progress, reason or "The refresh was turned off.", stopped=True)
        return True
    # The keys the run started on alone, with the same data access as the user's own
    # requests; its thousands of price histories are not kept in the user's stored prices.
    due = replace(due, keys=running_on)
    use_provider_keys(
        replace(
            running_on,
            restricted_sources=user is not None and uses_restricted_sources(user),
            user_id=progress.user_id,
            plans=plans,
            store_history=False,
        )
    )
    clock = clock or JobClock()
    counting = clock.start()
    staged: list[tuple[str, MetricKind, ProviderScreenMetrics]] = []
    with usage.track() as sent, track_commands() as cached:
        try:
            await _advance(progress, run.choice, due, now, staged, sent)
        except Exception as exc:
            progress.burst_seconds += clock.stop(counting)
            progress.cache_commands += cached.sent
            _add_usage(progress, sent)
            logger.warning("User %s's nightly refresh failed: %s", progress.user_id, exc)
            await _end_run(progress, str(exc) or type(exc).__name__)
            return True
        except BaseException:
            clock.stop(counting)
            raise
        progress.burst_seconds += clock.stop(counting)
        progress.cache_commands += cached.sent
        progress.bursts += 1
        _add_usage(progress, sent)
    async with get_sessionmaker()() as session:
        saved = await refresh_progress.save_burst(session, progress, token, now, staged)
    if not saved:
        logger.warning(
            "A burst of user %s's refresh outlasted its lease, so another takes it on.",
            progress.user_id,
        )
    await usage.flush()
    return True


async def run_bursts(now: datetime | None = None) -> int:
    """Send a burst of every refresh in progress whose next one is due at ``now``, each in
    its own task, so the keys each sets are visible to it alone; return how many were
    claimed. A burst's unexpected error is logged, and its run is taken on again once its
    lease runs out."""
    now = now or _now()
    async with get_sessionmaker()() as session:
        run_ids = await refresh_progress.runs_in(session, BURST_STAGES)
    # The bursts sent together share the server's time, and its cost.
    clock = JobClock()
    results = await asyncio.gather(
        *(asyncio.create_task(run_burst(run_id, now, clock)) for run_id in run_ids),
        return_exceptions=True,
    )
    for run_id, result in zip(run_ids, results, strict=True):
        if isinstance(result, BaseException):
            logger.warning("A burst of refresh %s failed: %s", run_id, result)
    return sum(1 for result in results if result is True)


async def end_stalled_runs(now: datetime | None = None) -> int:
    """End as failed every refresh in bursts that has made no progress for
    :data:`app.db.refresh_progress.STALLED_AFTER`, as when no burst was sent, keeping its
    user's universe; return how many."""
    now = now or _now()
    ended = 0
    async with get_sessionmaker()() as session:
        run_ids = await refresh_progress.stalled_runs(session, now)
    for run_id in run_ids:
        async with get_sessionmaker()() as session:
            if await refresh_progress.claim_stalled(session, run_id, now) is None:
                continue
            progress = await refresh_progress.load(session, run_id)
        if progress is None:
            continue
        logger.warning("User %s's nightly refresh stalled, so it was ended.", progress.user_id)
        await _end_run(progress, STALLED)
        ended += 1
    return ended


async def _gathered_from(
    progress: Progress, staged: Mapping[str, Mapping[str, ProviderScreenMetrics]]
) -> _Gathered:
    """What a run's bursts gathered, rebuilt from its stored progress and ``staged``
    metrics as a refresh run whole holds them before its finishing stage."""
    plan = progress.plan or {}
    etf_plan: Mapping[str, Any] = plan.get("etfs") or {}
    added = {row[0]: EtfListing(*row) for row in etf_plan.get("added", [])}
    etf_metrics = staged.get("etf", {})
    etf_notes = list(etf_plan.get("notes", []))
    etfs: list[_Etf] = []
    if plan.get("every_etf") and etf_plan.get("listed", True):
        listings = [EtfListing(*row) for row in etf_plan.get("listings", [])]
        etfs = _kept_etfs(listings, {s: m for s, m in etf_metrics.items() if s not in added})
    etfs += _added_etf_results(
        added, {s: m for s, m in etf_metrics.items() if s in added}, etf_notes
    )
    return _Gathered(
        chosen=_chosen_of(plan),
        snapshot=dict(progress.snapshot or {}),
        snapshot_at=progress.snapshot_at,
        provided=await all_in_dollars(staged.get("stock", {})),
        etfs=etfs,
        scanned_etfs=bool(plan.get("every_etf")) and bool(etf_plan.get("scanned")),
        etf_notes=etf_notes,
    )


async def _finish_in_job(progress: Progress, token: str, clock: JobClock) -> None:
    """Finish a refresh whose bursts are done, holding its lease (``token``): read what its
    bursts staged, then do what a refresh run whole does after Finnhub's metrics
    (:func:`_finish`), on the keys it started on, stopping as that does when the user stops
    it or its cost reaches their credit. Record how it went and charge its bursts and its
    share of the job's time; a failure is recorded, never raised."""
    run_id = progress.run_id

    def job_micros() -> int:
        return run_cost_micros(clock.seconds(counting))

    counting = clock.start()
    try:
        async with get_sessionmaker()() as session:
            run = await session.get(UserScreenerRunRecord, run_id, populate_existing=True)
            if run is None or run.status != RUNNING:
                clock.stop(counting)
                await refresh_progress.clear(session, run_id)
                return
            due = await refresh_for(session, progress.user_id)
            running_on = _running_on(due.keys if due else ProviderKeys(), progress.key_ids)
            reason = await stop_reason(session, progress.user_id, running_on)
            user = await get_user(session, progress.user_id)
            plans = await load_key_plans(session, progress.user_id)
            budget = await run_budget(session, progress.user_id)
            staged = await refresh_progress.staged_metrics(session, run_id)
    except (CredentialsUnavailableError, ValueError) as exc:
        await _end_run(
            progress,
            UNREADABLE_KEYS.format(error=exc),
            job_micros=run_cost_micros(clock.stop(counting)),
        )
        return
    except SQLAlchemyError:
        clock.stop(counting)
        raise
    if reason is not None or due is None:
        await _end_run(
            progress,
            reason or "The refresh was turned off.",
            stopped=True,
            job_micros=run_cost_micros(clock.stop(counting)),
        )
        return
    _, limits = _stored_choice(run.choice)
    use_provider_keys(
        replace(
            running_on,
            restricted_sources=user is not None and uses_restricted_sources(user),
            user_id=progress.user_id,
            plans=plans,
            store_history=False,
        )
    )
    bursts_micros = burst_cost_micros(progress.burst_seconds)

    async def at_stage(stage: Stage) -> None:
        async with get_sessionmaker()() as session:
            await refresh_progress.renew(session, run_id, token, _now(), stage)

    async def beat() -> None:
        async with get_sessionmaker()() as session:
            await refresh_progress.renew(session, run_id, token, _now())

    async def work() -> UserRefreshResult:
        gathered = await _gathered_from(progress, staged)
        return await _finish(progress.user_id, progress.started_at, limits, gathered, at_stage)

    with usage.track() as sent, track_commands() as cached:
        try:
            result = await _unless_stopped(
                work(),
                replace(due, keys=running_on),
                lambda: (
                    bursts_micros
                    + job_micros()
                    + _database_so_far(progress.started_at)
                    + cache_cost_micros(progress.cache_commands + cached.sent)
                ),
                budget,
                beat,
            )
        except Exception as exc:
            stopped = isinstance(exc, RefreshStopped)
            if stopped:
                logger.info("User %s's nightly refresh was stopped: %s", progress.user_id, exc)
            else:
                logger.warning("User %s's nightly refresh failed: %s", progress.user_id, exc)
            _add_usage(progress, sent)
            progress.cache_commands += cached.sent
            await _end_run(
                progress,
                str(exc) or type(exc).__name__,
                stopped=stopped,
                job_micros=run_cost_micros(clock.stop(counting)),
            )
            return
        _add_usage(progress, sent)
        progress.cache_commands += cached.sent
    cost = bursts_micros + run_cost_micros(clock.stop(counting))
    cost += cache_cost_micros(progress.cache_commands)
    async with get_sessionmaker()() as session:
        cost += await database_run_micros(session, run_id, progress.started_at, _now())
        if result.scanned_etfs:
            await mark_etfs_scanned(session, progress.user_id, progress.started_at)
        await finish_run(
            session,
            run_id,
            stocks=result.stocks,
            priced=result.priced,
            prices_as_of=result.prices_as_of,
            usage=progress.usage,
            notes=result.notes,
            cost_micros=cost,
        )
        await _charge(session, user, run_id, cost)
        await refresh_progress.clear(session, run_id)
    await usage.flush()
    logger.info(
        "User %s: %d stocks, %d with price history, in %d bursts.",
        progress.user_id,
        result.stocks,
        result.priced,
        progress.bursts,
    )


async def finish_ready_runs(now: datetime | None = None) -> int:
    """Finish every refresh whose bursts are done (``NIGHTLY_REFRESH_CONCURRENCY`` at once,
    sharing the job's time as :class:`JobClock` counts it), and make every user's scheduled
    picks that are due, a user's after their own refresh; return how many were finished.
    A run another job is finishing is left to it."""
    now = now or _now()
    claimed: dict[str, tuple[Progress, str]] = {}
    async with get_sessionmaker()() as session:
        for run_id in await refresh_progress.runs_in(session, FINISHING_STAGES):
            token = await refresh_progress.claim_finishing(session, run_id, now)
            progress = None if token is None else await refresh_progress.load(session, run_id)
            if token is not None and progress is not None:
                claimed[progress.user_id] = (progress, token)
        picks = await due_picks(session, now, set(claimed))
        # Found with the rest, so no other session opens while the refreshes write.
        background = await due_background(session)
    slots = asyncio.Semaphore(get_settings().nightly_refresh_concurrency)
    clock = JobClock()

    async def run(progress: Progress, token: str) -> None:
        async with slots:
            try:
                await _finish_in_job(progress, token, clock)
            except SQLAlchemyError as exc:
                # Left to the next job, once its lease runs out, rather than stopping the
                # others' refreshes and picks.
                logger.warning("User %s's refresh could not finish: %s", progress.user_id, exc)

    finishing = {
        user_id: asyncio.create_task(run(progress, token))
        for user_id, (progress, token) in claimed.items()
    }
    picking = [
        asyncio.create_task(run_scheduled_picks(item, finishing.get(item.user_id)))
        for item in picks
    ]
    await asyncio.gather(
        *finishing.values(), *picking, *(run_background_picks(item) for item in background)
    )
    return len(claimed)


async def refresh_in_bursts(now: datetime | None = None) -> int:
    """Run every due refresh in bursts from here, as on a laptop: start them, send each one
    burst a minute (sleeping between) until their Finnhub stages are done, carrying on any
    left in progress, as after a crash, then finish them and make the scheduled picks due.
    Return how many refreshes started."""
    await end_stalled_runs(_now())
    started = await start_burst_runs(now or _now())
    while True:
        moment = _now()
        await end_stalled_runs(moment)
        await run_bursts(moment)
        async with get_sessionmaker()() as session:
            wake = await refresh_progress.next_burst_at(session)
        if wake is None:
            break
        wait = (wake - _now()).total_seconds()
        await _sleep(min(max(wait, 1.0), BURST_SPACING.total_seconds()))
    await finish_ready_runs(_now())
    return started


async def refresh_due_users(now: datetime | None = None) -> int:
    """Refresh every user whose refresh is due, ``NIGHTLY_REFRESH_CONCURRENCY`` at once,
    and make every user's scheduled picks that are due; return how many refreshes ran.

    With ``NIGHTLY_BURSTS`` on, the refreshes run in bursts from here
    (:func:`refresh_in_bursts`); off, each runs whole, as before.
    """
    now = now or datetime.now(timezone.utc)
    await init_db()
    if get_settings().nightly_bursts:
        return await refresh_in_bursts(now)
    async with get_sessionmaker()() as session:
        due = await due_refreshes(session, now)
        picks = await due_picks(session, now, {refresh.user_id for refresh in due})
        background = await due_background(session)
    slots = asyncio.Semaphore(get_settings().nightly_refresh_concurrency)
    # The refreshes running at each moment share the job's CPU and memory, and its cost.
    clock = JobClock()

    async def run(refresh: DueRefresh) -> None:
        async with slots:
            await refresh_user(refresh, clock=clock)

    # Each refresh is its own task, so the keys it sets are visible to it alone; a user's
    # picks wait for their own refresh in the same job.
    refreshes = {refresh.user_id: asyncio.create_task(run(refresh)) for refresh in due}
    picking = [
        asyncio.create_task(run_scheduled_picks(item, refreshes.get(item.user_id)))
        for item in picks
    ]
    await asyncio.gather(
        *refreshes.values(), *picking, *(run_background_picks(item) for item in background)
    )
    return len(due)


async def _main(command: str = "run") -> None:
    """Run the due refreshes, or with ``finish`` only finish those whose bursts are done,
    and close the database."""
    from app.ai.articles import condense_with_claude, read_with_web_fetch
    from app.data.articles import use_condenser, use_remote_reader

    use_remote_reader(read_with_web_fetch)  # Scheduled picks read articles too.
    use_condenser(condense_with_claude)
    try:
        if command == "finish":
            await init_db()
            await end_stalled_runs()
            count = await finish_ready_runs()
        else:
            count = await refresh_due_users()
    finally:
        await close_database()
    print(f"Refreshed {count} users' own screeners.")


def main(argv: list[str] | None = None) -> None:
    """Command-line entry point: ``run`` (the default) runs the due refreshes, whole or, with
    ``NIGHTLY_BURSTS`` on, in bursts; ``finish`` finishes the refreshes whose bursts are
    done, as the service starts the job to do."""
    parser = argparse.ArgumentParser(description="Refresh users' own screeners.")
    parser.add_argument("command", nargs="?", choices=("run", "finish"), default="run")
    args = parser.parse_args(argv)
    install_log_redaction()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(_main(args.command))


if __name__ == "__main__":
    main()
