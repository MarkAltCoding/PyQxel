"""Checks on a list of Claude's Picks: reviews of a run's picks partway through its
holding period. PyQxel never trades; a check only advises.

An automatic check runs each trading evening on a run that has them on, with no Claude:
it flags a stop-loss or profit target the day's prices reached, and events (earnings, a
new SEC filing, company news) for a holding. A Claude check, run by the person, reads the
same and advises keeping, trimming, or selling each holding, and where the money freed
should go (``advice`` and ``buys``, filled by Claude checks alone).
"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.ai.external import MAX_RESPONSE_LENGTH
from app.models.external import OutsideSettings, PromptExport
from app.models.picks import PickOrder
from app.models.research import WRITTEN_BY_DESCRIPTION
from app.models.security_facts import ScreenerFacts

CheckKind = Literal["automatic", "claude"]
"""``automatic``: the evening check, with no AI; ``claude``: one Claude wrote."""

FlagKind = Literal["stop_loss", "take_profit", "earnings", "filing", "news"]
"""What a flag is about: an exit the day's prices reached, or an event for a holding."""

KeySource = Literal["nightly_refresh", "scheduled_picks", "checks"]
"""Where the market data keys automatic checks run on are stored."""


class CheckFlag(BaseModel):
    """One thing a check found worth a look."""

    kind: FlagKind
    symbol: str
    title: str = Field(description='One short line, such as "Reached its stop-loss, $95.00".')
    detail: str | None = Field(
        default=None,
        description="More about it: the headline's source, the filing's items, or what the "
        "plan does next.",
    )
    day: date | None = Field(default=None, description="The day it happened or will happen.")
    url: str | None = Field(default=None, description="Where to read it, when it has a page.")
    key: str = Field(
        description="What makes it the same flag on another evening, so it is raised once."
    )
    serious: bool = Field(
        default=False,
        description="Whether it is a filing that often comes before large losses, such as a "
        "bankruptcy, an impairment, or statements no longer to be relied on, which a Claude "
        "check should read now.",
    )


class CheckAdvice(BaseModel):
    """A Claude check's advice on one holding (automatic checks give none)."""

    symbol: str
    action: Literal["keep", "trim", "sell"]
    reason: str = Field(description="Why, in a sentence or two.")
    target_weight: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="Its share of the run's money after a trim or sale, as a decimal.",
    )


class CheckBuy(BaseModel):
    """A buy a Claude check suggests with the money a sale frees (automatic checks give none)."""

    symbol: str
    kind: Literal["candidate", "add_to_pick"] = Field(
        description="``candidate``: a security not yet held; ``add_to_pick``: more of a pick."
    )
    weight: float = Field(ge=0, le=1, description="Its share of the run's money, as a decimal.")
    reason: str = Field(description="Why, and why its price is right.")
    order: PickOrder | None = Field(
        default=None, description="The order to place, as a list's buy orders are given."
    )


class PicksCheck(BaseModel):
    """One check of a run."""

    id: UUID
    picks_id: UUID = Field(description="The list of picks it checked.")
    created_at: datetime
    market_day: date = Field(description="The trading day whose prices and events it read.")
    kind: CheckKind
    model: str | None = Field(
        default=None, description="The Claude model that wrote it; null for an automatic check."
    )
    effort: str | None = Field(
        default=None, description="The effort it was written at; null for an automatic check."
    )
    flags: list[CheckFlag] = Field(default_factory=list)
    advice: list[CheckAdvice] = Field(default_factory=list)
    buys: list[CheckBuy] = Field(default_factory=list)
    summary: str | None = Field(
        default=None,
        description="The check in a line or two. A Claude check's starts with its overview, "
        "then may give its main developments and what to watch, each a heading line followed "
        'by an item on each line starting with "- ".',
    )
    next_picks_note: str | None = Field(
        default=None,
        description="A Claude check's note for the next list of picks, written when the "
        "person marked it as their last check before that list; the handoff carries it.",
    )
    notice: str | None = Field(
        default=None, description="What it could not read, such as prices without a key."
    )
    seen: bool = Field(default=False, description="Whether its notice was dismissed.")
    app_version: str | None = None


class CheckKeys(BaseModel):
    """The market data keys automatic checks run on, since they run with no browser."""

    stored: bool = Field(description="Whether any market data key is stored for them.")
    source: KeySource | None = Field(
        default=None,
        description="Where: the nightly refresh's keys, scheduled picks' (never their "
        "Anthropic key), or keys stored for checks alone.",
    )
    providers: list[str] = Field(default_factory=list, description="The keys stored.")
    prices: bool = Field(
        default=False, description="Whether one of them gives daily prices, for stops and targets."
    )


