"""Claude's Picks: the securities Claude would buy and hold for a period, chosen from the
screener's candidates."""

import csv
import io
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from html import escape
from typing import TYPE_CHECKING

from app.ai.claude import Written, stream_structured, write_structured
from app.ai.prompts import (
    BACKDROP_NOTE,
    CASE_AGAINST,
    MISSING_DATA_NOTE,
    PICKS_SYSTEM_PROMPT,
    PICKS_TASK,
    REBUILD_TASK,
    RECURRING_TASK,
)
from app.core.config import get_settings
from app.core.text import inert, listed
from app.models.first_pass import FirstPassResult
from app.models.picks import (
    MissingData,
    PickCandidate,
    PicksAnswer,
    PicksContext,
    PicksReport,
    ScreenerFacts,
)
from app.models.research import AnalysisDelta, ModelFallback
from app.models.web import MAX_FINDINGS
from app.models.screener import ScreenMetrics
from app.models.security_facts import CandidateEvents
from app.stats.evidence import short_summary

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic
    from anthropic.types.beta import BetaMessageParam

METRIC_COLUMNS: tuple[str, ...] = tuple(ScreenMetrics.model_fields)
"""The screening metrics, in the order the candidates table lists them."""

SIGNAL_COLUMNS: tuple[str, ...] = (
    "analyst_buy", "analyst_hold", "analyst_sell", "analyst_buy_change", "eps_surprise",
    "eps_beats", "insider_net_value", "insider_buy_value", "insider_sell_value",
    "insider_buyers",
)  # fmt: skip
"""Analysts' ratings, earnings surprises, and insiders' trading, from Finnhub, for the
stocks whose signals were fetched; empty for the rest."""

SECTOR_PERCENTILE_COLUMNS: tuple[str, ...] = tuple(
    field for field in PickCandidate.model_fields if field.endswith("_sector_pct")
)
"""Where each figure falls in the candidate's sector, after the figures themselves."""

SCORE_COLUMNS: tuple[str, ...] = (
    "composite_score", "composite_rank", "momentum_score", "quality_score", "value_score",
    "low_risk_score",
)  # fmt: skip
"""PyQxel's composite score of each stock, its rank among the candidates, and its four
themes (:func:`app.stats.picks.with_composite_scores`): Claude's starting order for
stocks, empty for funds."""

COLUMNS: tuple[str, ...] = (
    "symbol", "name", "asset_type", "exchange", "sector", "industry", "market_cap_rank",
    "sp500", "other_classes", "competitors", "next_earnings", "lenses", *SCORE_COLUMNS,
    *METRIC_COLUMNS, *SECTOR_PERCENTILE_COLUMNS, *SIGNAL_COLUMNS,
    "fundamentals_period_end",
)  # fmt: skip
"""The candidates table's columns: everything the screener filters on, and more."""


PRICE_COLUMNS: frozenset[str] = frozenset({"price"})
"""Columns of a price per share, written in full (to the cent, or four significant figures
below a dollar): Claude sets its limits, stops, and targets from them, and three figures
would put $545 for $545.38."""


WHOLE_SUFFIXES: tuple[str, ...] = ("_sector_pct", "_score")
"""Columns of percentiles and scores from 0 to 100, written as whole numbers: a point
either way changes no pick, and a decimal costs Claude two more tokens a cell."""


def _cell(value: object, column: str = "") -> str:
    """A table cell: empty when unknown, a price in full, a percentile or score as a whole
    number, and any other number to three significant figures, which is all a pick turns
    on and a third of the characters."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        if column in PRICE_COLUMNS:
            return f"{value:.2f}" if abs(value) >= 1 else f"{value:.4g}"
        if column.endswith(WHOLE_SUFFIXES):
            return f"{value:.0f}"
        return f"{value:.3g}"
    if isinstance(value, list):
        return "; ".join(str(item) for item in value)
    return str(value)


UNSCORED_COLUMNS: tuple[str, ...] = tuple(
    column for column in COLUMNS if column not in SCORE_COLUMNS
)
""":data:`COLUMNS` without PyQxel's scores."""

HOLDING_COLUMNS: tuple[str, ...] = tuple(column for column in COLUMNS if column != "lenses")
"""The columns of a list of picks' holdings: the candidates' without the lenses, scores
included, a holding's composite_rank saying where it would rank among the candidates."""

