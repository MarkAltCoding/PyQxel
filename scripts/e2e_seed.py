"""Seed a fresh database for the browser tests (``web/e2e``), and write the test account's
API key to the file named on the command line.

The browser tests run the real API on a throwaway SQLite database, with no provider keys,
so they reach no market data provider: the account, a small screened universe, and a
portfolio are stored here instead. Run by ``scripts/e2e-server.sh`` before it starts the
server, with ``DATABASE_URL`` pointing at that database.
"""

import asyncio
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from app.db.checks import save_check, set_automatic, settings_of
from app.db.holdings import replace_holdings
from app.db.picks import save_picks
from app.db.screener import finish_run, replace_universe, start_run
from app.db.session import close_database, get_sessionmaker, init_db
from app.db.users import create_api_key, create_user
from app.models.checks import CheckAdvice, CheckBuy, CheckFlag
from app.stats.checks import EVENT_ADVICE
from app.stats.picks_performance import ends_on
from app.models.picks import (
    Horizon,
    Pick,
    PickOrder,
    PicksContext,
    PicksProfile,
    PicksReport,
    PicksResponse,
    PicksUniverse,
    PicksUsage,
    ModelUsage,
    PlanRisk,
    RiskContribution,
)
from app.models.portfolio import HoldingShares
from app.models.screener import ScreenedStock

EMAIL = "e2e@example.invalid"
"""The test account, on a domain that can never receive mail."""


def stock(symbol: str, rank: int, exchange: str, **metrics: Any) -> ScreenedStock:
    """A screened stock with plausible figures, ``rank`` largest by market cap."""
    fields: dict[str, Any] = {
        "symbol": symbol,
        "name": f"{symbol.title()} Example Inc.",
        "exchange": exchange,
        "cik": 1_000 + rank,
        "sector": "Technology",
        "market_cap_source": "provider",
        "market_cap_rank": rank,
        "price": 100.0,
        "market_cap": 1e12 / rank,
        "avg_dollar_volume": 5e8 / rank,
        "pe_ratio": 10.0 + rank,
    }
    return ScreenedStock(**(fields | metrics))


UNIVERSE = [
    stock("ALFA", 1, "Nasdaq", sector="Technology"),
    stock("ALFB", 1, "Nasdaq", name="Alfa Example Inc.", avg_dollar_volume=1e8),
    stock("BRAVO", 2, "NYSE", sector="Finance", pe_ratio=8.0),
    stock("CHARL", 3, "Nasdaq", sector="Health Care", pe_ratio=40.0),
    stock("DELTA", 4, "NYSE", sector="Energy"),
]
"""Two companies on Nasdaq, the first in two share classes (ALFA and ALFB), and two on
the NYSE, largest first."""


def picks() -> PicksResponse:
    """A list of Claude's picks as the app stores one, so the pages that show picks have
    some without calling Claude: two from the universe, and a fund outside it."""

    def pick(symbol: str, kind: str, weight: float, order: PickOrder | None = None) -> Pick:
        return Pick(
            order=order,
            symbol=symbol,
            name=f"{symbol.title()} Example Inc.",
            kind=kind,  # type: ignore[arg-type]
            conviction="medium",
            weight=weight,
            thesis=f"{symbol} is cheap for its growth.",
            risk="Its growth could slow.",
            entry="Buy at market.",
            exit="Look again at the end of the period.",
        )

    profile = PicksProfile(horizon=Horizon(months=6), risk_tolerance="moderate", amount=10_000)
    limit = PickOrder(
        order_type="limit",
        limit_price=48.25,
        time_in_force="gtc",
        good_for_days=3,
        if_unfilled="skip",
        stop_loss=42.0,
        cancel_after=date(2026, 11, 13),
    )
    picked = [
        pick("BRAVO", "stock", 0.5, limit),
        pick("CHARL", "stock", 0.3),
        pick("BNDX", "etf", 0.2),
    ]
    return PicksResponse(
        report=PicksReport(
            headline="Cheap growth, with a bond fund to steady it.",
            market_view="Leadership is narrow.",
            approach="Weighted by conviction for a six-month hold.",
            picks=picked,
            passed_over=["ALFA: priced for more than it delivers."],
            considerations=["Short-term gains are taxed as income."],
            data_limitations=["No news."],
        ),
        securities=[stock for stock in UNIVERSE if stock.symbol in ("BRAVO", "CHARL")],
        # Above the moderate target, so the page says by how much and what adds the most.
        plan_risk=PlanRisk(
            volatility=0.19,
            beta=1.05,
            target=0.16,
            contributors=[
                RiskContribution(symbol="BRAVO", share=0.7),
                RiskContribution(symbol="CHARL", share=0.28),
            ],
            days=252,
            as_of=date(2026, 11, 10),
        ),
        context=PicksContext(
            profile=profile,
            horizon=profile.horizon.label,
            horizon_weeks=round(profile.horizon.total_weeks, 1),
            today=date(2026, 11, 10),
            universe=PicksUniverse(
                securities=len(UNIVERSE), own=False, prices_as_of=date(2026, 11, 10), has_etfs=False
            ),
            candidates=[],
        ),
        model="claude-opus-5-5",
        generated_at=datetime(2026, 11, 10, 12, tzinfo=timezone.utc),
        usage=PicksUsage(
            models=[
                ModelUsage(
                    model="claude-opus-5-5",
                    requests=2,
                    input_tokens=300_000,
                    output_tokens=40_000,
                    web_searches=20,
                    dollars=2.2,
                )
            ],
            dollars=2.2,
        ),
    )