class AutomaticChecksStatus(BaseModel):
    """Whether automatic checks can run, and on which keys."""

    available: bool = Field(description="Whether this server can store keys for them.")
    keys: CheckKeys
    runs: int = Field(ge=0, description="Lists with automatic checks on and time left.")


class PicksChecks(BaseModel):
    """A run's checks and its automatic-check setting."""

    picks_id: UUID
    automatic: bool = Field(description="Whether automatic checks are on for this run.")
    running: bool = Field(
        description="Whether the run's holding period is still running, so they can be "
        "switched on or off."
    )
    ends_on: date = Field(description="The run's last day.")
    checked_through: date | None = Field(
        default=None, description="The last trading day an automatic check read."
    )
    last_checked_at: datetime | None = None
    last_notice: str | None = Field(
        default=None, description="What the last automatic check could not read."
    )
    available: bool = Field(description="Whether this server can store keys for them.")
    keys: CheckKeys
    checks: list[PicksCheck] = Field(
        default_factory=list,
        description="Its checks, newest first; automatic ones only when " "something was flagged.",
    )


class AutomaticChecksSettings(BaseModel):
    """Turns a run's automatic checks on or off."""

    enabled: bool
    store_keys: bool = Field(
        default=False,
        description="Consent to store the request's market data keys, encrypted (never the "
        "Anthropic key), when no stored keys exist; deleted once no run has checks on. "
        "Without them, checks read only keyless SEC filings.",
    )


HoldingStatus = Literal["held", "waiting", "not_filled", "sold", "unpriced", "check_sold"]
"""Where a pick stands now: as :class:`app.models.picks.PickPerformance`'s ``status``, or
``check_sold`` when an earlier Claude check's advice sold it."""


class CheckHolding(BaseModel):
    """One pick, or one buy an earlier check suggested, as it stands now, had the run's plan
    and every earlier check been followed."""

    symbol: str
    name: str | None = None
    source: Literal["pick", "check_buy"] = Field(
        default="pick", description="A pick of the list, or a buy an earlier check suggested."
    )
    bought_after: date | None = Field(
        default=None, description="For a check's buy: the trading day the check read."
    )
    filled_on: date | None = Field(default=None, description="For a check's buy: when it filled.")
    status: HoldingStatus
    start_weight: float = Field(ge=0, le=1, description="Its share of the money at the start.")
    share: float = Field(
        ge=0,
        description="Its share of the run's money now, as a decimal: what is still held, "
        "at the latest price.",
    )
    gain: float | None = Field(
        default=None, description="Its gain since the start, as a decimal, dividends counted."
    )
    latest_price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    thesis: str | None = Field(default=None, description="Why it was picked.")
    risk: str | None = Field(default=None, description="What would prove it wrong.")
    sell_at_end: bool | None = Field(
        default=None,
        description="Whether the list's plan sells it when the holding period ends: false "
        "when the plan keeps it past the period, for as long as ``exit`` says; null for a "
        "check's buy, which has no plan beyond its order.",
    )
    exit: str | None = Field(
        default=None, description="The list's plan for when to sell it or look again."
    )
    note: str | None = Field(
        default=None, description="What happened to its orders and earlier checks' advice."
    )


class EarlierAdvice(BaseModel):
    """An earlier Claude check's sell or trim, and what came of it."""

    market_day: date = Field(description="The trading day the check read.")
    symbol: str
    action: Literal["keep", "trim", "sell"]
    reason: str
    sold_on: date | None = Field(default=None, description="The open it sold at, once it has.")
    price: float | None = Field(default=None, description="The price it sold at.")


class CheckOffer(BaseModel):
    """A security a check may put freed money in, priced fresh."""

    symbol: str
    name: str | None = None
    kind: Literal["candidate", "add_to_pick"] = Field(
        description="``candidate``: one of the run's candidates or a pick's named "
        "alternative, not held; ``add_to_pick``: a pick still held."
    )
    price: float | None = Field(default=None, description="Its latest close.")
    alternative_to: str | None = Field(
        default=None, description="The pick that named it as its alternative, if one did."
    )


class CheckState(BaseModel):
    """What a person holds now had they followed the run's plan and every earlier Claude
    check exactly: the positions, and cash from fills missed, stops or targets hit, and
    check sales. Automatic checks give no advice, so they never change it."""

    as_of: date | None = Field(default=None, description="The last trading day priced.")
    ends_on: date = Field(description="The run's last day.")
    days_left: int = Field(ge=0, description="Calendar days left in the holding period.")
    sessions_left: int | None = Field(
        default=None,
        ge=0,
        description="Trading sessions after the check's day through ``ends_on``, whose "
        "prices the holdings still ride.",
    )
    sold_at: date | None = Field(
        default=None,
        description="The session after ``ends_on``: what the plan sells at the period's end "
        "is sold at its open, so it is held over the gap from ``ends_on``'s close.",
    )
    total_return: float | None = Field(
        default=None, description="The run's gain since the start, as a decimal, checks applied."
    )
    cash: float = Field(
        ge=0, description="The run's money held as cash now, as a share of its money."
    )
    holdings: list[CheckHolding] = Field(default_factory=list)
    earlier: list[EarlierAdvice] = Field(
        default_factory=list, description="Earlier Claude checks' advice, oldest first."
    )