FACT_COLUMNS: tuple[str, ...] = tuple(column for column in UNSCORED_COLUMNS if column != "lenses")
"""The columns of a table of securities that were not found through a lens, such as a
portfolio's holdings."""

COMPETITOR_COLUMNS: tuple[str, ...] = (
    "symbol", "name", "industry", "market_cap", "market_cap_rank", "pe_ratio",
    "price_to_sales", "ev_to_ebitda", "fcf_yield", "gross_margin", "operating_margin",
    "revenue_growth", "earnings_growth", "return_on_equity", "return_6m", "momentum_12_1",
    "volatility", "max_drawdown",
)  # fmt: skip
"""The columns of the competitors' table: enough to compare a stock with its rivals on
size, price, profitability, growth, momentum, and risk."""


PICKS_COMPETITOR_COLUMNS: tuple[str, ...] = tuple(
    column for column in COMPETITOR_COLUMNS if column != "industry"
)
"""The competitors' columns in a list of picks: without the industry, which a rival
shares with the stock that names it, and which took a quarter of the table."""


def competitors_section(
    figures: Sequence[ScreenerFacts],
    columns: tuple[str, ...] = COMPETITOR_COLUMNS,
    drop_empty: bool = False,
) -> str:
    """The competitors' table, as a section of the request; empty when there are none."""
    if not figures:
        return ""
    table = candidates_table(figures, columns, drop_empty)
    return f"\n\n<competitor_figures>\n{table}\n</competitor_figures>"


def ranked_columns(
    candidates: Sequence[PickCandidate], columns: tuple[str, ...] = COLUMNS
) -> tuple[str, ...]:
    """``columns``, with ``first_pass_rank`` after ``lenses`` when a first pass
    shortlisted any of ``candidates``."""
    if not any(candidate.first_pass_rank is not None for candidate in candidates):
        return columns
    at = columns.index("lenses") + 1
    return (*columns[:at], "first_pass_rank", *columns[at:])


def candidates_table(
    candidates: Sequence[ScreenerFacts],
    columns: tuple[str, ...] = COLUMNS,
    drop_empty: bool = False,
) -> str:
    """The candidates as comma-separated values under a header row: a tenth of the tokens
    the same rows cost as JSON. With ``drop_empty``, a column empty in every row is left
    out (``symbol`` is always kept), as a list of picks' prompt says."""
    rows = [
        [_cell(getattr(candidate, column), column) for column in columns]
        for candidate in candidates
    ]
    kept = [
        at
        for at, column in enumerate(columns)
        if not drop_empty or column == "symbol" or any(row[at] for row in rows)
    ]
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(columns[at] for at in kept)
    for row in rows:
        writer.writerow(row[at] for at in kept)
    return out.getvalue().strip()


MISSING_LABELS: dict[str, str] = {
    "news": "news",
    "signals": "signals",
    "peers": "peers",
    "filings": "SEC filings",
}
"""The kinds of data in :class:`MissingData`, as the prompt names them."""

BACKDROP_KINDS: dict[str, str] = {
    "market news": "the market's news (market.headlines)",
    "deal news": "the deal news (deal_headlines)",
}
"""The backdrop news :attr:`MissingData.backdrop` may name, as the prompt names it."""


def missing_section(missing: MissingData | None) -> str:
    """The stocks whose data could not be gathered, one line a kind, and what Claude is
    to do about them, then the backdrop news with no article read
    (:attr:`MissingData.backdrop`) and where its searches go; empty when nothing is
    missing."""
    if missing is None:
        return ""
    section = ""
    if missing.symbols():
        lines = [
            f"{label}: {', '.join(symbols)}"
            for field, label in MISSING_LABELS.items()
            if (symbols := getattr(missing, field))
        ]
        block = "\n".join(lines)
        section = f"\n\n<missing_data>\n{block}\n</missing_data>\n\n{MISSING_DATA_NOTE}"
    kinds = [kind for kind in missing.backdrop if kind in BACKDROP_KINDS]
    if kinds:
        named = listed([BACKDROP_KINDS[kind] for kind in kinds])
        section += "\n\n" + BACKDROP_NOTE.format(
            kinds=named, them="it" if len(kinds) == 1 else "them"
        )
    return section


LONG_LINE: int = 1_000
"""Characters past which :func:`lined_json` breaks a nested object or list over lines."""


