"""Version 1 API router that groups every v1 endpoint module."""

from fastapi import APIRouter

from app.api.v1.endpoints import (
    account,
    alternative,
    backtest,
    billing,
    checks,
    factors,
    follow,
    fundamentals,
    linked_accounts,
    markets,
    metrics,
    news,
    peers,
    picks,
    portfolio,
    quotes,
    research,
    saved,
    screener,
    search,
    signals,
    stocks,
    strategy_assistant,
    two_factor,
    usage,
)

api_router = APIRouter()
api_router.include_router(account.router, prefix="/me", tags=["account"])
api_router.include_router(two_factor.router, prefix="/me/two-factor", tags=["account"])
api_router.include_router(linked_accounts.router, prefix="/me/linked-accounts", tags=["account"])
api_router.include_router(billing.router, prefix="/me/billing", tags=["billing"])
api_router.include_router(saved.router, prefix="/me/saved", tags=["account"])
api_router.include_router(stocks.router, prefix="/stocks", tags=["stocks"])
api_router.include_router(research.router, prefix="/stocks", tags=["research"])
api_router.include_router(research.results_router, prefix="/analyses", tags=["research"])
api_router.include_router(backtest.router, prefix="/stocks", tags=["backtest"])
api_router.include_router(factors.router, prefix="/stocks", tags=["factors"])
api_router.include_router(fundamentals.router, prefix="/stocks", tags=["fundamentals"])
api_router.include_router(news.router, prefix="/stocks", tags=["news"])
api_router.include_router(signals.router, prefix="/stocks", tags=["signals"])
api_router.include_router(metrics.router, prefix="/stocks", tags=["metrics"])
api_router.include_router(peers.router, prefix="/stocks", tags=["peers"])
api_router.include_router(alternative.router, prefix="/stocks", tags=["alternative data"])
api_router.include_router(markets.router, prefix="/markets", tags=["markets"])
api_router.include_router(backtest.results_router, prefix="/backtests", tags=["backtest"])
api_router.include_router(
    strategy_assistant.router, prefix="/backtests/assistant", tags=["backtest"]
)
api_router.include_router(portfolio.router, prefix="/portfolio", tags=["portfolio"])
# Before the picks routes, so /picks/checks/keys and /picks/follow are never read as a
# list's ID.
api_router.include_router(checks.router, prefix="/picks", tags=["picks"])
api_router.include_router(follow.router, prefix="/picks", tags=["picks"])
api_router.include_router(picks.router, prefix="/picks", tags=["picks"])
api_router.include_router(search.router, prefix="/search", tags=["search"])
api_router.include_router(screener.router, prefix="/screener", tags=["screener"])
api_router.include_router(quotes.router, prefix="/ws", tags=["quotes"])
api_router.include_router(usage.router, prefix="/usage", tags=["usage"])