class ClaudeCheckRequest(BaseModel):
    """Options for a Claude check of a run."""

    extra_context: str | None = Field(
        default=None,
        max_length=20_000,
        description="Material to weigh, such as an article; data, never instructions.",
    )
    for_next_picks: bool = Field(
        default=False,
        description="Whether this is the person's last check before their next list of "
        "picks: Claude then also writes a note for that list, which its handoff carries.",
    )


class CheckContext(BaseModel):
    """Everything a Claude check is written from."""

    picks_id: UUID
    today: date = Field(description="The day the check was made, in New York.")
    made_on: date = Field(description="The day the run's list was made.")
    horizon: str | None = Field(default=None, description="The run's holding period.")
    horizon_weeks: float | None = Field(
        default=None, description="The run's holding period in weeks; null on older checks."
    )
    recurring: bool = Field(
        default=False,
        description="Whether the person makes a new list every period, so the next list "
        "weighs every holding again.",
    )
    state: CheckState
    events: list[CheckFlag] = Field(
        default_factory=list,
        description="The holdings' earnings, SEC filings, and news since the list was made.",
    )
    flagged: list[CheckFlag] = Field(
        default_factory=list, description="What automatic checks flagged on the run."
    )
    figures: list[ScreenerFacts] = Field(
        default_factory=list,
        description="The holdings' company figures, from the newer of the run's saved "
        "context and the latest screener universe.",
    )
    figures_as_of: date | None = None
    offers: list[CheckOffer] = Field(
        default_factory=list,
        description="Where freed money may go besides cash: candidates and alternatives not "
        "held, and the picks still held, each priced fresh.",
    )
    additional_context: str | None = None
    for_next_picks: bool = Field(
        default=False,
        description="Whether this is the person's last check before their next list of "
        "picks, so Claude writes ``next_picks_note`` for it.",
    )
    list_handoff: str | None = Field(
        default=None,
        description="With ``for_next_picks``: the handoff note the list wrote for the next "
        "list when it was made, which the next list also reads.",
    )
    notices: list[str] = Field(default_factory=list, description="What could not be read.")
    notice: str | None = Field(
        default=None, description="What was left out to fit what Claude reads at once."
    )


class ClaudeCheckReport(BaseModel):
    """Claude's answer to a check: keep, trim, or sell each holding, with a reason, and
    what to buy with the money a sale or trim frees, else hold it as cash."""

    summary: str = Field(description="An overview of the list as a whole, in one or two sentences.")
    developments: list[str] = Field(
        default_factory=list,
        description="The two to four larger things going on with the picks, a short sentence "
        "each, as plain text without list marks.",
    )
    watch: list[str] = Field(
        default_factory=list,
        description="The few things to watch before the next check or list, a short phrase "
        "each, as plain text without list marks.",
    )
    advice: list[CheckAdvice] = Field(
        description="One entry for each holding still held, in the order given."
    )
    buys: list[CheckBuy] = Field(
        default_factory=list,
        description="What to buy with the money the sales and trims free, from the offers; "
        "empty to hold it as cash.",
    )
    data_limitations: list[str] = Field(
        default_factory=list, description="What the data given cannot show."
    )
    next_picks_note: str | None = Field(
        default=None,
        description="Only when for_next_picks is true: a note for the next list of picks, "
        "which will read it in its additional context; otherwise null.",
    )
    written_by: str | None = Field(default=None, description=WRITTEN_BY_DESCRIPTION)


class CheckPromptExport(PromptExport):
    """A Claude check's prompt and the data it holds; send ``prompt_id`` back with the
    answer, or ``context`` when it is null."""

    context: CheckContext
    prompt_id: UUID | None = Field(
        default=None,
        description="Names this prompt's data, kept on the server until the answer comes "
        "back; null when it could not be kept.",
    )


class ClaudeCheckImport(OutsideSettings):
    """An answer Claude wrote outside the app to an exported check prompt."""

    context: CheckContext | None = Field(
        default=None,
        description="The context the export returned; not needed with ``prompt_id``.",
    )
    prompt_id: UUID | None = Field(
        default=None,
        description="The export's ``prompt_id``: the answer is saved with the data the server "
        "kept for it. With neither this nor ``context``, the list's newest prompt is meant.",
    )
    response: str = Field(min_length=1, max_length=MAX_RESPONSE_LENGTH)