def lined_json(data: Mapping[str, object]) -> str:
    """``data`` as JSON with each top-level field and each item of a list on a line of its
    own, and anything inside them longer than :data:`LONG_LINE` broken up the same way,
    such as the market's headlines: the same JSON in a few thousand short lines rather
    than one of millions of characters, which a reader that cuts long lines (claude.ai
    reading a large file with code) would cut short. Only a long text of its own, which
    JSON cannot break, stays a long line."""

    def compact(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    def nested(value: object) -> str:
        text = compact(value)
        return text if len(text) <= LONG_LINE else broken(value)

    def broken(value: object) -> str:
        if isinstance(value, dict) and value:
            fields = (f"{compact(key)}:{nested(item)}" for key, item in value.items())
            return "{\n" + ",\n".join(fields) + "\n}"
        if isinstance(value, list) and value:
            return "[\n" + ",\n".join(nested(item) for item in value) + "\n]"
        return compact(value)

    def field(value: object) -> str:
        return broken(value) if isinstance(value, list) else nested(value)

    return (
        "{\n" + ",\n".join(f"{compact(key)}:{field(value)}" for key, value in data.items()) + "\n}"
    )


def snapshot_json(context: PicksContext) -> str:
    """The snapshot as JSON without the tables and news sent apart, in short lines
    (:func:`lined_json`)."""
    return lined_json(
        context.model_dump(
            mode="json",
            exclude={
                "candidates": True,
                "candidate_events": True,
                "holding_figures": True,
                "competitor_figures": True,
                "missing_data": True,
                "first_pass": {"shortlist"},
            },
        )
    )


def first_pass_section(first_pass: FirstPassResult | None) -> str:
    """The first pass's shortlist as a table of its own, in its order, one line each with
    whether it is a wildcard and its reason; empty without a first pass."""
    if first_pass is None or not first_pass.shortlist:
        return ""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("symbol", "first_pass_rank", "wildcard", "reason"))
    for rank, pick in enumerate(first_pass.shortlist, start=1):
        writer.writerow((pick.symbol, rank, _cell(pick.wildcard), pick.reason))
    return f"\n\n<first_pass_shortlist>\n{out.getvalue().strip()}\n</first_pass_shortlist>"


