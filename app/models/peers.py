"""A stock beside a few named competitors: the peer table of the Stock page and reports."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

PeerReason = Literal["industry", "finnhub", "fmp"]
"""Why a company is in the table: it is in the same industry and of a similar size in the
screener, or Finnhub or Financial Modeling Prep lists it as a peer."""


class ListedPeer(BaseModel):
    """A company a provider lists as a stock's peer."""

    symbol: str
    name: str | None = None
    market_cap: float | None = Field(default=None, description="In US dollars, if given.")


def us_peer_symbol(symbol: str) -> str | None:
    """``symbol`` as PyQxel names a US listing, share classes with a dash (Finnhub writes
    ``BRK.B``), or ``None`` for a listing abroad, which carries an exchange suffix."""
    symbol = symbol.strip().upper()
    if not symbol or symbol.startswith("^"):
        return None
    head, _, tail = symbol.partition(".")
    if tail and len(tail) == 1:
        return f"{head}-{tail}"
    return None if tail else symbol


FiguresSource = Literal["screener", "finnhub", "fmp", "none"]
"""Where a row's figures come from: the stored screener, Finnhub's key metrics on the
user's key, only FMP's market cap when neither has the company, or nowhere."""


class PeerRow(BaseModel):
    """One company's key figures, the stock's own or a peer's. Ratios are decimals and
    market caps are in US dollars; any figure may be null when its source has none."""

    symbol: str
    name: str | None = None
    subject: bool = Field(default=False, description="Whether this is the stock itself.")
    reasons: list[PeerReason] = Field(
        default_factory=list, description="Why it is a peer; empty for the stock itself."
    )
    source: FiguresSource = Field(description="Where the figures come from.")
    market_cap: float | None = None
    pe_ratio: float | None = Field(
        default=None, description="Price over the last year's earnings; null after a loss."
    )
    price_to_sales: float | None = None
    ev_to_ebitda: float | None = None
    revenue_growth: float | None = Field(
        default=None, description="Last twelve months' revenue over the year before, less one."
    )
    earnings_growth: float | None = Field(
        default=None,
        description="Last twelve months' net income (the screener) or earnings per share "
        "(Finnhub) over the year before, less one.",
    )
    gross_margin: float | None = None
    operating_margin: float | None = None
    net_margin: float | None = None
    return_on_equity: float | None = None
    return_6m: float | None = Field(
        default=None, description="Price return over six months (the screener's)."
    )
    return_1y: float | None = Field(
        default=None, description="Price return over 52 weeks (Finnhub's)."
    )
    volatility: float | None = Field(
        default=None, description="Annualized volatility of daily returns over a year."
    )
    beta: float | None = Field(default=None, description="Sensitivity to the market's moves.")


class PeerTable(BaseModel):
    """A stock and a few of its competitors, with the figures that compare them.

    Peers are those Finnhub and Financial Modeling Prep list, then the screener's stocks in
    the same industry nearest in market cap. Figures come from the stored screener where it
    has the company, which costs no request, else from Finnhub's key metrics.
    """

    symbol: str
    industry: str | None = Field(default=None, description="The stock's industry, if known.")
    rows: list[PeerRow] = Field(description="The stock first, then its peers, largest first.")
    screener_as_of: date | None = Field(
        default=None, description="Date of the closes the screener's figures use."
    )
    notice: str | None = Field(
        default=None, description="What is missing and why, in words; null when nothing is."
    )