async def seed(key_file: Path) -> None:
    """Create the account, its portfolio, a list of Claude's picks, and the shared
    universe; write the key."""
    await init_db()
    async with get_sessionmaker()() as session:
        user = await create_user(session, EMAIL)
        # A sign-in key, signed in just now, as a browser's would be: turning two-factor
        # sign-in on needs a recent sign-in, which a script's key never is.
        issued = await create_api_key(session, user.id, "e2e", signed_in_with="email")
        await replace_holdings(
            session,
            user.id,
            [HoldingShares(symbol="ALFA", shares=3.5), HoldingShares(symbol="BRAVO", shares=10)],
        )
        # A second account, so picks can be made for several accounts together.
        await replace_holdings(
            session, user.id, [HoldingShares(symbol="CHARL", shares=4)], 2, "Retirement"
        )
        await replace_universe(session, UNIVERSE)
        saved = await save_picks(session, user.id, "seeded", picks(), "claude-opus-5-5", "medium")
        assert saved.id is not None
        # Automatic checks on, with an evening that flagged an exit and an event, after a
        # Claude check (saved first, so the automatic one is the newest, whose notice shows).
        await set_automatic(session, user.id, saved.id, ends_on(saved), True, date(2026, 11, 10))
        await save_check(
            session,
            user.id,
            str(saved.id),
            date(2026, 11, 11),
            "claude",
            [],
            summary="Most of the list holds up; BRAVO's case has weakened.\n"
            "Main developments:\n- BRAVO cut its guidance.\n- CHARL won a hospital contract.\n"
            "What to watch:\n- BRAVO's reset guidance\n- what CHARL's 8-K says",
            model="claude-opus-5-5",
            effort="high",
            advice=[
                CheckAdvice(symbol="ALFA", action="keep", reason="Its results beat estimates."),
                CheckAdvice(
                    symbol="BRAVO",
                    action="trim",
                    reason="Its guidance was cut, though the thesis holds.",
                    target_weight=0.1,
                ),
            ],
            buys=[
                CheckBuy(
                    symbol="CHARL",
                    kind="add_to_pick",
                    weight=0.05,
                    reason="Its contract news supports it, and $30 leaves room to its target.",
                    order=PickOrder(
                        order_type="limit",
                        limit_price=30.0,
                        time_in_force="gtc",
                        if_unfilled="skip",
                        cancel_after=date(2026, 11, 13),
                        stop_loss=27.0,
                        take_profit=36.0,
                    ),
                )
            ],
            next_picks_note="Keep ALFA past the period while it holds $40.\n"
            "Do not buy BRAVO back before its guidance is reset.",
        )
        await save_check(
            session,
            user.id,
            str(saved.id),
            date(2026, 11, 12),
            "automatic",
            [
                CheckFlag(
                    kind="filing",
                    symbol="CHARL",
                    title="Filed an 8-K with the SEC on Thu, Nov 12",
                    detail="Auditor changed",
                    day=date(2026, 11, 12),
                    url="https://www.sec.gov/example-8k",
                    key="filing:CHARL:seeded",
                    serious=True,
                ),
                CheckFlag(
                    kind="stop_loss",
                    symbol="BRAVO",
                    title="Reached its stop-loss on Thu, Nov 12",
                    detail="Sold at $42.00 by the plan's stop-loss.",
                    day=date(2026, 11, 12),
                    key="stop_loss:BRAVO:2026-11-12",
                ),
                CheckFlag(
                    kind="news",
                    symbol="CHARL",
                    title="Charl wins a hospital contract",
                    detail="Example Wire",
                    day=date(2026, 11, 12),
                    key="news:CHARL:seeded",
                ),
            ],
            summary="A serious filing for CHARL; BRAVO reached its stop-loss on Thu, Nov 12; "
            "2 events for CHARL. " + EVENT_ADVICE,
        )
        checked = await settings_of(session, user.id, saved.id)
        assert checked is not None
        checked.checked_through = checked.priced_through = date(2026, 11, 12)
        await session.commit()
        run_id = await start_run(session)
        await finish_run(
            session, run_id, stocks=len(UNIVERSE), prices_as_of=date(2026, 11, 10), licensed=True
        )
    await close_database()
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.write_text(issued.key)


if __name__ == "__main__":
    asyncio.run(seed(Path(sys.argv[1])))
