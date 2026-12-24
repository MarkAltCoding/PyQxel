"""Claude-written reviews of a saved portfolio, grounded in its risk statistics."""

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from app.ai.claude import Written, stream_structured, write_structured
from app.ai.picks import (
    COLUMNS,
    FACT_COLUMNS,
    candidates_table,
    competitors_section,
    lined_json,
    ranked_columns,
)
from app.ai.prompts import PORTFOLIO_SYSTEM_PROMPT, PORTFOLIO_TASK
from app.core.text import listed
from app.models.portfolio_analysis import PortfolioContext, PortfolioReview
from app.models.research import AnalysisDelta, ModelFallback

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic
    from anthropic.types.beta import BetaMessageParam


def review_messages(context: PortfolioContext) -> list[BetaMessageParam]:
    """The request: the task, the snapshot without the holdings' screener figures or the
    screener candidates, in short lines (:func:`~app.ai.picks.lined_json`), then each as a
    table, as Claude's Picks give their candidates."""
    snapshot = lined_json(
        context.model_dump(
            mode="json",
            exclude={"holding_figures", "screener_candidates", "competitor_figures"},
        )
    )
    content = f"{PORTFOLIO_TASK}\n\n<snapshot>\n{snapshot}\n</snapshot>"
    if context.holding_figures:
        table = candidates_table(context.holding_figures, FACT_COLUMNS)
        content += f"\n\n<holding_figures>\n{table}\n</holding_figures>"
    if context.screener_candidates:
        table = candidates_table(
            context.screener_candidates,
            ranked_columns(context.screener_candidates, COLUMNS),
        )
        content += f"\n\n<screener_candidates>\n{table}\n</screener_candidates>"
    content += competitors_section(context.competitor_figures)
    return [{"role": "user", "content": content}]


RESEARCHED_HOLDINGS: int = 12
"""Most holdings, largest first, the web search for a review is pointed at."""


def review_research_task(context: PortfolioContext) -> str:
    """What the web is searched for before a portfolio is reviewed: news on its largest
    holdings, and the backdrop for the person's horizon. This request reads pages anyone can
    write, so it is not told what the holdings are worth or how much of each is held."""
    held = sorted((h for h in context.holdings if not h.cash), key=lambda h: -(h.weight or 0.0))[
        :RESEARCHED_HOLDINGS
    ]
    names = [f"{h.symbol}{f' ({h.name})' if h.name else ''}" for h in held]
    horizon = context.profile.horizon_years
    lines = [
        f"Today is {context.portfolio.end:%B %-d, %Y}. The report will review a person's "
        "investment portfolio and recommend what to buy, sell, and hold"
        + (f", for money needed in about {horizon:g} years" if horizon else "")
        + ".",
        f"Its largest holdings, largest first, are {listed(names)}.",
        "The tool already has each holding's prices, volatility, drawdowns, and "
        "correlations, what each fund holds, each stock's valuation, margins, growth, "
        "momentum, and next earnings date from its screener, the week's market, deal, "
        "currency, and crypto headlines, and recent headlines, full articles, and SEC "
        "filings, chosen for the holding period, of "
        f"{len(context.holding_events)} of the holdings, analysts' rating counts and "
        "earnings surprises for some of them, and the Treasury yield curve, inflation, "
        "and jobs figures. It has no analysts' price targets or estimate revisions.",
        "Search for recent news that bears on keeping, adding to, or selling the largest "
        "holdings (results and guidance, analyst actions, deals, legal or regulatory "
        "trouble, a fund's changes), and for the market and economic backdrop: interest "
        "rates and the Federal Reserve, inflation, and what is leading or lagging.",
    ]
    if context.profile.notes:
        lines.append(f"The person added: {context.profile.notes}")
    return "\n\n".join(lines)


async def write_portfolio_review(
    context: PortfolioContext, *, client: AsyncAnthropic
) -> tuple[PortfolioReview, str]:
    """Have Claude review the portfolio in ``context``; return the review and its model.

    Errors are as for :func:`app.ai.claude.write_structured`.
    """
    return await write_structured(
        PORTFOLIO_SYSTEM_PROMPT, review_messages(context), PortfolioReview, client=client
    )


async def stream_portfolio_review(
    context: PortfolioContext, *, client: AsyncAnthropic
) -> AsyncIterator[AnalysisDelta | ModelFallback | Written[PortfolioReview]]:
    """Stream :func:`write_portfolio_review`, as :func:`app.ai.claude.stream_structured` does."""
    async for item in stream_structured(
        PORTFOLIO_SYSTEM_PROMPT, review_messages(context), PortfolioReview, client=client
    ):
        yield item
