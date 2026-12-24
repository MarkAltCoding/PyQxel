"""Which US-listed companies are foreign, and the currency each reports in.

Finnhub gives a foreign company's analyst estimates, earnings per share, dividends, and
enterprise value in the currency it reports in, with nothing in the answer to say so:
Kaspi.kz's revenue estimate of 1.2 trillion is in tenge, not dollars. Each per-share figure
may also be for one share of the home listing, where one US share (an ADR) may stand for
several. (Checked against a free key for 45 companies, December 24, 2026.)

The companies' own filings, which the screener's weekly rebuild stores, say which companies
are foreign and what they report in, so telling them apart needs no request.
"""

import logging
import time
from collections.abc import Iterable

from sqlalchemy.exc import SQLAlchemyError

from app.db.session import get_sessionmaker

logger = logging.getLogger(__name__)

REMEMBERED_SECONDS: float = 6 * 60 * 60
"""How long a company's reporting currency is kept in memory."""

_memory: dict[str, tuple[float, str | None]] = {}
"""Symbol -> (time read, a foreign company's reporting currency; ``None`` for one that is
not known to be foreign). As many entries as there are US listings, at most."""


def clear_memory() -> None:
    """Forget the reporting currencies kept in process memory."""
    _memory.clear()


async def foreign_currencies(symbols: Iterable[str]) -> dict[str, str]:
    """The reporting currency of each of ``symbols``' companies that is foreign: that files
    with the SEC as a foreign private issuer, some of which report in dollars, or reports
    in another currency. A company left out is a US one, or has no stored filings."""
    from app.db.screener import reporting_currencies  # It imports modules that import this.

    now = time.monotonic()
    wanted = {symbol.strip().upper() for symbol in symbols}
    unread = [
        symbol
        for symbol in wanted
        if symbol not in _memory or now - _memory[symbol][0] >= REMEMBERED_SECONDS
    ]
    if unread:
        try:
            async with get_sessionmaker()() as session:
                found = await reporting_currencies(session, unread)
        except (SQLAlchemyError, OSError) as exc:
            logger.error("Could not read which companies are foreign: %s", exc)
            found = None
        if found is not None:
            _memory.update({symbol: (now, found.get(symbol)) for symbol in unread})
    known = {symbol: _memory[symbol][1] for symbol in wanted if symbol in _memory}
    return {symbol: currency for symbol, currency in known.items() if currency is not None}
