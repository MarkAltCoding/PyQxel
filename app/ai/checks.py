"""Claude checks of a run of Claude's Picks: Claude reads the holdings' news, filings, and
earnings against each pick's "what would prove it wrong" and advises keep, trim, or sell."""

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import TYPE_CHECKING

from app.ai.claude import Written, stream_structured, write_structured
from app.ai.external import render_prompt
from app.ai.picks import FACT_COLUMNS, candidates_table
from app.ai.prompts import CHECK_SYSTEM_PROMPT, CHECK_TASK
from app.models.checks import CheckAdvice, CheckBuy, CheckContext, ClaudeCheckReport
from app.models.research import AnalysisDelta, ModelFallback
from app.stats.picks_orders import sessions_after, settle_order

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic
    from anthropic.types.beta import BetaMessageParam


def check_messages(context: CheckContext) -> list[BetaMessageParam]:
    """The request: the task, the snapshot without the figures, then the figures as a
    table, as Claude's Picks give their candidates."""
    snapshot = context.model_dump_json(exclude={"figures"})
    content = f"{CHECK_TASK}\n\n<snapshot>\n{snapshot}\n</snapshot>"
    if context.figures:
        table = candidates_table(context.figures, FACT_COLUMNS)
        content += f"\n\n<holding_figures>\n{table}\n</holding_figures>"
    return [{"role": "user", "content": content}]


def check_prompt(context: CheckContext, web_search: bool = False) -> str:
    """The whole prompt a check is written from, as it is pasted outside the app."""
    return render_prompt(
        CHECK_SYSTEM_PROMPT, check_messages(context), ClaudeCheckReport, web_search
    )


def settle_check(context: CheckContext, report: ClaudeCheckReport) -> ClaudeCheckReport:
    """``report`` with advice on holdings still held alone, one entry each, in the state's
    order: advice on anything else is dropped, a holding left out is kept, and a trim
    whose target is missing or not below the holding's share now is kept. Its buys are
    settled by :func:`_settle_buys`. Its note for the next list is kept only when the
    check was asked for one (``context.for_next_picks``)."""
    # A pick and a check's buy of it are one holding: one piece of advice covers both.
    held = list({h.symbol: h for h in context.state.holdings if h.status == "held"}.values())
    shares: dict[str, float] = {}
    for h in context.state.holdings:
        if h.status == "held":
            shares[h.symbol] = shares.get(h.symbol, 0.0) + h.share
    given = {item.symbol.upper(): item for item in report.advice}
    advice: list[CheckAdvice] = []
    for holding in held:
        item = given.get(holding.symbol.upper())
        if item is None:
            item = CheckAdvice(
                symbol=holding.symbol, action="keep", reason="The check gave no advice on it."
            )
        elif item.action == "trim" and (
            item.target_weight is None or item.target_weight >= shares[holding.symbol]
        ):
            item = item.model_copy(update={"action": "keep", "target_weight": None})
        elif item.action != "trim":
            item = item.model_copy(update={"target_weight": None})
        advice.append(item.model_copy(update={"symbol": holding.symbol}))
    note = (report.next_picks_note or "").strip() if context.for_next_picks else ""
    return report.model_copy(
        update={
            "developments": _items(report.developments, MAX_DEVELOPMENTS),
            "watch": _items(report.watch, MAX_WATCH),
            "advice": advice,
            "buys": _settle_buys(context, advice, report.buys),
            "next_picks_note": note or None,
        }
    )


MAX_DEVELOPMENTS: int = 4
"""The most main developments a check's summary keeps."""

MAX_WATCH: int = 6
"""The most things to watch a check's summary keeps."""

DEVELOPMENTS_HEADING: str = "Main developments:"
"""The line above a check's main developments in its stored summary."""

WATCH_HEADING: str = "What to watch:"
"""The line above what a check says to watch in its stored summary."""


def _items(items: list[str], most: int) -> list[str]:
    """``items`` on one line each, without a list mark Claude may have added, empty ones
    dropped, the first ``most`` kept."""
    kept: list[str] = []
    for item in items:
        text = " ".join(item.split()).lstrip("-–—•* ").strip()
        if text:
            kept.append(text)
    return kept[:most]


def check_summary(report: ClaudeCheckReport) -> str:
    """The text a settled check's summary is stored as: its overview, then its main
    developments and what to watch, each under its heading line with an item on each line
    starting with "- ". The web draws these as lists (``web/src/lib/checkSummary.ts``),
    and the handoff and older apps read the same text."""
    lines = [" ".join(report.summary.split())]
    for heading, items in (
        (DEVELOPMENTS_HEADING, report.developments),
        (WATCH_HEADING, report.watch),
    ):
        if items:
            lines += [heading, *(f"- {item}" for item in items)]
    return "\n".join(line for line in lines if line)


MIN_BUY_WEIGHT: float = 0.005
"""The smallest buy kept, as a share of the run's money; less is left in cash."""


def _settle_buys(
    context: CheckContext, advice: list[CheckAdvice], buys: list[CheckBuy]
) -> list[CheckBuy]:
    """``buys`` kept only for what the context offers, as the kind it offers it, one each,
    their weights cut in proportion to fit the money the sales and trims free plus the
    cash on hand, and each order settled as a list's buy orders are (``settle_order``),
    for the next session or later, ending with the holding period."""
    offers = {offer.symbol.upper(): offer for offer in context.offers}
    shares: dict[str, float] = {}
    for h in context.state.holdings:
        if h.status == "held":
            shares[h.symbol] = shares.get(h.symbol, 0.0) + h.share
    freed = context.state.cash
    for item in advice:
        share = shares.get(item.symbol, 0.0)
        if item.action == "sell":
            freed += share
        elif item.action == "trim" and item.target_weight is not None:
            freed += max(0.0, share - item.target_weight)
    kept: dict[str, CheckBuy] = {}
    for buy in buys:
        symbol = buy.symbol.upper()
        offer = offers.get(symbol)
        if offer is None or symbol in kept or buy.weight < MIN_BUY_WEIGHT:
            continue
        kept[symbol] = buy.model_copy(update={"symbol": symbol, "kind": offer.kind})
    wanted = sum(buy.weight for buy in kept.values())
    scale = min(1.0, freed / wanted) if wanted > 0 else 0.0
    first = sessions_after(context.today + timedelta(days=1), 1)
    last = max(first, context.state.ends_on)
    settled: list[CheckBuy] = []
    for symbol, buy in kept.items():
        weight = round(buy.weight * scale, 4)
        if weight < MIN_BUY_WEIGHT:
            continue
        order = settle_order(buy.order, offers[symbol].price, first, last)
        settled.append(buy.model_copy(update={"weight": weight, "order": order}))
    return settled


async def write_check(
    context: CheckContext, *, client: AsyncAnthropic
) -> tuple[ClaudeCheckReport, str]:
    """Have Claude check the run in ``context``; return its answer and model."""
    return await write_structured(
        CHECK_SYSTEM_PROMPT, check_messages(context), ClaudeCheckReport, client=client
    )


async def stream_check(
    context: CheckContext, *, client: AsyncAnthropic
) -> AsyncIterator[AnalysisDelta | ModelFallback | Written[ClaudeCheckReport]]:
    """Stream :func:`write_check`, as :func:`app.ai.claude.stream_structured` does."""
    async for item in stream_structured(
        CHECK_SYSTEM_PROMPT, check_messages(context), ClaudeCheckReport, client=client
    ):
        yield item
