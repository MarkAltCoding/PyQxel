"""The first pass over the whole screener: a cheaper model reads every eligible
security's figures, a part at a time, and names those most worth a closer look for
Claude's Picks (:mod:`app.stats.first_pass` chooses the parts and joins the answers)."""

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING

from app.ai.claude import Written, stream_structured
from app.ai.picks import METRIC_COLUMNS, SECTOR_PERCENTILE_COLUMNS, candidates_table
from app.ai.prompts import FIRST_PASS_SYSTEM_PROMPT, FIRST_PASS_TASK
from app.models.first_pass import FirstPassAnswer
from app.models.picks import FirstPassContext, PickCandidate

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic
    from anthropic.types.beta import BetaMessageParam

MODEL_PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.1, 0.5),
}
"""Dollars per million input and output tokens, by model, at base prices."""

CHARACTERS_PER_TOKEN: float = 2.0
"""About how many characters of PyQxel's prompts make a token: numbers and tables take
more tokens than prose (``web/src/lib/promptSize.ts`` uses the same)."""


def tokens_of(text: str) -> int:
    """About how many tokens ``text`` is."""
    return round(len(text) / CHARACTERS_PER_TOKEN)


def dollars(model: str, input_tokens: int, output_tokens: int = 0) -> float:
    """About what ``model`` charges for the tokens, at its base prices; an unknown model is
    priced as the dearest, so the estimate never runs low."""
    found = next(
        (price for name, price in MODEL_PRICES.items() if model.startswith(name)),
        max(MODEL_PRICES.values()),
    )
    return (input_tokens * found[0] + output_tokens * found[1]) / 1_000_000


FIRST_PASS_COLUMNS: tuple[str, ...] = (
    "symbol", "name", "asset_type", "exchange", "sector", "industry", "market_cap_rank",
    "sp500", "other_classes", "next_earnings", "lenses", *METRIC_COLUMNS,
    *SECTOR_PERCENTILE_COLUMNS,
)  # fmt: skip
"""The first pass's table: every figure the screener holds, where it falls in its
sector, and the company's next earnings report, S&P 500 membership, and other share
classes, without the per-stock news and signals only the main pass fetches."""


def first_pass_messages(
    context: FirstPassContext, rows: Sequence[PickCandidate]
) -> list[BetaMessageParam]:
    """One part's request: the task, its snapshot, then its securities as a table."""
    content = (
        f"{FIRST_PASS_TASK}\n\n<snapshot>\n{context.model_dump_json()}\n</snapshot>\n\n"
        f"<securities>\n{candidates_table(rows, FIRST_PASS_COLUMNS)}\n</securities>"
    )
    return [{"role": "user", "content": content}]


async def _read_part(
    context: FirstPassContext,
    rows: Sequence[PickCandidate],
    *,
    client: AsyncAnthropic,
    model: str,
    effort: str,
) -> Written[FirstPassAnswer]:
    """Have ``model`` answer one part; streamed, so a long answer has room."""
    async for item in stream_structured(
        FIRST_PASS_SYSTEM_PROMPT,
        first_pass_messages(context, rows),
        FirstPassAnswer,
        client=client,
        model=model,
        effort=effort,
    ):
        if isinstance(item, Written):
            return item
    raise RuntimeError("The first pass ended without an answer.")  # pragma: no cover


async def read_parts(
    parts: Sequence[tuple[FirstPassContext, Sequence[PickCandidate]]],
    *,
    client: AsyncAnthropic,
    model: str,
    effort: str,
) -> list[Written[FirstPassAnswer]]:
    """Every part's answer, the parts read at the same time.

    Errors are as for :func:`app.ai.claude.stream_structured`; one part's failure fails
    the pass, since a shortlist missing a sector would mislead the main pass.
    """
    return list(
        await asyncio.gather(
            *(
                _read_part(context, rows, client=client, model=model, effort=effort)
                for context, rows in parts
            )
        )
    )
