"""Schemas for the first pass over the whole screener, which narrows it to a shortlist for
Claude's Picks to weigh in full.

A screener can hold thousands of securities, too many for the full data Claude's Picks
gives each candidate (news, articles, filings, and analysts' ratings) and more than one
request takes in comfortably. With "weigh the whole screener", a cheaper model first
reads every security's figures, a part of the screener at a time, and names those most
worth a closer look for the person's profile, each with a reason. The main pass then
weighs that shortlist, beside the screener's leaders and the tickers the person added,
with everything it usually has. Outside the app, each part is a prompt of its own, and
the answers are pasted back before the main prompt is made.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.models.nightly import CUSTOM_SYMBOL_PATTERN

DEFAULT_SHORTLIST: int = 300
"""Securities the first pass names for the main pass, unless the person chooses another
number: long enough that the main pass, not the first, makes the real choice."""

MIN_SHORTLIST: int = 50
"""Fewest securities the person may ask the first pass for."""

MAX_SHORTLIST: int = 400
"""Most securities the person may ask the first pass for."""

MAX_FIRST_PASS_PARTS: int = 12
"""Most parts the screener is read in: twelve parts of 2,000 securities cover any US
screener."""

MAX_REASON_CHARS: int = 500
"""Longest reason kept for one shortlisted security: room for a long sentence, since a
reason cut off partway loses what it was leading to."""

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class FirstPassPick(BaseModel):
    """One security the first pass names for a closer look."""

    symbol: Annotated[str, StringConstraints(pattern=CUSTOM_SYMBOL_PATTERN)]
    reason: str = Field(
        default="",
        description="Why it is worth a closer look, in a sentence citing its figures.",
    )
    wildcard: bool = Field(
        default=False,
        description="Whether its figures look unusual in a way news could explain (a deep "
        "drawdown with healthy cash flow, an extreme move, an odd valuation for its "
        "sector), so its case may rest on news the figures cannot show; its news and "
        "articles are always gathered.",
    )

    @field_validator("symbol", mode="before")
    @classmethod
    def _upper(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("reason", mode="before")
    @classmethod
    def _short(cls, value: object) -> object:
        if isinstance(value, str) and len(value) > MAX_REASON_CHARS:
            return value[:MAX_REASON_CHARS].rsplit(" ", 1)[0] + "…"
        return value


class FirstPassAnswer(BaseModel):
    """What the first pass answers for one part of the screener."""

    shortlist: list[FirstPassPick] = Field(
        description="The securities of this part most worth a closer look, the most "
        "promising first, as many as asked for."
    )
    written_by: str | None = Field(
        default=None, description="The model that wrote the answer, as it names itself."
    )


class FirstPassResult(BaseModel):
    """A finished first pass: the shortlist it gave the main pass, and what made it."""

    shortlist: list[FirstPassPick] = Field(
        max_length=MAX_SHORTLIST + 50,
        description="The securities the first pass named, the most promising of each part "
        "first, parts taking turns; each one the screener holds.",
    )
    weighed: int = Field(ge=0, description="Securities the first pass read.")
    parts: int = Field(ge=1, le=MAX_FIRST_PASS_PARTS, description="Parts it read them in.")
    model: str = Field(description="The model that made it, or that Claude named outside.")
    effort: Effort | None = Field(
        default=None, description="The effort it was made at; null when not known."
    )
    outside: bool = Field(default=False, description="Whether it was made outside the app.")
    made_at: datetime
    dropped: list[str] = Field(
        default_factory=list,
        description="Tickers the answer named that the screener does not hold, left out.",
    )


class FirstPassEstimate(BaseModel):
    """What weighing the whole screener would read and cost, before it is started."""

    securities: int = Field(ge=0, description="Securities the screener holds.")
    eligible: int = Field(
        ge=0,
        description="Of them, those that could be picked: of the kinds asked for, trading "
        "at least $5 million a day, and priced at $2 or more (a stock worth $300 million "
        "or more).",
    )
    parts: int = Field(ge=0, description="Parts the first pass reads them in.")
    shortlist: int = Field(ge=0, description="Securities the first pass names in all.")
    first_pass_model: str
    first_pass_tokens: int = Field(ge=0, description="About how many tokens it reads.")
    first_pass_cost: float = Field(
        ge=0, description="About what it costs on your Anthropic key, in dollars."
    )
    first_pass_seconds: int = Field(
        ge=0, description="About how long it takes, its parts read at the same time."
    )
    main_pass_model: str
    main_pass_added_candidates: int = Field(
        ge=0, description="Candidates the shortlist adds to the main pass, at most."
    )
    main_pass_added_tokens: int = Field(
        ge=0, description="About how many tokens they add to the main pass's prompt."
    )
    main_pass_added_cost: float = Field(
        ge=0, description="About what they add to its cost on your key, in dollars."
    )
    needed: bool = Field(
        description="Whether a first pass is needed: false when the main pass can weigh "
        "every eligible security itself."
    )


class FirstPassPart(BaseModel):
    """One part of the screener's first pass, as a prompt to paste outside the app."""

    number: int = Field(ge=1)
    of: int = Field(ge=1)
    securities: int = Field(ge=0, description="Securities in this part.")
    sectors: list[str] = Field(description="The sectors it covers.")
    quota: int = Field(ge=1, description="Securities this part's answer names.")
    prompt: str
    filename: str


class FirstPassPromptExport(BaseModel):
    """The first pass's prompts, one per part, to paste into Claude outside the app."""

    parts: list[FirstPassPart]
    eligible: int = Field(ge=0)
    needed: bool = Field(
        description="Whether a first pass is needed; when false, ``parts`` is empty and "
        "the main prompt alone weighs every eligible security."
    )
