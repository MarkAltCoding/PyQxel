"""Keeping a report's whole prompt within what Claude can read at once.

Claude Opus 5.5 reads at most :data:`CONTEXT_WINDOW` tokens a request, the answer
included. A list of picks that weighs the whole screener, or a review of many holdings
with a long wait, can gather more news than that: hundreds of companies, each with its
headlines and the full text of the articles that matter most. :func:`fit_to_window` trims
such a context, the least useful material first and only as much as it must, until the
prompt as sent (the instructions, the data, and the answer's format) fits, and says what
it left out.

The prompt is measured with Anthropic's token counting on the user's key, which is free
and exact, so the trimming stops just under the limit. Without a key (a prompt taken
outside the app by someone who has none) it is estimated, prose and tables apart, since a
token holds more characters of an article than of a table of figures.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pydantic import BaseModel, SecretStr

from app.ai.claude import (
    STREAM_MAX_TOKENS,
    AnalysisError,
    anthropic_client,
    translated_errors,
)
from app.core.config import get_settings
from app.core.text import listed
from app.models.security_facts import CandidateEvents

logger = logging.getLogger(__name__)

CONTEXT_WINDOW: int = 1_000_000
"""The most tokens Claude Opus 5.5 reads in one request, the prompt and the answer together."""

PROMPT_MARGIN: int = 10_000
"""Tokens kept free besides the answer's: the request's framing beyond the prompt's text,
and an estimate's error when the prompt could not be counted."""

WEB_RESEARCH_TOKENS: int = 50_000
"""Tokens kept free for a web search's findings, which join the prompt after it is fitted
(or, outside the app, for what Claude reads when it searches the web itself)."""

OUTSIDE_TOKENS: int = 40_000
"""Tokens kept free when the prompt is pasted into claude.ai, for the chat's own
instructions and tools."""

TABLE_CHARACTERS_PER_TOKEN: float = 1.6
"""Characters a token in tables of figures, JSON, and Markdown, as Anthropic's token
counting measured them on December 7, 2026 (1.66): the estimate errs toward more tokens."""

PROSE_CHARACTERS_PER_TOKEN: float = 2.6
"""Characters a token in articles' text, measured the same day (2.66)."""

NOTICE_TOKENS: int = 300
"""Room kept for the sentence saying what was left out, which joins after the fit."""

MAX_COUNTS: int = 4
"""The most times one prompt is counted while it is fitted."""


def token_limit(web_search: bool = False, outside: bool = False) -> int:
    """The most tokens a prompt may hold: the window less the answer's room, a margin, and
    room for a web search's findings and claude.ai's own instructions where they apply."""
    return (
        CONTEXT_WINDOW
        - STREAM_MAX_TOKENS
        - PROMPT_MARGIN
        - (WEB_RESEARCH_TOKENS if web_search else 0)
        - (OUTSIDE_TOKENS if outside else 0)
    )


def article_characters(context: BaseModel, events: str) -> int:
    """The characters of article text in ``context``'s ``events`` field."""
    return sum(
        len(headline.text or "")
        for item in getattr(context, events)
        if isinstance(item, CandidateEvents)
        for headline in item.headlines
    )


def estimate_tokens(characters: int, prose: int = 0) -> int:
    """About how many tokens a prompt of ``characters`` holds, ``prose`` of them articles'
    text; it errs toward more."""
    return round(
        (characters - prose) / TABLE_CHARACTERS_PER_TOKEN + prose / PROSE_CHARACTERS_PER_TOKEN
    )


async def count_tokens(text: str, api_key: SecretStr) -> int | None:
    """The tokens ``text`` holds as one message to the configured model, by Anthropic's
    token counting (free, and not counted against the key's rate of messages), or ``None``
    when it cannot be counted."""
    try:
        async with anthropic_client(api_key) as client:
            with translated_errors():
                result = await client.messages.count_tokens(
                    model=get_settings().anthropic_model,
                    messages=[{"role": "user", "content": text}],
                )
    except AnalysisError as exc:
        logger.warning("Could not count the prompt's tokens: %s", exc)
        return None
    return result.input_tokens


@dataclass(frozen=True)
class Fitted[C: BaseModel]:
    """A context that fits, and how many tokens its prompt holds."""

    context: C
    tokens: int
    counted: bool
    """Whether ``tokens`` was counted by Anthropic, not estimated."""