def _moment(at: datetime) -> str:
    """A moment in UTC to the minute, as ``2026-12-04T18:52Z``."""
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def _table(header: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue().strip()


ARTICLE_TAGS = ("article", "candidate_articles")
"""The tags an article's text sits inside, which it is never allowed to close."""


def news_sections(events: Sequence[CandidateEvents]) -> str:
    """The news of the stocks likeliest to be picked and of the largest holdings, in their
    order, as sections of the request: ``news_counts`` (articles about each in the window),
    ``candidate_news`` (the headlines without an article, a table, with each publisher's
    summary cut short, :func:`~app.stats.evidence.short_summary`),
    ``candidate_articles`` (each article read, in a tag naming its stock, time,
    publisher, and sentiment, its headline first, unable to close its tag: :func:`inert`),
    and ``candidate_filings``; empty without news. A tenth of the characters the same news
    took as JSON, with nothing left out."""
    counts = [
        (item.symbol, item.news_articles) for item in events if item.news_articles is not None
    ]
    headlines = [
        (
            item.symbol,
            _moment(h.published_at),
            h.source,
            h.sentiment or "",
            h.headline,
            short_summary(h.summary),
        )
        for item in events
        for h in item.headlines
        if not h.text
    ]
    articles = [
        f'<article symbol="{escape(item.symbol)}" published="{_moment(h.published_at)}" '
        f'source="{escape(h.source)}" sentiment="{h.sentiment or ""}">\n'
        f"{inert(h.headline, *ARTICLE_TAGS)}\n\n{inert(h.text.strip(), *ARTICLE_TAGS)}\n</article>"
        for item in events
        for h in item.headlines
        if h.text
    ]
    filings = [
        (item.symbol, filing.form, filing.filed.isoformat(), "; ".join(filing.items))
        for item in events
        for filing in item.filings
    ]
    parts = []
    if counts:
        parts.append(
            f"<news_counts>\n{_table(('symbol', 'news_articles'), counts)}\n</news_counts>"
        )
    if headlines:
        table = _table(
            ("symbol", "published", "source", "sentiment", "headline", "summary"), headlines
        )
        parts.append(f"<candidate_news>\n{table}\n</candidate_news>")
    if articles:
        block = "\n".join(articles)
        parts.append(f"<candidate_articles>\n{block}\n</candidate_articles>")
    if filings:
        table = _table(("symbol", "form", "filed", "items"), filings)
        parts.append(f"<candidate_filings>\n{table}\n</candidate_filings>")
    return "".join(f"\n\n{part}" for part in parts)


def picks_messages(context: PicksContext) -> list[BetaMessageParam]:
    """The request: the task, the snapshot without its tables (:func:`snapshot_json`), then
    the candidates as a table, the first pass's shortlist, the holdings' and competitors'
    figures, the news (:func:`news_sections`), and the stocks whose data could not be
    gathered, the same in the app and in a prompt for Claude outside it. A table's column
    empty in every row is left out."""
    snapshot = snapshot_json(context)
    task = f"{PICKS_TASK} {REBUILD_TASK}" if context.rebuild else PICKS_TASK
    if context.profile.recurring and not context.profile.sell_at_end:
        task = f"{task} {RECURRING_TASK}"
    content = (
        f"{task}\n\n<snapshot>\n{snapshot}\n</snapshot>\n\n"
        "<candidates>\n"
        f"{candidates_table(context.candidates, ranked_columns(context.candidates), True)}"
        "\n</candidates>"
    )
    content += first_pass_section(context.first_pass)
    if context.holding_figures:
        table = candidates_table(context.holding_figures, HOLDING_COLUMNS, True)
        content += f"\n\n<holding_figures>\n{table}\n</holding_figures>"
    content += competitors_section(context.competitor_figures, PICKS_COMPETITOR_COLUMNS, True)
    content += news_sections(context.candidate_events)
    content += missing_section(context.missing_data)
    return [{"role": "user", "content": content}]


LIKELIEST_SEARCHED: int = 20
"""How many of the likeliest picks the research step searches news on, one search each."""

RESEARCH_COLUMNS: tuple[str, ...] = (
    "symbol", "name", "asset_type", "sector", "industry", "next_earnings",
)  # fmt: skip
"""The columns of the research step's table: enough to search for each security, without
the figures the list itself weighs."""


def likeliest_picks(context: PicksContext, count: int = LIKELIEST_SEARCHED) -> list[str]:
    """The ``count`` securities likeliest to be picked: the first pass's shortlist in its
    order when one was made, else the candidates by composite rank, then the unranked
    ones (funds) in the table's order."""
    if context.first_pass is not None and context.first_pass.shortlist:
        order = [pick.symbol for pick in context.first_pass.shortlist]
    else:
        ranked = sorted(
            (c for c in context.candidates if c.composite_rank is not None),
            key=lambda c: c.composite_rank or 0,
        )
        order = [c.symbol for c in ranked] + [
            c.symbol for c in context.candidates if c.composite_rank is None
        ]
    return list(dict.fromkeys(order))[:count]


def holdings_with_events(context: PicksContext) -> list[str]:
    """The holdings with an earnings report due before the holding period ends."""
    if context.holding_until is not None:
        end = context.holding_until.date()
    else:
        end = context.today + timedelta(weeks=context.horizon_weeks)
    return [
        holding.symbol
        for holding in context.holding_figures
        if holding.next_earnings is not None and context.today <= holding.next_earnings <= end
    ]


def picks_research_task(context: PicksContext, searches: int | None = None) -> str:
    """What the web is searched for before picks are made, in the same plan the picks
    prompt gives Claude outside the app (:data:`~app.ai.prompts.PICKS_SEARCH_PLAN`): the
    backdrop for the holding period, what the tool could not gather, the likeliest picks'
    news since the data's date, the case against each of them not yet held, and the
    holdings' events in the period, within ``searches`` (the setting by default)."""
    profile = context.profile
    limit = searches or get_settings().picks_web_searches
    kinds = listed([f"{kind}s" for kind in profile.asset_types]) or "stocks and ETFs"
    as_of = context.universe.prices_as_of or context.today
    since = f"{as_of:%B %-d, %Y}"
    held = {holding.symbol for holding in context.holdings}
    likeliest = likeliest_picks(context)
    new_buys = [symbol for symbol in likeliest if symbol not in held]
    events = holdings_with_events(context)
    lines = [
        f"Today is {context.today:%B %-d, %Y}. The report will pick US-listed {kinds} to buy "
        f"now and hold for {context.horizon}"
        + (
            f", for an investor whose risk tolerance is {profile.risk_tolerance}"
            if profile.risk_tolerance
            else ""
        )
        + ".",
        "The tool already has each candidate's price, valuation multiples, margins, growth, "
        "momentum, volatility, factor betas, and rank within its sector"
        + (
            f" as of {context.universe.prices_as_of:%B %-d, %Y}"
            if context.universe.prices_as_of
            else ""
        )
        + ", each candidate's next earnings date, a calendar of FOMC meetings and major "
        "earnings reports, the week's market, deal, currency, and crypto headlines, and the "
        "recent headlines, full articles, and SEC filings, chosen for the holding period, for the "
        f"{len(context.candidate_events)} candidates likeliest to be picked, analysts' "
        "rating counts and earnings surprises for some of them, and the Treasury yield "
        "curve, inflation, and jobs figures. It has no analysts' price targets, and "
        "estimate revisions only for stocks it has tracked a month or more.",
        f"Searches are where this list can learn what is new since {since}. You may make up "
        f"to {limit}; make at least these, in this order:",
        "First, 2 to 3 on the backdrop over that holding period: scheduled events such as a "
        "Federal Reserve meeting or an inflation or jobs report, and market-moving news "
        f"since {since}.",
    ]
    missing = context.missing_data
    # Competitors' lists are not news the web gives, so the search leaves them out.
    wanted = [
        f"{label} on {', '.join(symbols)}"
        for field, label in MISSING_LABELS.items()
        if field != "peers" and missing is not None and (symbols := getattr(missing, field))
    ]
    if wanted:
        lines.append(
            "Then search for what the tool could not gather on these stocks, the "
            f"likeliest picks and holdings first: {'; '.join(wanted)}."
        )
    if likeliest:
        lines.append(
            "Then one search on each of the likeliest picks, for its news since "
            f"{since} and its events in the holding period: {', '.join(likeliest)}."
        )
    if new_buys:
        lines.append(
            "Then, for each of those the person does not already hold "
            f"({', '.join(new_buys)}), search for the case against it: {CASE_AGAINST}."
        )
    if events:
        lines.append(
            "Then one search on each holding with an earnings report in the holding "
            f"period, for what is expected of it: {', '.join(events)}."
        )
    lines.append(
        "Spend searches on what is newer than the tool's data or missing from it, not on "
        "news it already has. Prefer primary sources (the company's own releases, SEC "
        "filings, and earnings call transcripts) over aggregators. Stop once further "
        "searches add nothing new on these. State the facts that bear most on the picks "
        f"first: only the first {MAX_FINDINGS} are kept."
    )
    if profile.notes:
        lines.append(f"The person added: {profile.notes}")
    named = set(likeliest) | set(events)
    rows: list[ScreenerFacts] = [c for c in context.candidates if c.symbol in named]
    rows += [
        h
        for h in context.holding_figures
        if h.symbol in named and h.symbol not in {r.symbol for r in rows}
    ]
    if rows:
        lines.append(f"<securities>\n{candidates_table(rows, RESEARCH_COLUMNS)}\n</securities>")
    return "\n\n".join(lines)


def as_report(answer: PicksAnswer) -> PicksReport:
    """Claude's answer as a report, the app's own fields still empty for settling to fill."""
    return PicksReport.model_validate(answer.model_dump())


async def write_picks(context: PicksContext, *, client: AsyncAnthropic) -> tuple[PicksReport, str]:
    """Have Claude make its picks from ``context``, answering to :class:`PicksAnswer`, the
    schema an exported prompt gives too, at ``picks_effort``; return them and the model
    that did.

    Errors are as for :func:`app.ai.claude.write_structured`.
    """
    answer, model = await write_structured(
        PICKS_SYSTEM_PROMPT,
        picks_messages(context),
        PicksAnswer,
        client=client,
        effort=get_settings().picks_effort,
    )
    return as_report(answer), model


async def stream_picks(
    context: PicksContext, *, client: AsyncAnthropic
) -> AsyncIterator[AnalysisDelta | ModelFallback | Written[PicksReport]]:
    """Stream :func:`write_picks`, as :func:`app.ai.claude.stream_structured` does."""
    async for item in stream_structured(
        PICKS_SYSTEM_PROMPT,
        picks_messages(context),
        PicksAnswer,
        client=client,
        effort=get_settings().picks_effort,
    ):
        yield (
            Written(output=as_report(item.output), model=item.model)
            if isinstance(item, Written)
            else item
        )
