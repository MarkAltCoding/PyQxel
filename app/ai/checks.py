"""Claude checks of a run of Claude's Picks: Claude reads the holdings' news, filings, and
earnings against each pick's "what would prove it wrong" and advises keep, trim, or sell."""

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from app.ai.claude import Written, stream_structured, write_structured
from app.ai.external import render_prompt
from app.ai.picks import FACT_COLUMNS, candidates_table
from app.ai.prompts import CHECK_SYSTEM_PROMPT, CHECK_TASK
from app.models.checks import CheckAdvice, CheckContext, ClaudeCheckReport
from app.models.research import AnalysisDelta, ModelFallback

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
    whose target is missing or not below the holding's share now is kept."""
    held = [h for h in context.state.holdings if h.status == "held"]
    given = {item.symbol.upper(): item for item in report.advice}
    advice: list[CheckAdvice] = []
    for holding in held:
        item = given.get(holding.symbol.upper())
        if item is None:
            item = CheckAdvice(
                symbol=holding.symbol, action="keep", reason="The check gave no advice on it."
            )
        elif item.action == "trim" and (
            item.target_weight is None or item.target_weight >= holding.share
        ):
            item = item.model_copy(update={"action": "keep", "target_weight": None})
        elif item.action != "trim":
            item = item.model_copy(update={"target_weight": None})
        advice.append(item.model_copy(update={"symbol": holding.symbol}))
    return report.model_copy(update={"advice": advice})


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