async def fit_to_window[C: BaseModel](
    context: C,
    render: Callable[[C], str],
    *,
    events: str,
    tables: Sequence[str],
    web_search: bool,
    outside: bool = False,
    api_key: SecretStr | None = None,
    kind: str = "candidates",
) -> Fitted[C]:
    """``context`` trimmed (by :func:`fit_prompt`) until the prompt ``render`` makes of it
    fits :func:`token_limit`.

    With ``api_key``, the prompt is counted, and the estimate is scaled to that count, so
    the trimming takes only what it must; the trimmed prompt is counted again, and trimmed
    further while it is still over. Without a key, or when counting fails, the estimate
    alone decides, erring toward fewer tokens kept.
    """
    limit = token_limit(web_search, outside)

    def estimate(candidate: C) -> int:
        return estimate_tokens(len(render(candidate)), article_characters(candidate, events))

    counted = await count_tokens(render(context), api_key) if api_key is not None else None
    tokens = counted if counted is not None else estimate(context)
    if tokens <= limit:
        return Fitted(context, tokens, counted is not None)

    def trimmed(scale: float) -> C:
        def scaled(candidate: C) -> int:
            return round(estimate(candidate) * scale)

        return fit_prompt(
            context,
            scaled,
            limit,
            events,
            tables,
            kind,
            characters_per_token=TABLE_CHARACTERS_PER_TOKEN / scale,
        )

    if counted is None or api_key is None:
        fitted = trimmed(1.0)
        return Fitted(fitted, estimate(fitted), False)
    scale = counted / estimate(context)
    last = counted
    for _ in range(MAX_COUNTS):
        fitted = trimmed(scale)
        recount = await count_tokens(render(fitted), api_key)
        if recount is None:
            return Fitted(fitted, round(estimate(fitted) * scale), False)
        if recount <= limit:
            return Fitted(fitted, recount, True)
        # Still over: scale the estimate to the trimmed prompt's count and trim again.
        scale, last = recount / estimate(fitted), recount
    logger.warning("A prompt was still over %s tokens after %s counts.", limit, MAX_COUNTS)
    return Fitted(fitted, last, True)


@dataclass
class _Trimmed:
    """What :func:`fit_prompt` left out, to say so."""

    texts: int = 0
    news: int = 0
    competitors: int = 0
    rows: int = 0

    def notice(self, kind: str) -> str | None:
        parts = []
        if self.texts:
            parts.append(
                f"the article texts of the {self.texts} {kind} of least weight (their "
                "headlines and summaries stay)"
            )
        if self.news:
            parts.append(f"the news and filings of {self.news} more of them")
        if self.competitors:
            parts.append(f"{self.competitors} rows of competitors' figures")
        if self.rows:
            parts.append(f"the last {self.rows} rows of the candidates table")
        if not parts:
            return None
        return (
            f"To keep the prompt within the {CONTEXT_WINDOW:,} tokens Claude can read at "
            f"once, {listed(parts)} were left out."
        )


def _without_texts(events: CandidateEvents) -> CandidateEvents:
    return events.model_copy(
        update={"headlines": [h.model_copy(update={"text": None}) for h in events.headlines]}
    )


def _size(model: object) -> int:
    return len(model.model_dump_json()) if isinstance(model, BaseModel) else 0


def fit_prompt[C: BaseModel](
    context: C,
    measure: Callable[[C], int],
    budget: int,
    events: str,
    tables: Sequence[str],
    kind: str = "candidates",
    characters_per_token: float = TABLE_CHARACTERS_PER_TOKEN,
) -> C:
    """``context`` trimmed until ``measure`` (the tokens of the whole prompt it makes) is
    at most ``budget``, losing as little as it can, the least useful first:

    1. the article texts of the companies in its ``events`` field (a list of
       :class:`CandidateEvents` in the order they matter), from the last one up;
    2. then those companies' news and filings, whole, from the last one up;
    3. then the rows of ``tables`` (fields holding lists of table rows, competitors'
       figures before candidates, the order given), from the end of each.

    Each step takes away about as much as the prompt is over, counting what it removes at
    ``characters_per_token`` (which errs toward more tokens, so a step takes too little
    rather than too much), then measures again. What was left out is added to the
    context's ``notice``. A context that fits is returned as is.
    """
    if measure(context) <= budget:
        return context
    budget -= NOTICE_TOKENS
    over = measure(context) - budget
    trimmed = _Trimmed()

    def tokens(characters: int) -> float:
        return characters / characters_per_token

    def cut(field: str, remove: Callable[[list[object], int], tuple[list[object], int]]) -> None:
        nonlocal context, over
        while over > 0:
            items: list[object] = list(getattr(context, field))
            kept, removed = remove(items, over)
            if removed == 0:
                return
            context = context.model_copy(update={field: kept})
            over = measure(context) - budget

    def drop_texts(items: list[object], wanted: int) -> tuple[list[object], int]:
        news = [item for item in items if isinstance(item, CandidateEvents)]
        freed, count = 0.0, 0
        for index in range(len(news) - 1, -1, -1):
            if freed >= wanted:
                break
            if not any(h.text for h in news[index].headlines):
                continue
            plain = _without_texts(news[index])
            freed += tokens(_size(news[index]) - _size(plain))
            news[index] = plain
            count += 1
        trimmed.texts += count
        return list(news), count

    def drop_news(items: list[object], wanted: int) -> tuple[list[object], int]:
        freed, count = 0.0, 0
        while items and freed < wanted:
            freed += tokens(_size(items.pop()))
            count += 1
        trimmed.news += count
        return items, count

    def drop_rows(field: str) -> Callable[[list[object], int], tuple[list[object], int]]:
        def drop(items: list[object], wanted: int) -> tuple[list[object], int]:
            freed, count = 0.0, 0
            while items and freed < wanted:
                # A row costs far less in a table than as JSON; a third is near.
                freed += tokens(_size(items.pop()) // 3)
                count += 1
            if field == "competitor_figures":
                trimmed.competitors += count
            else:
                trimmed.rows += count
            return items, count

        return drop

    cut(events, drop_texts)
    cut(events, drop_news)
    for table in tables:
        cut(table, drop_rows(table))
    message = trimmed.notice(kind)
    if message is None:
        return context
    notice = getattr(context, "notice", None)
    return context.model_copy(update={"notice": f"{notice} {message}" if notice else message})
