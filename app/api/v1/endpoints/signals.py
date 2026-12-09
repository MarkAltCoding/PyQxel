"""Signals routes: analyst ratings, earnings results and dates, and insider trades from
Finnhub and the user's other keys."""

from fastapi import APIRouter, HTTPException, status

from app.core.clock import market_today
from app.api.v1.endpoints.stocks import Symbol
from app.data.fetcher import ProviderNotConfiguredError
from app.data.signals import fetch_signals
from app.models.signals import MarketSignals
from app.stats.signals import summarize_signals

router = APIRouter()


@router.get(
    "/{symbol}/signals",
    response_model=MarketSignals,
    summary="Analyst ratings, earnings, and insider trades",
)
async def get_signals(symbol: Symbol) -> MarketSignals:
    """Return what analysts, earnings, and insiders say about ``symbol``.

    ``recommendations`` counts analysts' ratings by month, ``earnings`` compares the last
    quarters' reported EPS with the estimate, ``next_earnings`` gives the next report
    within three months, ``insiders`` totals the last 90 days of open-market purchases
    and sales filed on Form 4, the newest of which are listed in ``insider_trades``, and
    ``insider_sentiment`` gives Finnhub's monthly share purchase ratio for the last year.

    Fetched on your own Finnhub key (``X-Finnhub-Key``), whose free plan covers US
    companies, and reused for six hours. A part Finnhub cannot supply, or every part
    without a Finnhub key, comes from your other keys where they give it: Financial
    Modeling Prep (ratings, earnings, and price target, free for large companies; insider
    trades on a paid plan), Alpha Vantage (earnings and the next report date free, insider
    trades free; ratings and price target on a paid plan), and EODHD (paid plans);
    ``sources`` names who supplied any part. A part no key supplies is left empty and named
    in ``notice``. ``price_target`` is analysts' consensus target. Returns 403 without any
    key that gives signals.
    """
    try:
        signals = await fetch_signals(symbol, market_today())
    except ProviderNotConfiguredError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return summarize_signals(signals)
