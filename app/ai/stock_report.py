"""Claude-written investment theses and risk summaries grounded in fetched market data.

Claude sees only the :class:`~app.models.research.AnalysisContext` and SEC filing
sections it is given, and returns a report through structured outputs (see
:mod:`app.ai.claude`), so the response always validates against
:class:`~app.models.research.InvestmentThesis` or :class:`~app.models.research.RiskSummary`.
:func:`stream_analysis` writes the same report while yielding Claude's reasoning summary
and report text as they arrive.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.ai.claude import Written, stream_structured, write_structured
from app.ai.prompts import SYSTEM_PROMPT, TASKS, render_filings
from app.core.text import listed
from app.models.research import (
    AnalysisContext,
    AnalysisDelta,
    AnalysisKind,
    Filing,
    InvestmentThesis,
    ModelFallback,
    RiskSummary,
)

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic
    from anthropic.types.beta import BetaMessageParam, BetaTextBlockParam


@dataclass(frozen=True)
class WrittenReport:
    """The finished report of a streamed analysis and the model that wrote it."""

    report: InvestmentThesis | RiskSummary
    model: str


def analysis_content(
    context: AnalysisContext, kind: AnalysisKind, filings: list[Filing]
) -> str | list[BetaTextBlockParam]:
    """Build the user turn: filings first, then the task and snapshot.

    Filings are the bulk of the input and identical across requests about the same
    company, so they lead and end in a cache breakpoint.
    """
    request = f"{TASKS[kind]}\n\n<snapshot>\n{context.model_dump_json()}\n</snapshot>"
    if not any(filing.sections for filing in filings):
        return request
    return [
        {
            "type": "text",
            "text": render_filings(filings),
            "cache_control": {"type": "ephemeral"},
        },
        {"type": "text", "text": request},
    ]


def analysis_research_task(context: AnalysisContext, kind: AnalysisKind) -> str:
    """What the web is searched for before a report on one security is written."""
    ticker = context.ticker
    name = f"{ticker.name} ({ticker.symbol})" if ticker.name else ticker.symbol
    what = "an investment thesis" if kind == "thesis" else "a risk summary"
    has = [
        "daily prices and their statistics",
        *(["financial statements and valuation multiples"] if context.fundamentals else []),
        *(["its latest SEC annual and quarterly filings"] if context.filings else []),
        *(
            ["three months of news headlines, the most important read in full"]
            if context.news
            else []
        ),
        *(
            ["analysts' rating counts, earnings surprises, and insider trades"]
            if context.signals
            else []
        ),
        *(["a fund's holdings and costs"] if context.fund else []),
    ]
    sector = f" It is in {ticker.sector}." if ticker.sector else ""
    return (
        f"Today is {context.prices.end:%B %-d, %Y}. The report will be {what} for {name}."
        f"{sector}\n\n"
        f"The tool already has {listed(has)}. It lacks anything newer or outside these: the "
        "latest results and guidance and how they were received, analysts' price targets and "
        "estimate changes, deals, legal or regulatory action, management changes, product "
        "and competitor news, and the outlook for its industry.\n\n"
        f"Search for what bears most on {'owning' if kind == 'thesis' else 'the risks of owning'} "
        "it over the next year."
    )


async def write_analysis(
    context: AnalysisContext,
    kind: AnalysisKind,
    filings: list[Filing] | None = None,
    *,
    client: AsyncAnthropic,
) -> tuple[InvestmentThesis | RiskSummary, str]:
    """Have Claude write a ``kind`` report from ``context``.

    Args:
        context: Market data the report must be grounded in.
        kind: ``"thesis"`` or ``"risk"``.
        filings: SEC filings whose sections are given to Claude alongside ``context``.
        client: The requesting user's client, from :func:`app.ai.claude.anthropic_client`.

    Returns:
        The validated report and the ID of the model that wrote it, which differs from
        the configured model when a declined request fell back to another model.

    Raises:
        AnalysisError: As :func:`app.ai.claude.write_structured` raises its subclasses.
    """
    schema: type[InvestmentThesis | RiskSummary] = (
        InvestmentThesis if kind == "thesis" else RiskSummary
    )
    messages: list[BetaMessageParam] = [
        {"role": "user", "content": analysis_content(context, kind, filings or [])}
    ]
    return await write_structured(SYSTEM_PROMPT, messages, schema, client=client)


async def stream_analysis(
    context: AnalysisContext,
    kind: AnalysisKind,
    filings: list[Filing] | None = None,
    *,
    client: AsyncAnthropic,
) -> AsyncIterator[AnalysisDelta | ModelFallback | WrittenReport]:
    """Have Claude write a ``kind`` report from ``context``, yielding it as it is written.

    Yields summarized reasoning and report text as :class:`AnalysisDelta` fragments, a
    :class:`ModelFallback` if a model declines part-way and another takes over, and
    finally the validated :class:`WrittenReport`. The schema is enforced through
    ``output_config`` and checked once the stream ends.

    Args and errors are as for :func:`write_analysis`; errors are raised from the
    iterator, possibly after fragments have been yielded.
    """
    schema: type[InvestmentThesis | RiskSummary] = (
        InvestmentThesis if kind == "thesis" else RiskSummary
    )
    messages: list[BetaMessageParam] = [
        {"role": "user", "content": analysis_content(context, kind, filings or [])}
    ]
    async for item in stream_structured(SYSTEM_PROMPT, messages, schema, client=client):
        if isinstance(item, Written):
            yield WrittenReport(report=item.output, model=item.model)
        else:
            yield item
