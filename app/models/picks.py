"""Schemas for Claude's Picks: the securities Claude would buy now and hold for a period
the person chooses, picked from the screener's universe.

:class:`PicksReport` doubles as the structured-output schema Claude fills in, so it uses
only plain types and literals.
"""

from datetime import date, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    Field,
    JsonValue,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.core.text import listed, tidy_name
from app.models.first_pass import (
    DEFAULT_SHORTLIST,
    MAX_SHORTLIST,
    MIN_SHORTLIST,
    FirstPassResult,
)
from app.models.markets import MarketContext
from app.models.news import NewsHeadline
from app.models.nightly import CUSTOM_SYMBOL_PATTERN, NightlyRefreshSettings
from app.models.research import (
    EXTRA_CONTEXT_DESCRIPTION,
    MAX_EXTRA_CONTEXT,
    MAX_PICKS_WAIT_SECONDS,
    WAIT_DESCRIPTION,
    WRITTEN_BY_DESCRIPTION,
)
from app.models.schedule import TIME_PATTERN
from app.models.screener import AssetType, ScreenedStock

# Re-exported, since much of the app reads them from here.
from app.models.security_facts import MAX_COMPETITOR_FIGURES
from app.models.security_facts import CandidateEvents as CandidateEvents
from app.models.security_facts import CandidateFiling as CandidateFiling  # noqa: F401
from app.models.security_facts import ScreenerFacts as ScreenerFacts
from app.models.security_facts import SectorSnapshot as SectorSnapshot
from app.models.web import WebResearch
from app.stats.schedule import session_on_or_before

WEEKS_PER_YEAR: float = 52.18
"""Weeks in an average year."""

WEEKS_PER_MONTH: float = WEEKS_PER_YEAR / 12
"""Weeks in an average month."""

MAX_HORIZON_YEARS: int = 60
"""Longest holding period, as a portfolio review's horizon."""

MIN_PICKS: int = 3
"""Fewest picks a list may hold; Claude is asked for five to ten, or eight to fifteen
for a recurring list."""

MAX_PICKS: int = 15
"""Most picks kept from an answer that rebuilds nothing: the most a recurring list is
asked for."""

APP_ONLY: dict[str, JsonValue] = {"app_only": True}
"""Marks a field the app fills in itself, which :func:`app.ai.claude.answer_schema` keeps
out of the schema Claude answers to, in the app and in an exported prompt, while the API's
own schema keeps it."""

MAX_CANDIDATES: int = 720
"""Most candidates the screener offers Claude for one list of picks: room for every lens's
leaders and PyQxel's score leaders, so the lenses listed last (the ETFs') are never
crowded out."""

MAX_REBUILD_PICKS: int = 25
"""Most positions a rebuilt portfolio may hold: holdings kept count, besides new picks."""

MAX_ADDED_SYMBOLS: int = 25
"""Most tickers a person may add to the screener's candidates for one list of picks."""

MAX_CANDIDATE_EVENTS: int = 100
"""Most candidates or holdings whose own news and SEC filings are given to Claude, when
the person waits long enough for them all."""

WHOLE_SCREENER_EVENTS: int = 2000
"""The same, when the whole screener is weighed: every candidate, since this is above any
list's count (the screener's leaders, the first pass's shortlist, the tickers added, and
the holdings). How many get their news is the wait's to decide: the first pass's
favorites first, then the rest as far as the wait allows. Whatever does not fit Claude's
window is trimmed afterward, the least important first (:mod:`app.ai.prompt_budget`)."""


def _plural(count: int, unit: str) -> str:
    return f"{count} {unit}{'' if count == 1 else 's'}"


class Horizon(BaseModel):
    """How long the picks are to be held: any mix of years, months, and weeks, from one
    week up."""

    years: int = Field(default=0, ge=0, le=MAX_HORIZON_YEARS)
    months: int = Field(default=0, ge=0, le=MAX_HORIZON_YEARS * 12)
    weeks: int = Field(default=0, ge=0, le=MAX_HORIZON_YEARS * 53)

    @model_validator(mode="after")
    def _within_bounds(self) -> Self:
        if self.total_weeks < 1:
            raise ValueError("The holding period must be at least one week.")
        if self.total_weeks > MAX_HORIZON_YEARS * WEEKS_PER_YEAR + 1e-6:
            raise ValueError(f"The holding period may be at most {MAX_HORIZON_YEARS} years.")
        return self

    @property
    def total_weeks(self) -> float:
        """The whole period in weeks, a month being a twelfth of a year."""
        return self.years * WEEKS_PER_YEAR + self.months * WEEKS_PER_MONTH + self.weeks

    @property
    def label(self) -> str:
        """The period in words, such as "1 year, 6 months, and 2 weeks"."""
        parts = [
            _plural(count, unit)
            for count, unit in ((self.years, "year"), (self.months, "month"), (self.weeks, "week"))
            if count
        ]
        return listed(parts)


class PicksProfile(BaseModel):
    """What the picks are tailored to. Only the holding period is required."""

    horizon: Horizon = Field(
        default_factory=lambda: Horizon(years=1),
        description="How long the picks are to be held, from one week up.",
    )
    risk_tolerance: Literal["conservative", "moderate", "aggressive"] | None = None
    amount: float | None = Field(
        default=None,
        gt=0,
        le=1e9,
        allow_inf_nan=False,
        description="Money to invest in the picks, in dollars; each pick's share of it is "
        "then given in dollars too. Without one, the picks are sized in percentages alone, "
        "as if there were enough money to buy any share of each.",
    )
    weights: Literal["ideal", "clean"] = Field(
        default="ideal",
        description="``ideal`` for each pick's best share, however precise (23%), or "
        "``clean`` for whole multiples of 5% (25%), easier to follow by hand.",
    )
    sizing: Literal["claude", "risk"] | None = Field(
        default=None,
        description="Who sets the stocks' weights: ``risk`` for the app, in proportion to "
        "Claude's conviction (high counts 1.5 times, low 0.6) over each stock's volatility, "
        "funds keeping Claude's weights; ``claude`` for Claude's own. Null (as older apps "
        "send) means ``risk`` for a recurring list and ``claude`` otherwise.",
    )
    skip_small_trades: bool = Field(
        default=False,
        description="With ``sizing`` ``risk`` in a rebuild: leave a holding Claude keeps as "
        "it is when the app's sizing alone would trade less than 1% of its account, the "
        "other stocks there sharing the difference. Changes nothing with ``clean`` weights.",
    )
    asset_types: list[AssetType] = Field(
        default_factory=list,
        max_length=2,
        description="Pick only stocks, only ETFs, or either when empty.",
    )
    sell_at_end: bool = Field(
        default=True,
        description="Whether everything is sold by the end of the holding period. With "
        "``false``, the picks are still chosen for the holding period, but its end is when "
        "they are next looked at: Claude says to sell then only where that is best, or "
        "when another reason to sell is met, and otherwise how long to keep holding, or "
        "until what.",
    )
    recurring: bool = Field(
        default=False,
        description="Whether new picks will be made each period, as a recurring "
        "investment. With ``sell_at_end`` false, Claude then writes a handoff for the next "
        "list: what to check for each pick it would keep.",
    )
    notes: str | None = Field(
        default=None,
        max_length=1_000,
        description="Anything else to take into account, e.g. sectors to favor or avoid, "
        "dividends wanted, or securities already held.",
    )


class PicksRequest(BaseModel):
    """Options for a list of Claude's Picks."""

    profile: PicksProfile = Field(default_factory=PicksProfile)
    web_search: bool = Field(
        default=False,
        description="Let Claude search the web first, for news and the backdrop the screener "
        "cannot show. Every fact it brings back is listed with its source. Anthropic bills "
        "each search to your key, on top of the tokens.",
    )
    brief_articles: bool = Field(
        default=False,
        description="Accepted from older apps and changes nothing: every list's articles are "
        "now written up briefly (about 160 words each, the facts that matter most), so a "
        "prompt that weighs the whole screener fits what claude.ai reads at once.",
    )
    outside_articles: bool = Field(
        default=False,
        description="For a prompt for Claude outside the app (``/picks/prompt``, or "
        "``/picks/background`` with ``kind`` ``prompt``): read no news article on the "
        "Anthropic key, and return the article prompts instead, one per batch, for Claude "
        "outside the app to write up (``outside_articles`` in the export), completed by "
        "``/picks/articles/import``. Ignored for a list made in the app.",
    )
    wait_seconds: int = Field(
        default=0, ge=0, le=MAX_PICKS_WAIT_SECONDS, description=WAIT_DESCRIPTION
    )
    holdings_portfolios: list[int] = Field(
        default_factory=list,
        max_length=5,
        description="Saved portfolios whose holdings Claude is shown, so it picks with what "
        "you already own in mind; empty for none. They come with what PyQxel already knows "
        "of them (the screener's figures), at no extra request.",
    )
    added_symbols: list[Annotated[str, StringConstraints(pattern=CUSTOM_SYMBOL_PATTERN)]] = Field(
        default_factory=list,
        max_length=MAX_ADDED_SYMBOLS,
        description="Tickers to weigh along with the screener's leaders, such as ones "
        "in a theme you follow. Each one the screener holds joins the candidates with "
        "its figures, as any other candidate does; one it does not hold is left out.",
    )
    extra_context: str | None = Field(
        default=None, max_length=MAX_EXTRA_CONTEXT, description=EXTRA_CONTEXT_DESCRIPTION
    )
    added_first: bool = Field(
        default=True,
        description="Whether the tickers added come first in the order the wait is spent "
        "(their news, articles, and signals), ahead of the 25 candidates likeliest to be "
        "picked; ``false`` puts those first and the added tickers after them.",
    )
    refresh: bool = Field(
        default=False,
        description="Pick anew even when picks for the same profile and screener data are "
        "recent enough to reuse.",
    )
    rebuild: bool = Field(
        default=False,
        description="Turn the holdings of ``holdings_portfolios`` into Claude's picks: the "
        "whole portfolio's value (its holdings, money-market funds, and ``cash_available``) "
        "is reallocated, with sell orders for holdings to drop or trim before the buys. "
        "Needs at least one portfolio; the profile's amount is then ignored.",
    )
    follow_portfolio: bool = Field(
        default=False,
        description="With ``rebuild``: keep the rebuilt portfolios' saved holdings in step "
        "with the list once it is made, as its orders fill, its exits sell, and its Claude "
        "checks advise, until a portfolio is saved by hand or a new list is made for it. "
        "Ignored when the plan cannot be split among the accounts.",
    )
    cash_available: float = Field(
        default=0.0,
        ge=0,
        le=1e9,
        allow_inf_nan=False,
        description="Cash in those portfolios' accounts that may be traded with, in dollars, "
        "besides any money-market fund they hold; used when ``rebuild`` is true.",
    )
    whole_screener: bool = Field(
        default=False,
        description="Weigh every security in the screener, not only its leaders: a cheaper "
        "model first reads every eligible security's figures, a part at a time, and names "
        "``shortlist_size`` worth a closer look, which the main pass weighs with full data "
        "beside the leaders and the tickers added. ``/picks/first-pass/estimate`` says what "
        "it reads and costs.",
    )
    shortlist_size: int = Field(
        default=DEFAULT_SHORTLIST,
        ge=MIN_SHORTLIST,
        le=MAX_SHORTLIST,
        description="Securities the first pass names for the main pass, with "
        "``whole_screener``.",
    )
    first_pass: FirstPassResult | None = Field(
        default=None,
        description="A first pass already made, as ``/picks/first-pass/import`` returns one "
        "for answers pasted from outside the app: the main pass weighs its shortlist "
        "instead of making a new one. Used only with ``whole_screener``.",
    )
    automatic_checks: bool = Field(
        default=False,
        description="Turn on automatic checks for the list once it is made: each trading "
        "evening until its holding period ends, PyQxel flags a stop-loss or profit target "
        "the day's prices reached and earnings, SEC filings, and news for its holdings, "
        "with no AI. They run with no browser open, so when no market data keys are stored "
        "already (for the nightly refresh or scheduled picks), the request's are stored, "
        "encrypted (never the Anthropic key), until no list has them on.",
    )
    untaxed_account: bool = Field(
        default=False,
        description="The picks are bought in an account where selling at a gain owes no tax "
        "(a Roth or traditional IRA or 401(k), an HSA, or a 529), so taxes never hold back "
        "a switch to a better pick. Every portfolio in ``holdings_portfolios`` then counts "
        "as such an account, whatever its account type says.",
    )
    untaxed_portfolios: list[int] = Field(
        default_factory=list,
        max_length=5,
        description="Portfolios of ``holdings_portfolios`` that count, for this list alone, "
        "as accounts where selling at a gain owes no tax, whatever their account type says. "
        "Every other one is taxed or not as its saved account type says.",
    )

    cash_by_portfolio: dict[int, AccountDollars] = Field(
        default_factory=dict,
        max_length=5,
        description="Cash in each portfolio's account that may be traded with, in dollars, "
        "besides any money-market fund, keyed by portfolio number (each one in "
        "``holdings_portfolios``). Given, it replaces ``cash_available``, and a rebuild of "
        "two or more portfolios is planned for each account apart: each account's holdings "
        "and cash are reshaped within it.",
    )
    amount_by_portfolio: dict[int, AccountDollars] = Field(
        default_factory=dict,
        max_length=5,
        description="New money going into each portfolio's account, in dollars, keyed by "
        "portfolio number (each one in ``holdings_portfolios``), when not rebuilding. "
        "Given, the profile's amount is their sum, and with two or more portfolios each "
        "buy is placed in one of the accounts, within that account's new money. Without "
        "it, new money is one combined amount.",
    )

    @model_validator(mode="after")
    def _within_holdings(self) -> Self:
        shown = set(self.holdings_portfolios)
        for field in ("untaxed_portfolios", "cash_by_portfolio", "amount_by_portfolio"):
            if not set(getattr(self, field)) <= shown:
                raise ValueError(f"{field} may name only portfolios in holdings_portfolios.")
        return self

    def cash_total(self) -> float:
        """The cash to trade across the accounts: ``cash_by_portfolio``'s sum when given,
        else ``cash_available``."""
        if self.cash_by_portfolio:
            return sum(self.cash_by_portfolio.values())
        return self.cash_available

    def per_account(self) -> bool:
        """Whether the plan is made for each account apart: two or more portfolios shown,
        rebuilt with ``cash_by_portfolio`` or given new money by ``amount_by_portfolio``."""
        if len(set(self.holdings_portfolios)) < 2:
            return False
        return bool(self.cash_by_portfolio if self.rebuild else self.amount_by_portfolio)

    def untaxed(self) -> set[int]:
        """The portfolios whose sales count as untaxed for this list, whatever their account
        type: every one shown with ``untaxed_account``, else those in
        ``untaxed_portfolios``."""
        if self.untaxed_account:
            return set(self.holdings_portfolios)
        return set(self.untaxed_portfolios)

    @field_validator("added_symbols", mode="before")
    @classmethod
    def _upper_symbols(cls, value: object) -> object:
        if isinstance(value, list):
            cleaned = [item.strip().upper() if isinstance(item, str) else item for item in value]
            return list(dict.fromkeys(cleaned))
        return value


class WeeklyPicksTime(BaseModel):
    """When weekly picks are made: a day of the week and a local time."""

    weekday: int = Field(default=6, ge=0, le=6, description="Monday 0 to Sunday 6.")
    time: str = Field(default="09:00", pattern=TIME_PATTERN, description="HH:MM, 24-hour.")


class MonthlyPicksTime(BaseModel):
    """When monthly picks are made: a day of the month and a local time."""

    month_day: int = Field(
        default=-1,
        ge=-1,
        le=31,
        description="1 to 31 (a shorter month's last day for 29 to 31), or -1 for the last "
        "day of every month.",
    )
    time: str = Field(default="09:00", pattern=TIME_PATTERN, description="HH:MM, 24-hour.")


class PicksScheduleSettings(BaseModel):
    """Makes Claude's Picks on a schedule, for a week's or a month's holding period.

    The keys the request carries (Anthropic's and the market data keys) are encrypted and
    stored with it, replacing any stored earlier, since the picks are made with no browser
    open; turning both schedules off deletes them.
    """

    weekly: WeeklyPicksTime | None = Field(
        default=None, description="Picks to hold for a week; null for none."
    )
    monthly: MonthlyPicksTime | None = Field(
        default=None, description="Picks to hold for a month; null for none."
    )
    time_zone: str = Field(default="America/New_York", max_length=64)
    request: PicksRequest = Field(
        default_factory=PicksRequest,
        description="How the picks are made: the profile (its horizon is each schedule's), "
        "web search, waiting for data, and the portfolios whose holdings are shown.",
    )

    @model_validator(mode="after")
    def _a_known_time_zone(self) -> Self:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(self.time_zone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Unknown time zone {self.time_zone!r}.") from exc
        return self


BackgroundKind = Literal["picks", "prompt"]
"""What a background run makes: a list of picks, or the prompt for Claude outside the app."""

BackgroundPicksState = Literal["none", "waiting", "running", "done", "failed", "canceled"]
"""Where a list made in the background stands: none asked for, waiting for the job to start
it, running, done (its list saved), failed, or canceled before it started."""


class BackgroundPicksRequest(BaseModel):
    """A list of picks to make in the background, gathering all the data however long that
    takes, as a request to the app cannot: it runs in the nightly job."""

    request: "PicksRequest"
    estimated_seconds: int | None = Field(
        default=None,
        ge=0,
        le=10_000_000,
        description="About how long the whole run should take, from the wait's plan, shown "
        "while it runs.",
    )
    kind: BackgroundKind = Field(
        default="picks",
        description="``picks`` to have Claude write the list on your Anthropic key; "
        "``prompt`` to make the prompt for Claude outside the app instead, with the same "
        "data, which needs no Anthropic key.",
    )


class BackgroundPicksStatus(BaseModel):
    """The user's latest list made in the background, and where it stands."""

    available: bool = Field(description="Whether this server can store keys to run one.")
    state: BackgroundPicksState = "none"
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    estimated_seconds: int | None = None
    picks_id: str | None = Field(default=None, description="The list it made, once done.")
    error: str | None = Field(default=None, description="Why it made no list, if it failed.")
    kind: BackgroundKind = Field(default="picks", description="What the run makes.")
    prompt_ready: bool = Field(
        default=False,
        description="Whether a ``prompt`` run's prompt is ready, at "
        "``GET /picks/background/prompt``.",
    )
    outside_articles: bool = Field(
        default=False,
        description="Whether a ``prompt`` run leaves its news articles to be written up in "
        "Claude outside the app.",
    )
    articles_pending: bool = Field(
        default=False,
        description="Whether its prompt is ready but its articles are still to be written "
        "up outside the app and pasted back (``/picks/articles/import``).",
    )


class PicksScheduleStatus(BaseModel):
    """Whether Claude's Picks are made on a schedule, when next, and how the last went."""

    available: bool = Field(description="Whether this server can store keys to run them.")
    enabled: bool = Field(description="Whether either schedule is on.")
    weekly: WeeklyPicksTime | None = None
    monthly: MonthlyPicksTime | None = None
    time_zone: str | None = None
    request: PicksRequest | None = None
    providers: list[str] = Field(default_factory=list, description="The keys stored.")
    next_weekly_at: datetime | None = None
    next_monthly_at: datetime | None = None
    weekly_ran_at: datetime | None = None
    monthly_ran_at: datetime | None = None
    last_error: str | None = Field(
        default=None, description="Why the last scheduled run made no picks; null if it did."
    )


class ScoredFacts(ScreenerFacts):
    """What the screener knows of one security with PyQxel's composite score and its four
    themes (:func:`app.stats.picks.with_composite_scores`), as a list of picks gives them
    for its candidates and its holdings."""

    composite_score: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="PyQxel's score from 0 to 100: the mean of the theme scores below that "
        "could be had (at least two), with equal weights. Null for funds, for lists made "
        "before it was kept, and when fewer than two themes could be scored.",
    )
    composite_rank: int | None = Field(
        default=None,
        ge=1,
        description="Where composite_score ranks it among the candidates (1 the highest); "
        "for a holding, where it would rank among them; null when it has none.",
    )
    momentum_score: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="Its 12-month momentum (skipping the last month) as a percentile "
        "among its sector's stocks.",
    )
    quality_score: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="The mean of its sector percentiles for return on invested capital, "
        "operating margin, return on equity, and the Piotroski F-score, and of 100 minus "
        "its net debt to EBITDA percentile.",
    )
    value_score: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="The mean of its free cash flow yield percentile and of 100 minus its "
        "P/E, forward P/E, and EV/EBITDA percentiles in its sector, leaving out a multiple "
        "that is a loss.",
    )
    low_risk_score: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="100 minus its volatility percentile among its sector's stocks.",
    )


class PickCandidate(ScoredFacts):
    """A security the screener offered Claude, with the measures it led on."""

    lenses: list[str] = Field(
        description="The measures this security led the screener on, such as 12-month "
        "momentum or free cash flow yield."
    )
    first_pass_rank: int | None = Field(
        default=None,
        ge=1,
        description="Where the first pass over the whole screener ranked it (1 the most "
        "promising, parts taking turns); null when it named it not, or none was made.",
    )


class PicksUniverse(BaseModel):
    """The screener the candidates were drawn from."""

    securities: int = Field(ge=0, description="Securities in the screener.")
    own: bool = Field(description="Whether it is the person's own, built by their nightly refresh.")
    prices_as_of: date | None = Field(default=None, description="Date of the latest closes.")
    refreshed_at: datetime | None = None
    has_etfs: bool = Field(description="Whether the screener holds ETFs as well as stocks.")

    @field_validator("prices_as_of")
    @classmethod
    def _a_real_session(cls, value: date | None) -> date | None:
        """The session the prices closed on: a list saved before version 0.5.14 could name a
        market holiday, taken from one stray row, and is shown with the session before it."""
        return None if value is None else session_on_or_before(value)


class PicksCandidateRow(BaseModel):
    """One security the next list of picks would weigh."""

    symbol: str
    name: str
    asset_type: AssetType = "stock"
    sector: str | None = None
    lenses: list[str] = Field(description="The measures it led the screener on.")

    @field_validator("name")
    @classmethod
    def _tidy_name(cls, name: str) -> str:
        """Names stored in capitals, or split ("Amazon Com Inc"), are tidied as read."""
        return tidy_name(name)

    added: bool = Field(description="Whether it is one of the tickers you added.")


class PicksCandidateList(BaseModel):
    """The securities the next list of picks would weigh, for the settings given."""

    candidates: list[PicksCandidateRow] = Field(
        description="The screener's leaders, then the tickers added that it did not "
        "already offer."
    )
    missing: list[str] = Field(
        default_factory=list,
        description="Tickers added that the screener does not hold, so they are left out.",
    )
    own: bool = Field(description="Whether the screener is your own, built by your refresh.")


AccountDollars = Annotated[float, Field(ge=0, le=1e9, allow_inf_nan=False)]
"""Dollars in one account: cash to trade, or new money to invest."""


class PicksAccountHolding(BaseModel):
    """One security held in one account."""

    symbol: str
    shares: float = Field(gt=0)
    value: float | None = Field(
        default=None, description="Its value in dollars; null when unpriced."
    )
    money_market: bool = Field(
        default=False, description="Whether it is a money-market fund, which counts as cash."
    )


class PicksAccount(BaseModel):
    """One portfolio (account) when the picks are planned for each account apart."""

    portfolio: int = Field(description="The portfolio's number, which the plan names it by.")
    name: str
    account_type: str | None = Field(
        default=None,
        description="What kind of account it is, such as roth_ira; null when not said.",
    )
    sales_taxed: bool | None = Field(
        default=None,
        description="Whether selling at a gain in it may owe tax for this list: false where "
        "sales are not taxed or the person marked it so, null when its type was never said.",
    )
    contribution_room: float | None = Field(
        default=None,
        description="New money that may still go into it this year, as the person said.",
    )
    cash: float | None = Field(
        default=None,
        description="When rebuilding: its cash to trade plus its money-market funds, in dollars.",
    )
    value: float | None = Field(
        default=None, description="When rebuilding: its priced holdings plus its cash, in dollars."
    )
    new_money: float | None = Field(
        default=None, description="When not rebuilding: the new money going into it, in dollars."
    )
    holdings: list[PicksAccountHolding] = Field(default_factory=list)


class PicksHolding(BaseModel):
    """A security the person already holds, across the portfolios they chose to show."""

    symbol: str
    shares: float = Field(gt=0)
    accounts: list[str] = Field(description="Each portfolio holding it, with its shares.")
    value: float | None = Field(
        default=None,
        description="Shares times the price (the screener's, else a quote when rebuilding; "
        "a money-market fund at $1); null when unpriced.",
    )
    weight: float | None = Field(
        default=None,
        description="Its share of the priced holdings shown, as a decimal; when rebuilding, "
        "of the whole portfolio, cash included.",
    )
    price: float | None = Field(default=None, description="The price it was valued at.")
    money_market: bool = Field(
        default=False,
        description="Whether it is a money-market fund, which counts as cash: spent on the "
        "picks when rebuilding, never sold by an order of its own.",
    )
    sales_taxed: bool | None = Field(
        default=None,
        description="Whether selling it may owe tax on a gain: true when a taxable account "
        "holds it, false when only accounts whose sales are not taxed do (an IRA, a 401(k), "
        "an HSA, a 529, or a portfolio in ``untaxed_portfolios``), null when "
        "the account type was never said.",
    )
    taxed_shares: float | None = Field(
        default=None,
        ge=0,
        description="Of ``shares``, those held in accounts whose sales may be taxed (a "
        "taxable account, or one whose type was never said); given only when the holding "
        "is also held where sales are not taxed, so ``sales_taxed`` (true) speaks for these "
        "shares alone.",
    )
    untaxed_shares: float | None = Field(
        default=None,
        ge=0,
        description="Of ``shares``, those held in accounts whose sales are not taxed (an "
        "IRA, a 401(k), an HSA, a 529, or a portfolio in ``untaxed_portfolios``); given only "
        "when the holding is held in both kinds of account.",
    )


class MissingData(BaseModel):
    """The stocks whose data PyQxel wanted for a list but could not gather, by kind, each
    list likeliest pick or holding first: a provider refused or failed, a daily limit ran
    out, or the person's wait was too short to reach them. Claude is told to search for
    them first, within a budget of searches."""

    news: list[str] = Field(
        default_factory=list, description="Stocks whose own news could not be fetched."
    )
    signals: list[str] = Field(
        default_factory=list,
        description="Stocks with no analysts' ratings, earnings surprises, or insiders' "
        "trades, which were wanted for them.",
    )
    peers: list[str] = Field(
        default_factory=list,
        description="Stocks without Finnhub's list of competitors, whose rivals come from "
        "the screener's industry match alone.",
    )
    filings: list[str] = Field(
        default_factory=list, description="Stocks whose SEC filings could not be read."
    )
    backdrop: list[str] = Field(
        default_factory=list,
        description='The market\'s news ("market news") and the deals\' ("deal news") when '
        "not one of their articles could be written up, so the snapshot gives them as "
        "headlines and summaries alone; empty when some were, or none was asked for.",
    )

    def symbols(self) -> list[str]:
        """Every stock missing something, each once, in the order first named."""
        return list(dict.fromkeys([*self.news, *self.signals, *self.peers, *self.filings]))


class MarketRegime(BaseModel):
    """Where the market stands as the picks are made: facts for Claude, never a rule."""

    index_vs_average: float = Field(
        description="SPY's last close over its 200-day average, less 1: 0.05 is 5% above it, "
        "-0.05 is 5% below."
    )
    index_volatility_1m: float = Field(
        ge=0, description="SPY's annualized volatility over the last month (21 sessions)."
    )
    index_volatility_1y: float = Field(
        ge=0, description="SPY's annualized volatility over the last year (252 sessions)."
    )
    portfolio_drawdown: float | None = Field(
        default=None,
        le=0,
        description="The holdings shown, at today's shares, valued daily over the past year: "
        "how far below their peak they are now (-0.08 is 8% below); null without holdings.",
    )
    as_of: date = Field(description="The day of the last close used.")


class RiskContribution(BaseModel):
    """How much one position adds to a plan's swings."""

    symbol: str
    share: float = Field(
        description="Its share of the plan's variance: its weight times its covariance with "
        "the plan, over the plan's variance. The shares of every position add to 1."
    )


class PlanRisk(BaseModel):
    """A list's estimated swings, from a year of its positions' daily returns: shown beside
    its target as advice, never acted on."""

    volatility: float = Field(
        ge=0,
        description="The plan's estimated annual volatility at the picks' weights, cash "
        "counted as steady, from a Ledoit-Wolf shrunk covariance of daily returns.",
    )
    beta: float | None = Field(
        default=None,
        description="The plan's beta against SPY over the same days: 1 moves with the "
        "market, below 1 less.",
    )
    target: float | None = Field(
        default=None,
        description="The annual volatility its risk tolerance aims to stay under: 12% for "
        "conservative, 16% for moderate; null for aggressive or none set.",
    )
    contributors: list[RiskContribution] = Field(
        default_factory=list,
        description="The positions that add the most to the plan's swings, largest first, at "
        "most five.",
    )
    left_out: list[str] = Field(
        default_factory=list,
        description="Picks with too little price history to count, left out of the estimate.",
    )
    days: int = Field(ge=0, description="The trading days of returns the estimate used.")
    as_of: date = Field(description="The day of the last close used.")


class PicksContext(BaseModel):
    """The data a list of picks is written from. All of it is sent to Claude, the
    candidates as a table."""

    profile: PicksProfile
    horizon: str = Field(description="The holding period in words.")
    horizon_weeks: float = Field(gt=0, description="The holding period in weeks.")
    today: date
    holding_from: datetime | None = Field(
        default=None,
        description="When the holding begins, New York time: now while the NYSE is open, "
        "else the next session's open.",
    )
    holding_until: datetime | None = Field(
        default=None,
        description="When it ends, New York time: the close of the period's last trading "
        "session (a 1 p.m. early close on some days before holidays). A week chosen over a "
        "weekend runs from Monday's open to Friday's close.",
    )
    universe: PicksUniverse
    candidates: list[PickCandidate] = Field(
        max_length=MAX_CANDIDATES + MAX_ADDED_SYMBOLS + MAX_SHORTLIST + 50
    )
    first_pass: FirstPassResult | None = Field(
        default=None,
        description="The first pass over the whole screener, when one was made: its "
        "shortlist, in order, each with the reason it gave; the candidates it named carry "
        "their first_pass_rank.",
    )
    market: MarketContext | None = Field(
        default=None,
        description="The market backdrop: upcoming FOMC meetings, market holidays, major "
        "companies' earnings reports, and IPOs, and the newest market headlines.",
    )
    deal_headlines: list[NewsHeadline] = Field(
        default_factory=list,
        description="The headlines on mergers and acquisitions that look most "
        "market-moving, newest first.",
    )
    forex_headlines: list[NewsHeadline] = Field(
        default_factory=list,
        description="The same of the currency news: the dollar and exchange rates.",
    )
    crypto_headlines: list[NewsHeadline] = Field(
        default_factory=list, description="The same of the cryptocurrency news."
    )
    sectors: list[SectorSnapshot] = Field(
        default_factory=list,
        description="The whole screener's stocks, then each sector's, as medians: what a "
        "candidate's figures compare against.",
    )
    news_focus: str | None = Field(
        default=None,
        description="How each company's news and SEC filings were chosen for the holding "
        "period: how far back they reach and what was favored.",
    )
    candidate_events: list[CandidateEvents] = Field(
        default_factory=list,
        max_length=WHOLE_SCREENER_EVENTS,
        description="Recent news and SEC filings of the candidates likeliest to be picked: "
        "the stocks that led on the most measures, then the largest.",
    )
    holdings: list[PicksHolding] = Field(
        default_factory=list,
        description="What the person already holds in the portfolios they chose to show, "
        "largest first; empty when they chose none.",
    )
    rebuild: bool = Field(
        default=False,
        description="Whether the holdings are to be turned into the picks, the whole "
        "portfolio reallocated.",
    )
    cash: float | None = Field(
        default=None,
        description="When rebuilding: the money-market funds held plus the cash available "
        "to trade, in dollars.",
    )
    portfolio_value: float | None = Field(
        default=None,
        description="When rebuilding: the priced holdings plus cash, in dollars, which the "
        "picks' weights divide.",
    )
    untaxed_account: bool = Field(
        default=False,
        description="Whether the person said the picks are bought in an account where "
        "selling at a gain owes no tax.",
    )
    per_account: bool = Field(
        default=False,
        description="Whether the plan is made for each account apart: two or more portfolios "
        "rebuilt with each one's cash, or given each one's new money.",
    )
    portfolios: list[int] = Field(
        default_factory=list,
        description="The numbers of the saved portfolios whose holdings were shown, in the "
        "order chosen; empty for none, and in lists made before it was kept.",
    )
    accounts: list[PicksAccount] = Field(
        default_factory=list,
        description="With ``per_account``: each portfolio (account), its tax status, cash or "
        "new money, and holdings. The combined holdings stay in ``holdings``.",
    )
    untaxed_portfolios: list[int] = Field(
        default_factory=list,
        description="The portfolios whose sales count as untaxed for this list whatever "
        "their account type, as the person marked them (every one shown with "
        "``untaxed_account``); each holding's ``sales_taxed`` already reflects it.",
    )
    holding_figures: list[ScoredFacts] = Field(
        default_factory=list,
        description="The screener's figures for those holdings it holds, sent to Claude "
        "as a table.",
    )
    competitor_figures: list[ScreenerFacts] = Field(
        default_factory=list,
        max_length=MAX_COMPETITOR_FIGURES,
        description="The screener's figures for the competitors named in ``competitors`` "
        "that are not already in another table, sent to Claude as a table.",
    )
    web_research: WebResearch | None = Field(
        default=None,
        description="What a web search made for these picks found, each fact with its "
        "sources; null when the web was not searched.",
    )
    additional_context: str | None = Field(
        default=None, description="The person's additional context. " + EXTRA_CONTEXT_DESCRIPTION
    )
    notice: str | None = Field(default=None, description="Anything missing from the data.")
    missing_data: MissingData | None = Field(
        default=None,
        description="The stocks whose news, signals, competitors, or filings could not be "
        "gathered; null when nothing wanted is missing, and for lists made before December "
        "2026.",
    )
    regime: MarketRegime | None = Field(
        default=None,
        description="Where the market stands: SPY against its 200-day average, its "
        "volatility over a month and a year, and the holdings' drawdown from their peak; "
        "null when SPY's closes could not be had, and for lists made before December 2026.",
    )


class PickAlternative(BaseModel):
    """Where a pick's money goes when the pick runs away from its buy order: it opens at or
    above ``switch_above`` before the order fills, or the order is given up unfilled (at
    its ``move_on`` or ``cancel_after``). The money buys another candidate, or with
    ``kind`` ``add_to_pick`` more of another pick, at market at that session's open, or at
    the next session's open after the order's last session."""

    symbol: str = Field(
        description="Ticker of a candidate in the table that is not among the picks and "
        "not held; with kind add_to_pick, another of the picks."
    )
    kind: Literal["candidate", "add_to_pick"] = Field(
        default="candidate",
        description="``candidate``: buy a candidate that is not a pick; ``add_to_pick``: add "
        "the money to another pick, named in symbol, when that pick is the best place for it.",
    )
    name: str = Field(description="The company's or fund's name.")
    reason: str = Field(description="Why it is the next best use of the same money, in a sentence.")
    switch_above: float | None = Field(
        default=None,
        description="The pick's price, in its currency, at or above which (when it opens "
        "there, or is quoted there before the open) its buy order is canceled and this is "
        "bought instead: the price at which this becomes the better buy, so it sits just "
        "above the pick's limit (at most 1% above it), and above the pick's price. Null to "
        "switch only when the order is given up unfilled.",
    )


class PickOrder(BaseModel):
    """How to buy one pick at a typical US broker, and how to guard it once bought.

    Every field maps to a choice on a broker's order ticket: the order type, its prices,
    and how long it stays open (its time in force). The app turns it into the steps to
    follow, and measures the pick's performance by whether, when, and at what price the
    order would have filled.
    """

    order_type: Literal["market", "limit", "stop_limit"] = Field(
        description="``market`` buys at the next price available; ``limit`` buys only at "
        "limit_price or lower; ``stop_limit`` waits until the price rises to stop_price, "
        "then buys at limit_price or lower (to buy a breakout without chasing it)."
    )
    limit_price: float | None = Field(
        default=None,
        description="The most to pay per share, in the security's currency; required for "
        "limit and stop_limit orders, null for market orders.",
    )
    stop_price: float | None = Field(
        default=None,
        description="For a stop_limit order, the price that sets it off; at or below "
        "limit_price. Null otherwise.",
    )
    time_in_force: Literal["day", "gtc"] = Field(
        description="``day``: canceled at the close if not filled; ``gtc``: good 'til "
        "canceled, left open for good_for_days trading days."
    )
    good_for_days: int | None = Field(
        default=None,
        description="For a gtc order, how many trading sessions to leave it open before "
        "canceling it, at most the holding period's; null for a day order.",
    )
    if_unfilled: Literal["skip", "buy_at_market"] = Field(
        description="The contingency when the order never fills: ``skip`` keeps the money "
        "in cash; ``buy_at_market`` buys at the next session's open after it is canceled."
    )
    instead: PickAlternative | None = Field(
        default=None,
        description="For a limit or stop_limit order, another candidate to buy with the "
        "same money, or another pick to add it to, if the pick runs away before the order "
        "fills; it takes the place of if_unfilled. Null for none, and always null for a "
        "market order.",
    )
    move_after: int | None = Field(
        default=None,
        ge=1,
        description="For a limit or stop_limit order, how many sessions to wait for it to "
        "fill before giving up: it is canceled at that session's close, and its money moves "
        "at the next open (to instead, else as if_unfilled says). It shortens the order's "
        "own life, never lengthens it. Null to wait as long as the order is open.",
    )
    move_on: date | None = Field(
        default=None,
        description="Set by the app; leave null. The last session the order waits before "
        "its money moves, New York date, from move_after.",
    )
    return_at_limit: float | None = Field(
        default=None,
        description="The return you expect over the holding period if the pick is bought at "
        "its limit_price (at the latest price for a market order), as a decimal: the "
        "central case.",
    )
    upside_at_limit: float | None = Field(
        default=None,
        description="The gain in a good but plausible case over the period, from the same "
        "price, as a decimal.",
    )
    downside_at_limit: float | None = Field(
        default=None,
        description="The loss in a bad but plausible case over the period, from the same "
        "price, as a negative decimal.",
    )
    limit_check: str | None = Field(
        default=None,
        description="One sentence checking the price: bought at limit_price (or the latest "
        "price for a market order), the pick is still one of the best picks for the "
        "period, and its upside clearly larger than its downside.",
    )
    stop_loss: float | None = Field(
        default=None,
        description="Once bought, a sell stop order at this price, below the purchase, to "
        "limit the loss; null for none.",
    )
    take_profit: float | None = Field(
        default=None,
        description="Once bought, a sell limit order at this price, above the purchase, to "
        "take the gain; null for none.",
    )
    cancel_after: date | None = Field(
        default=None,
        description="The last session the buy order stays open, New York date; set by the "
        "app from time_in_force and good_for_days.",
    )


class PickSell(BaseModel):
    """How to sell all or part of a holding when the portfolio is rebuilt, on the same
    order ticket as a buy."""

    symbol: str = Field(description="Ticker of a holding, as in the snapshot's holdings.")
    name: str = Field(description="The company's or fund's name.")
    action: Literal["sell", "trim"] = Field(
        description="``sell`` to sell all of it; ``trim`` to sell down to target_weight, "
        "when it is also among the picks."
    )
    target_weight: float = Field(
        ge=0,
        le=1,
        description="Its share of the portfolio after the plan, as a decimal: 0 for a sale "
        "of all of it, its pick's weight for a trim.",
    )
    reason: str = Field(description="Why sell it, citing the figures, in a sentence or two.")
    order_type: Literal["market", "limit"] = Field(
        description="``market`` sells at the next price available; ``limit`` sells only at "
        "limit_price or higher."
    )
    limit_price: float | None = Field(
        default=None, description="The least to take per share; required for a limit order."
    )
    time_in_force: Literal["day", "gtc"] = Field(
        description="``day``: canceled at the close if not filled; ``gtc``: left open for "
        "good_for_days trading days."
    )
    good_for_days: int | None = Field(
        default=None, description="For a gtc order, the sessions to leave it open."
    )
    cancel_after: date | None = Field(
        default=None,
        description="The last session the order stays open, New York date; set by the app.",
    )
    portfolio: int | None = Field(
        default=None,
        description="When the plan is made for each account: the number of the portfolio "
        "(account) that holds the shares to sell. Null otherwise.",
    )


class PickAllocation(BaseModel):
    """How much of a pick goes into one account, when the plan is made for each account."""

    portfolio: int = Field(description="The number of the portfolio (account) it is bought in.")
    weight: float = Field(
        ge=0,
        le=1,
        description="Its share in this account, as a decimal of all the money planned (every "
        "account together); a pick's shares across its accounts sum to its weight.",
    )
    dollars: float | None = Field(
        default=None, description="Set by the app; leave null. The weight in dollars."
    )
    claude_weight: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="Set by the app, and kept out of the schema Claude answers to: the "
        "share Claude itself planned in this account, when the app sized or limited the "
        "picks within each account; null when the split is Claude's own.",
        json_schema_extra=APP_ONLY,
    )


class Pick(BaseModel):
    """One security Claude would buy and hold for the period."""

    symbol: str = Field(description="Ticker, as in the candidates table.")
    name: str = Field(description="The company's or fund's name.")
    kind: Literal["stock", "etf"]
    conviction: Literal["low", "medium", "high"] = Field(
        description="How firmly the evidence supports this pick for this period."
    )
    weight: float = Field(
        ge=0, le=1, description="Its share of the money invested, as a decimal; weights sum to 1."
    )
    thesis: str = Field(
        description="Why this pick, for this period and profile, citing the figures behind it."
    )
    risk: str = Field(description="The main risk, and what would prove the pick wrong.")
    entry: str = Field(
        description="How to buy it: the order type, and at once or in steps, in a sentence."
    )
    exit: str = Field(
        description="When to sell or look again: at the end of the period, and on what "
        "earlier sign, in a sentence."
    )
    order: PickOrder | None = Field(
        default=None,
        description="The buy order to place, with its contingency, stop-loss, and profit "
        "target; null on lists made before orders were given.",
    )
    no_order: bool = Field(
        default=False,
        description="True only when rebuilding, for a holding you keep at no more than "
        "the weight it has now (kept as it is, or trimmed by a sell): nothing is bought, so "
        "its order serves only for its stop_loss and take_profit, which guard the shares "
        "kept; give the rest of the order as a market day order with if_unfilled skip, "
        "which is not placed. False for every pick that buys.",
    )
    sell_at_end: bool = Field(
        default=True,
        description="Whether to sell it by the end of the holding period. False only when "
        "the profile's sell_at_end is false and holding on is better; exit then says for "
        "how long, or until what.",
    )
    quoted_price: float | None = Field(
        default=None,
        description="Set by the app; leave null. The latest quote its order's prices were "
        "moved to, when the screener's prices were older than the last close.",
    )
    allocations: list[PickAllocation] = Field(
        default_factory=list,
        description="When the plan is made for each account: the account or accounts it is "
        "bought in, with its share in each. Empty otherwise.",
    )
    claude_weight: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="Set by the app, and kept out of the schema Claude answers to: the "
        "weight Claude gave the pick, when the app sized the stocks by risk "
        "(``PicksProfile.sizing``) or held them within its limits, and ``weight`` is the "
        "app's; null when the weight is Claude's own.",
        json_schema_extra=APP_ONLY,
    )


class PicksAnswer(BaseModel):
    """Claude's Picks for a holding period, ranked, with how they were chosen: what Claude
    writes, and the schema its answer is held to, in the app and in an exported prompt."""

    headline: str = Field(description="One sentence naming the idea behind the picks.")
    market_view: str = Field(
        description="A paragraph or two on how the market looks for this holding period, "
        "from the candidates and the market block."
    )
    approach: str = Field(
        description="A paragraph on how the picks were chosen for this period and risk "
        "tolerance, the assumptions made, and what the picks have in common."
    )
    picks: list[Pick] = Field(
        description="Five to ten picks for a list that is not recurring, eight to fifteen "
        "positions for a recurring one, best first; weights sum to 1."
    )
    sells: list[PickSell] = Field(
        default_factory=list,
        description="When rebuilding a portfolio: each holding to sell or trim, with its "
        "order; empty otherwise. Sells come before the buys they pay for.",
    )
    passed_over: list[str] = Field(
        description="Candidates a reader might have expected, each with why it was left out."
    )
    considerations: list[str] = Field(
        description="What to weigh before buying: taxes, trading costs, timing, "
        "concentration, and what would change the picks."
    )
    data_limitations: list[str] = Field(description="What the provided data cannot show.")
    handoff: str | None = Field(
        default=None,
        description="For a recurring investment that keeps picks past the period: a note "
        "for the next list of picks, to be pasted into its additional context. Null "
        "otherwise.",
    )
    written_by: str | None = Field(default=None, description=WRITTEN_BY_DESCRIPTION)
    account_notice: str | None = Field(
        default=None,
        description="Set by the app; leave null. What was changed in the plan for each "
        "account to make it fit, or why it is shown as one combined plan instead.",
    )


class PicksReport(PicksAnswer):
    """Claude's Picks for a holding period, ranked, with how they were chosen, and what
    the app changed as it settled them. The fields added here are the app's alone, so
    they are kept out of the schema Claude answers to (:class:`PicksAnswer`)."""

    limits_notice: str | None = Field(
        default=None,
        description="For a recurring list: which weights the app cut to keep each stock, "
        "and each sector's stocks together, within the limits for the profile's risk "
        "tolerance; null when it cut none.",
    )


class ModelUsage(BaseModel):
    """What one Claude model read and wrote for a list of picks."""

    model: str
    requests: int = Field(ge=0, description="Requests made to it.")
    input_tokens: int = Field(
        ge=0, description="Tokens read, beyond those read from or written to the prompt cache."
    )
    output_tokens: int = Field(ge=0, description="Tokens written, its thinking included.")
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    web_searches: int = Field(default=0, ge=0)
    dollars: float = Field(ge=0, description="About what they cost, at the model's base prices.")


class PicksUsage(BaseModel):
    """What Claude used to make a list of picks in the app, on the person's own Anthropic
    key: the first pass over the whole screener, when one was made for it, the web search,
    and the writing."""

    models: list[ModelUsage] = Field(description="Each model asked, the costliest first.")
    dollars: float = Field(
        ge=0, description="About what the list cost on the Anthropic key, at base prices."
    )
    articles_outside: bool = Field(
        default=False,
        description="Whether the prompt's news articles were written up in Claude outside "
        "the app, so none was read on the Anthropic key.",
    )
    articles_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = Field(
        default=None,
        description="The effort those article chats were written at, as the person noted it.",
    )


class TwinHolding(BaseModel):
    """One holding of a list's score-only twin."""

    symbol: str
    name: str | None = None
    kind: Literal["stock", "etf"]
    weight: float = Field(ge=0, le=1, description="Its share of the twin's money.")
    composite_score: float | None = Field(
        default=None, description="PyQxel's composite score that chose a stock (0 to 100)."
    )


class PicksTwin(BaseModel):
    """A score-only portfolio built by rules alone from the same candidates as the list,
    measured beside it to show what Claude's judgment adds: Claude's funds at Claude's
    weights, and the stocks with the best composite scores in the rest, sized by risk and
    held within the profile's limits. Claude is never shown it."""

    holdings: list[TwinHolding] = Field(description="Funds first, then stocks best first.")
    turnover: float | None = Field(
        default=None,
        description="How much of its money changed from the previous twin's, as a decimal: "
        "half the sum of how far each weight moved; null without a previous twin.",
    )
    spread_cost: float | None = Field(
        default=None,
        description="Those changes' estimated cost in bid-ask spreads, as a decimal of the "
        "money, estimated as a list's are; null without a previous twin.",
    )


class PicksResponse(BaseModel):
    """A list of Claude's Picks together with the data it was written from."""

    app_version: str | None = Field(
        default=None,
        description="The PyQxel version that made it, as saved; null when it was made before "
        "versions were recorded, or ``pre-release`` before v0.1.0.",
    )

    id: UUID | None = Field(
        default=None, description="ID of the stored picks; null if they could not be saved."
    )
    report: PicksReport
    securities: list[ScreenedStock] = Field(
        default_factory=list,
        description="The screener's figures for each pick when the picks were made, in the "
        "picks' order; a pick the screener does not hold is left out.",
    )
    context: PicksContext
    model: str = Field(description="Claude model that made the picks.")
    effort: str | None = Field(
        default=None,
        description="How much effort Claude was asked to put in (low, medium, high, xhigh, "
        "or max); null when it was written outside the app.",
    )
    generated_at: datetime
    cached: bool = Field(
        default=False,
        description="Whether these picks were made earlier, at ``generated_at``, and reused.",
    )
    usage: PicksUsage | None = Field(
        default=None,
        description="What Claude used to make the list, when the app asked it; null for a "
        "list written outside the app or made before usage was kept.",
    )
    twin: PicksTwin | None = Field(
        default=None,
        description="The list's score-only twin, built by rules from the same candidates "
        "when the list was saved; null for a list saved before twins were kept (one is "
        "then built from its candidates where it is measured).",
    )
    plan_risk: PlanRisk | None = Field(
        default=None,
        description="The list's estimated annual volatility and beta beside its risk "
        "tolerance's target, as advice; null when its positions could not be priced over "
        "enough days, and for lists saved before December 2026.",
    )
    disclaimer: str = (
        "Generated by an AI model (Claude), not a licensed financial adviser, from the "
        "screener's historical figures and what you told it. No pick is a promise: any of "
        "them can lose money, and shorter holding periods are the least predictable. Check "
        "prices and news before buying; the decision and its risk are yours."
    )


class PicksSummary(BaseModel):
    """A stored list of picks, without its reasons or data."""

    app_version: str | None = Field(
        default=None,
        description="The PyQxel version that made it, as saved; null when it was made before "
        "versions were recorded, or ``pre-release`` before v0.1.0.",
    )

    id: UUID
    generated_at: datetime
    horizon: str = Field(description="The holding period in words.")
    risk_tolerance: str | None = None
    model: str
    effort: str | None = Field(
        default=None,
        description="How much effort Claude was asked to put in (low, medium, high, xhigh, "
        "or max); null when it was written outside the app.",
    )
    headline: str
    symbols: list[str] = Field(description="The picks' tickers, best first.")


class PicksList(BaseModel):
    """An account's stored lists of picks, newest first."""

    items: list[PicksSummary]


class ReviewedPick(Pick):
    """One of Claude's Picks as a portfolio review is given it, with the screener's
    figures for it when it was picked."""

    metrics: ScreenedStock | None = Field(
        default=None,
        description="The screener's figures for the pick at the time; null when the "
        "screener did not hold it.",
    )


class PicksForReview(BaseModel):
    """The account's latest Claude's Picks, given to a portfolio review as candidates for
    new investments."""

    generated_at: datetime
    profile: PicksProfile = Field(description="What the picks were tailored to.")
    horizon: str = Field(description="The holding period they were made for, in words.")
    prices_as_of: date | None = Field(
        default=None, description="Date of the screener's closes the picks were made from."
    )
    headline: str
    market_view: str
    approach: str
    picks: list[ReviewedPick]


PicksBenchmark = Literal["SPY", "QQQ", "DIA", "IWM", "VTI"]
"""What a list of picks is compared with: a fund tracking a market index, which every
price key covers and whose adjusted closes count dividends, as an index's level does not."""

BENCHMARK_NAMES: dict[str, str] = {
    "SPY": "S&P 500 (SPY)",
    "QQQ": "Nasdaq-100 (QQQ)",
    "DIA": "Dow Jones Industrial Average (DIA)",
    "IWM": "Russell 2000 small caps (IWM)",
    "VTI": "US total stock market (VTI)",
}
"""Each benchmark's name as the app shows it."""

PicksScope = Literal["portfolio", "picks"]
"""What a rebuild's performance counts. ``portfolio``: everything held before the rebuild,
from the last close before the list, whether Claude kept it or sold it (a sale counts up
to its fill), so no choice of what to sell can flatter the return. ``picks``: only what
Claude said to hold, its picks, the holdings sold left out. The two are the same for a
list that did not rebuild a portfolio."""


class PickPerformance(BaseModel):
    """How one pick has done since the list was made."""

    symbol: str
    weight: float = Field(ge=0, le=1, description="Its share of the money at the start.")
    start_price: float | None = Field(
        default=None, description="Its adjusted close the list is measured from."
    )
    latest_price: float | None = Field(
        default=None, description="Its latest adjusted close, or the last in the period."
    )
    gain: float | None = Field(
        default=None,
        description="Its gain or loss since the start, as a decimal, dividends counted; "
        "null when it could not be priced.",
    )
    contribution: float | None = Field(
        default=None,
        description="What it added to the list's return: its weight times its gain.",
    )
    status: Literal["held", "waiting", "not_filled", "sold", "unpriced", "check_sold"] = Field(
        default="held",
        description="``held``: bought and still held, or held to the period's end; "
        "``waiting``: its buy order is still open, unfilled; ``not_filled``: the order "
        "never filled and the money stayed in cash; ``sold``: its stop-loss or profit "
        "target sold it; ``unpriced``: no prices; ``check_sold``: a Claude check's advice "
        "sold it (only with ``include_checks``).",
    )
    filled_on: date | None = Field(default=None, description="The day its buy order filled.")
    sold_on: date | None = Field(
        default=None, description="The day its stop-loss or profit target sold it."
    )
    sold_by: Literal["stop_loss", "take_profit"] | None = Field(
        default=None, description="Which order sold it."
    )
    switched_to: str | None = Field(
        default=None,
        description="The alternative bought with its money in its place (its order's "
        "``instead``), when the pick ran away before its order filled; its prices and "
        "gain are then the alternative's.",
    )
    added_to_pick: bool = Field(
        default=False,
        description="Whether ``switched_to`` is another of the picks that its money was "
        "added to (an alternative of kind ``add_to_pick``), rather than a candidate bought "
        "in its place.",
    )
    note: str | None = Field(
        default=None, description="What happened to its orders, in a sentence."
    )
    source: Literal["pick", "check_buy"] = Field(
        default="pick",
        description="A pick of the list, or (only with ``include_checks``) a buy a Claude "
        "check suggested, whose ``weight`` is the money it was given.",
    )
    bought_after: date | None = Field(
        default=None, description="For a check's buy: the trading day the check read."
    )


class CheckMark(BaseModel):
    """A Claude check's sale or buy, marked on the adjusted performance's chart, on
    ``date``, the session it happened in."""

    date: date
    symbol: str
    action: Literal["sell", "trim", "buy", "add"] = Field(
        description="``sell`` or ``trim`` at the open after the check; ``buy``, or ``add`` "
        "to a pick, when its order filled."
    )
    price: float | None = Field(default=None, description="The price it sold or filled at.")


class PerformancePoint(BaseModel):
    """The list's and the benchmark's gain since the start, on one trading day."""

    date: date
    picks: float | None = None
    benchmark: float | None = None


class RiskStats(BaseModel):
    """Risk and skill measures of daily returns: the drawdown always, and the rest once
    there are about a month of trading days (``trading_days`` of 20 or more), since a
    ratio taken from a week of returns is noise."""

    trading_days: int = Field(ge=0, description="Daily returns the measures are taken from.")
    max_drawdown: float | None = Field(
        default=None,
        description="The largest fall from a high, as a negative decimal; 0 when it never " "fell.",
    )
    volatility: float | None = Field(
        default=None, description="The daily returns' standard deviation, yearly, a decimal."
    )
    sharpe_ratio: float | None = Field(
        default=None,
        description="Yearly return beyond 4-week Treasury bills, per unit of volatility.",
    )
    sortino_ratio: float | None = Field(
        default=None, description="As the Sharpe ratio, counting only the days below cash."
    )
    beta: float | None = Field(
        default=None, description="How much it moved with the benchmark: 1 moves alike."
    )
    alpha: float | None = Field(
        default=None,
        description="Yearly return beyond what its beta to the benchmark explains, a decimal.",
    )
    information_ratio: float | None = Field(
        default=None,
        description="Yearly return beyond the benchmark, per unit of how far it strayed "
        "from it.",
    )


class PicksListStats(BaseModel):
    """How well one list did beyond its return: its risk beside the benchmark's, and how
    many of its picks beat the benchmark."""

    picks: RiskStats
    benchmark: RiskStats | None = None
    priced: int = Field(ge=0, description="Picks with a gain to compare.")
    beat_benchmark: int = Field(
        ge=0, description="Of them, those whose gain beat the benchmark's over the period."
    )
    best_symbol: str | None = None
    best_gain: float | None = Field(default=None, description="The best pick's gain.")
    worst_symbol: str | None = None
    worst_gain: float | None = Field(default=None, description="The worst pick's gain.")


class PicksPerformance(BaseModel):
    """How a list of picks has done since it was made, held as Claude weighted it and
    never rebalanced, against a benchmark, until its holding period ends."""

    id: UUID
    benchmark: PicksBenchmark
    benchmark_name: str
    start: date | None = Field(
        default=None,
        description="The trading day whose close the list is measured from: the last close "
        "before the picks were made.",
    )
    as_of: date | None = Field(
        default=None,
        description="The last trading day measured: today's latest, or the "
        "last of the holding period once it has ended.",
    )
    ends_on: date = Field(description="The day the holding period ends; tracking stops then.")
    ended: bool = Field(description="Whether the holding period is over.")
    total_return: float | None = Field(
        default=None,
        description="The list's gain or loss since the start, as a decimal: each pick's gain "
        "times its weight, among the picks that could be priced.",
    )
    benchmark_return: float | None = None
    excess_return: float | None = Field(
        default=None, description="The list's return minus the benchmark's."
    )
    picks: list[PickPerformance] = Field(default_factory=list)
    series: list[PerformancePoint] = Field(
        default_factory=list, description="Each trading day's gain since the start."
    )
    notice: str | None = Field(default=None, description="What could not be priced, if any.")
    stats: PicksListStats | None = Field(
        default=None, description="Its risk, and how many picks beat the benchmark."
    )
    scope: PicksScope = Field(
        default="portfolio", description="What was counted: see ``PicksScope``."
    )
    rebuild: bool = Field(
        default=False,
        description="Whether the list rebuilt a portfolio, so the two scopes can differ.",
    )
    sales_return: float | None = Field(
        default=None,
        description="What the holdings a rebuild sold added to the return, as a decimal: "
        "their move from the last close before the list to each sale, counted in the "
        "``portfolio`` scope and left out of ``picks``; null when nothing was sold.",
    )
    order_cost: float | None = Field(
        default=None,
        description="What the buy orders' limits, switches, deadlines, and alternatives "
        "gained (positive) or cost (negative) against buying every pick at market at the "
        "first open, as a decimal of the list's money, each order's exits kept alike; null "
        "when no pick had an order to compare.",
    )
    idle_money: float | None = Field(
        default=None,
        description="The share of the list's money that sat in cash for at least one "
        "session waiting for a buy order to fill, or after one never did; null when no "
        "pick had an order.",
    )
    idle_sessions: float | None = Field(
        default=None,
        description="How many sessions that money sat in cash, on average, weighted by "
        "money; null when none sat idle.",
    )
    order_review: str | None = Field(
        default=None,
        description="How each limit or stop-limit buy went, a line each (filled, switched, "
        "or missed, and why), for the next list's handoff; null when the list had none.",
    )
    spread_cost: float | None = Field(
        default=None,
        description="The planned trades' estimated cost in bid-ask spreads, as a decimal of "
        "the money: each security's estimated half-spread, by how much it trades a day, "
        "times the share of the money bought or sold in it (all of each pick for new money).",
    )
    turnover: float | None = Field(
        default=None,
        description="How much of the portfolio a rebuild planned to trade, as a decimal of "
        "its value: half the sum of how far each security's and cash's target is from its "
        "weight before the list; null for a list that rebuilt nothing.",
    )
    through_next_open: bool = Field(
        default=False,
        description="Whether the move from the period's last close to the next session's "
        "open was counted, as asked; ``next_open`` says whether it could be.",
    )
    next_open: date | None = Field(
        default=None,
        description="The session whose open the list was measured to, with "
        "``through_next_open``; null when not asked, or when that open has not happened "
        "yet (``notice`` then says so, and the list is measured to the last close).",
    )
    include_checks: bool = Field(
        default=False,
        description="Whether the plan was adjusted by every Claude check's advice, as asked: "
        "each sell or trim at the open after its check, each suggested buy replayed as a "
        "list's buys are, and money a check held kept as cash.",
    )
    check_marks: list[CheckMark] = Field(
        default_factory=list,
        description="The checks' sales and filled buys, oldest first; empty unless "
        "``include_checks``.",
    )
    twin: "PicksTwinPerformance | None" = Field(
        default=None,
        description="The list's score-only twin beside it, as ``GET /picks/{id}/twin`` "
        "answers for the same benchmark and scope, measured with the list so it is priced "
        "once; given only by ``GET /picks/{id}/performance`` without ``include_checks`` or "
        "``through_next_open``, and null elsewhere or when it was not measured with the list "
        "(ask ``/twin`` then).",
    )


class PicksScorecard(BaseModel):
    """PyQxel's scorecard of a routine's recent lists, measured by the app for the handoff
    to the next list: each list against the S&P 500, its planned turnover, how its picks'
    outcomes fell against Claude's ranges, and how the names it sold did against those it
    bought over the next four weeks. Never the twin."""

    lists: int = Field(
        default=0,
        ge=0,
        description="The lists counted: the routine's last 13 whose period is over.",
    )
    excess: float | None = Field(
        default=None, description="Their average return beyond the S&P 500 (SPY), as a decimal."
    )
    noise: float | None = Field(
        default=None,
        description="Twice the standard deviation of their excess returns over the square "
        "root of their count: an average within this of zero could be luck. Null under two.",
    )
    turnover: float | None = Field(
        default=None,
        description="Their average planned turnover, as a share of the portfolio; null when "
        "none rebuilt.",
    )
    ranged_picks: int = Field(
        default=0, ge=0, description="Bought picks with an upside, a downside, and a return."
    )
    above_upside: float | None = Field(
        default=None, description="Of them, the share that ended above their upside."
    )
    below_downside: float | None = Field(
        default=None, description="Of them, the share that ended below their downside."
    )
    limit_correlation: float | None = Field(
        default=None,
        description="The correlation between each pick's return_at_limit and its realized "
        "return; null under five such picks.",
    )
    follow_lists: int = Field(
        default=0,
        ge=0,
        description="Lists with four weeks of prices after them, for the trades' follow-up.",
    )
    sold_return: float | None = Field(
        default=None,
        description="The names those lists sold, their average return over the four weeks "
        "after each list.",
    )
    bought_return: float | None = Field(
        default=None,
        description="The names they newly bought, their average return over the same weeks.",
    )


class PicksTwinPerformance(BaseModel):
    """One list's score-only twin, measured beside the list: what rules alone would have
    done with the same candidates on the same days."""

    performance: PicksPerformance | None = Field(
        default=None,
        description="The twin bought at market at the first open and held to the period's "
        "end, measured as a list is (its holdings in ``picks``, its trading since the "
        "previous twin in ``turnover`` and ``spread_cost``); null when the list has no twin, "
        "since none of its candidate stocks had a score.",
    )
    claude_return: float | None = Field(
        default=None,
        description="The list's own return over its days, in the scope asked, as a decimal.",
    )
    versus: float | None = Field(
        default=None,
        description="The list's return minus the twin's: what Claude's choices added "
        "(positive) or cost, before taxes; null when either is unknown.",
    )


PicksPerformance.model_rebuild()


class PicksRecordRequest(BaseModel):
    """Stored lists of picks to measure together as one record."""

    ids: list[UUID] = Field(
        min_length=1,
        max_length=20,
        description="The lists, up to 20, from ``/picks/performance``.",
    )
    benchmark: PicksBenchmark = Field(default="SPY", description="What to measure them against.")
    scope: PicksScope = Field(
        default="portfolio", description="What each rebuild counts: see ``PicksScope``."
    )
    other_scope: list[UUID] = Field(
        default_factory=list,
        max_length=20,
        description="Lists measured in the other scope than ``scope``, each chosen apart.",
    )
    through_next_open: Literal[False] = Field(
        default=False,
        description="Always false: the move from a period's last close to the next open is "
        "measured only for one list (``/{id}/performance``). A record would count it twice, "
        "since the next list's whole-portfolio view already starts from that close.",
    )
    include_checks: bool = Field(
        default=False,
        description="Measure each list adjusted by its Claude checks' advice, as "
        "``/{id}/performance`` does with ``include_checks``.",
    )


class ListOrderCost(BaseModel):
    """What one list's buy orders gained or cost against market buys, for the record's
    trend."""

    id: UUID
    start: date | None = Field(default=None, description="The close the list is measured from.")
    order_cost: float | None = Field(
        default=None, description="As ``PicksPerformance.order_cost``."
    )
    idle_money: float | None = Field(
        default=None, description="As ``PicksPerformance.idle_money``."
    )
    idle_sessions: float | None = Field(
        default=None, description="As ``PicksPerformance.idle_sessions``."
    )


class MeanInterval(BaseModel):
    """An average with its 95% interval: the range the true average likely lies in, given
    how much the values varied and how many there are."""

    mean: float
    low: float
    high: float
    t_stat: float | None = Field(
        default=None,
        description="The average over its standard error: beyond about 2, unlikely to be "
        "luck alone; null when the values never varied.",
    )
    count: int = Field(ge=0, description="Values averaged.")


class SharpeEvidence(BaseModel):
    """Whether the record's Sharpe ratio beats the benchmark's by more than luck, allowing
    for its returns' skew and fat tails (Lo 2002; Bailey and López de Prado 2012)."""

    sharpe: float = Field(description="The record's Sharpe ratio, yearly.")
    benchmark_sharpe: float = Field(description="The benchmark's over the same days, yearly.")
    standard_error: float = Field(ge=0, description="The Sharpe ratio's standard error, yearly.")
    probabilistic: float = Field(
        ge=0,
        le=1,
        description="The probabilistic Sharpe ratio: the chance the record's true Sharpe "
        "ratio is above the benchmark's.",
    )
    trading_days: int = Field(ge=0)
    days_needed: int | None = Field(
        default=None,
        description="Trading days of record needed to tell the lead from luck at 95% "
        "confidence (the minimum track record length); null when it is not ahead.",
    )
    weeks_more: int | None = Field(
        default=None,
        description="Weeks more of record needed at this pace; 0 once long enough; null "
        "when it is not ahead.",
    )


class WinShare(BaseModel):
    """The share of lists that beat the benchmark, with its 95% Wilson interval."""

    share: float = Field(ge=0, le=1)
    low: float = Field(ge=0, le=1)
    high: float = Field(ge=0, le=1)


class FactorAlpha(BaseModel):
    """The record's yearly return beyond what its exposure to the market, size, value,
    and momentum factors explains, with its 95% interval and the exposures."""

    alpha: float
    low: float
    high: float
    loadings: dict[str, float] = Field(description="Each factor's beta.")
    trading_days: int = Field(ge=0)
    notice: str | None = Field(
        default=None, description="Which factors were used, when not all four."
    )


class RecordSkill(BaseModel):
    """What separates skill from luck in a record: intervals around its lead over the
    benchmark, the evidence in its Sharpe ratio, its factor-adjusted alpha, and its lead
    after estimated trading spreads."""

    excess: MeanInterval | None = Field(
        default=None, description="The lists' returns beyond the benchmark, per list."
    )
    daily_excess: MeanInterval | None = Field(
        default=None,
        description="The record's daily return beyond the benchmark, yearly, with "
        "Newey-West standard errors (5 lags).",
    )
    sharpe: SharpeEvidence | None = None
    beat: WinShare | None = Field(
        default=None, description="The share of lists that beat the benchmark."
    )
    alpha: FactorAlpha | None = Field(
        default=None, description="Null before about six months of trading days."
    )
    spread_cost: float | None = Field(
        default=None,
        description="The trades' estimated cost in bid-ask spreads, per list on average, as "
        "a decimal of the money: each security's estimated half-spread, by how much it "
        "trades a day, times the share of the money traded in it.",
    )
    excess_after_spreads: float | None = Field(
        default=None,
        description="The lists' average return beyond the benchmark less ``spread_cost``.",
    )
    verdict: str | None = Field(
        default=None, description="In a sentence: whether the lead can yet be told from luck."
    )


class RecordAiCost(BaseModel):
    """What Claude cost for the record's lists made in the app, on the Anthropic key, and
    that cost against the money invested, over a year at the lists' pace."""

    dollars: float = Field(ge=0, description="Every such list's cost added up, in dollars.")
    lists: int = Field(ge=0, description="Lists whose cost is known: those made in the app.")
    uncounted: int = Field(
        ge=0,
        description="Lists that add nothing: made outside the app, on a Claude plan, or "
        "made before costs were kept.",
    )
    yearly_dollars: float | None = Field(
        default=None,
        description="About what a year of lists costs at this pace: each list's cost times "
        "the lists of its holding period a year holds, averaged.",
    )
    yearly_share: float | None = Field(
        default=None,
        description="That yearly cost as a share of the money the lists invest, on average "
        "(a rebuild's portfolio value, else the amount asked); null when no list says.",
    )
    notice: str | None = Field(
        default=None, description="Which lists add nothing, and why, in a sentence."
    )


class TwinRecord(BaseModel):
    """The score-only twins of the record's lists run as one record, beside Claude's
    lists over the same lists and days: what Claude's judgment added."""

    lists: int = Field(ge=0, description="Lists whose twin could be measured.")
    total_return: float | None = Field(
        default=None, description="The twins' compounded return, a decimal."
    )
    benchmark_return: float | None = Field(
        default=None, description="The benchmark's over the twins' days."
    )
    claude_return: float | None = Field(
        default=None, description="Claude's lists' compounded return over the same lists."
    )
    average_excess: float | None = Field(
        default=None, description="The twins' average return beyond the benchmark, per list."
    )
    versus: float | None = Field(
        default=None,
        description="Claude's lists' average return minus their twins', per list: what "
        "Claude's choices added (positive) or cost.",
    )
    versus_each: list[float] = Field(
        default_factory=list,
        description="Each list's return minus its twin's, oldest first.",
    )
    versus_interval: MeanInterval | None = Field(
        default=None, description="``versus`` with its 95% interval, from two lists on."
    )
    stats: RiskStats | None = Field(default=None, description="The twins' risk, run as one.")
    series: list[PerformancePoint] = Field(
        default_factory=list,
        description="The twins' gain by day (``picks``) and the benchmark's.",
    )
    average_turnover: float | None = Field(
        default=None,
        description="How much of the twin's money changed from one list's twin to the "
        "next, on average; null when no twin follows another.",
    )
    spread_cost: float | None = Field(
        default=None,
        description="The twins' changes' estimated cost in spreads, per list on average; "
        "null when no twin follows another.",
    )


class PicksRecord(BaseModel):
    """The chosen lists run side by side as one record: each an equal share on the days
    it is held, so lists one after another chain and lists that overlap are blended."""

    benchmark: PicksBenchmark
    benchmark_name: str
    scope: PicksScope = Field(
        default="portfolio", description="What each rebuild counted: see ``PicksScope``."
    )
    include_checks: bool = Field(
        default=False, description="Whether each list was adjusted by its Claude checks."
    )
    lists: int = Field(ge=0, description="Lists chosen.")
    measured: int = Field(ge=0, description="Of them, those with a return and the benchmark's.")
    beat_benchmark: int = Field(ge=0, description="Of those measured, those that beat it.")
    average_excess: float | None = Field(
        default=None, description="The lists' average return beyond the benchmark, a decimal."
    )
    excess_spread: float | None = Field(
        default=None,
        description="How much that varied from list to list: the standard deviation of "
        "their excess returns, with two lists or more.",
    )
    total_return: float | None = Field(
        default=None, description="The record's compounded return, a decimal."
    )
    benchmark_return: float | None = Field(
        default=None, description="The benchmark's over the same days."
    )
    picks: RiskStats | None = None
    benchmark_stats: RiskStats | None = None
    series: list[PerformancePoint] = Field(
        default_factory=list, description="The record's and the benchmark's gain, by day."
    )
    notice: str | None = Field(default=None, description="What could not be measured, if any.")
    order_cost: float | None = Field(
        default=None,
        description="Every list's ``order_cost`` summed: what the buy orders gained or cost "
        "against market buys at each list's first open, in points of return; null when no "
        "list had orders to compare.",
    )
    idle_sessions: float | None = Field(
        default=None,
        description="The sessions money sat in cash waiting for buy orders, per list, on "
        "average: each list's idle money times its sessions, averaged over the lists "
        "with orders.",
    )
    order_costs: list[ListOrderCost] = Field(
        default_factory=list,
        description="Each list's order cost and idle cash, oldest first, to show the trend.",
    )
    average_turnover: float | None = Field(
        default=None,
        description="The chosen lists' planned ``turnover``, on average, among those that "
        "rebuilt a portfolio; null when none did.",
    )
    annual_turnover: float | None = Field(
        default=None,
        description="The same over a year: each list's turnover times the lists of its "
        "holding period a year holds (52 weekly ones), averaged; null when none rebuilt.",
    )
    first_made: datetime | None = Field(
        default=None,
        description="When the oldest list counted was made; null with none. Set by "
        "``/picks/track-record``.",
    )
    twin: TwinRecord | None = Field(
        default=None,
        description="The lists' score-only twins measured as one record beside them; null "
        "when no list's twin could be measured.",
    )
    skill: RecordSkill | None = Field(
        default=None,
        description="What separates skill from luck in the record; null with nothing measured.",
    )
    ai_cost: RecordAiCost | None = Field(
        default=None,
        description="What Claude cost for the lists made in the app; null with no list.",
    )
    after_tax_return: float | None = Field(
        default=None,
        description="``total_return`` after estimated taxes on the lists' sales: gains "
        "matched to their buys first in, first out within each portfolio, each calendar "
        "year's net gains in taxed lists taxed at 24% short term and 15% long term, a net "
        "loss carried forward; equal to ``total_return`` when no list was taxed. An "
        "estimate: no state tax, wash sales, or Claude checks' trades.",
    )
    tax_notice: str | None = Field(
        default=None,
        description="What the tax estimate leaves out, such as sales of positions held "
        "before the first list counted, whose cost is unknown.",
    )


class SavedPicks(PicksSummary):
    """A stored list of picks with how it has done, for the list of saved picks."""

    ends_on: date
    ended: bool
    total_return: float | None = None
    benchmark_return: float | None = None
    excess_return: float | None = None
    rebuild: bool = Field(
        default=False,
        description="Whether the list rebuilt a portfolio, so the two scopes can differ.",
    )
    scope: PicksScope = Field(
        default="portfolio", description="What this list's return counted: see ``PicksScope``."
    )
    horizon_weeks: float | None = Field(
        default=None,
        description="The holding period in weeks, for ``/picks/track-record``; null where the "
        "list records none.",
    )
    recurring: bool = Field(
        default=False,
        description="Whether the list was made as part of a routine, new picks each period.",
    )


class SavedPicksList(BaseModel):
    """An account's stored lists of picks, newest first, each with how it has done."""

    benchmark: PicksBenchmark
    benchmark_name: str
    scope: PicksScope = Field(
        default="portfolio", description="What each rebuild counts: see ``PicksScope``."
    )
    items: list[SavedPicks]
    notice: str | None = Field(
        default=None, description="Why some lists have no performance, if any."
    )
    include_checks: bool = Field(
        default=False, description="Whether each list was adjusted by its Claude checks."
    )


class ScheduleConflictCheck(BaseModel):
    """A schedule about to be saved, checked against the other kind: the screener refresh
    against the scheduled picks, or the picks against the refresh. A side left out is
    taken as stored."""

    nightly: NightlyRefreshSettings | None = Field(
        default=None, description="The screener refresh's schedule about to be saved."
    )
    picks: PicksScheduleSettings | None = Field(
        default=None, description="The scheduled picks about to be saved."
    )


class ScheduleConflicts(BaseModel):
    """Where scheduled picks would fall inside a screener refresh."""

    warnings: list[str] = Field(
        description="Each picks run that would start while the refresh runs, in words; "
        "such a run waits for the refresh to finish. Empty when none would."
    )


WAIT_CHOICES: tuple[int, ...] = (0, 60, 120, 300, 600, 900, 1200, 1800, 2700, 3600)
"""The waits offered, in seconds, as the web app's menu lists them. The two longest, 45
minutes and an hour, add something only when the whole screener is weighed, so other
reports leave them out (a wait that adds nothing is marked so)."""


class WaitGroupPlan(BaseModel):
    """What one group of securities gets within a wait: the holdings, the candidates
    likeliest to be picked, or the rest."""

    name: str = Field(description="The group, in words, e.g. Your holdings.")
    stocks: int = Field(ge=0, description="Stocks in the group whose own data is wanted.")
    with_news: int = Field(ge=0, description="Of them, those whose news is fetched.")
    with_signals: int = Field(
        ge=0, description="Of them, those that get analysts' ratings, earnings, and insiders."
    )
    articles_each: int = Field(
        ge=0, description="Full articles read for each of those with news, at most."
    )
    headlines_each: int = Field(ge=0, description="Headlines given for each, at most.")


class WaitPlan(BaseModel):
    """What one wait buys: how the time is split among the securities, by priority."""

    wait_seconds: int = Field(ge=0)
    minutes: int = Field(ge=1, description="Minutes of the Finnhub plan's limit it spans.")
    groups: list[WaitGroupPlan]
    articles: int = Field(ge=0, description="Company articles read in full, at most.")
    headlines: int = Field(ge=0, description="Company headlines given, at most.")
    market_articles: int = Field(ge=0, description="Market and deal stories read in full.")
    market_headlines: int = Field(
        ge=0, description="Market, deal, currency, and crypto headlines given, at most."
    )
    calendar_days: int = Field(ge=0, description="Days of earnings calendar it covers.")
    full_calendar_days: int = Field(ge=0, description="Days the whole calendar would cover.")
    peer_lists: int = Field(
        default=0,
        ge=0,
        description="Stocks, the likeliest first, that get Finnhub's own list of their "
        "competitors, beside those the screener's industry match names.",
    )
    complete: bool = Field(description="Whether nothing would be left out for lack of time.")
    more: str | None = Field(default=None, description="What a longer wait would add.")
    adds: bool = Field(
        default=True,
        description="Whether it can gather more than every shorter wait; a wait that cannot "
        "is not offered.",
    )
    estimated_seconds: int | None = Field(
        default=None,
        ge=0,
        description="About how long gathering the data takes with this wait, from the requests "
        "it needs, what the key has already sent this minute, and what is cached; null where "
        "not worked out.",
    )


class WaitPlans(BaseModel):
    """What each wait on offer would gather for a report, list of picks, or review."""

    per_minute: int | None = Field(
        description="Requests a minute the Finnhub key allows; null without one, when news "
        "comes from Alpha Vantage's shared feed and waiting adds nothing."
    )
    choices: list[WaitPlan]
    writing_seconds: int | None = Field(
        default=None,
        ge=0,
        description="About how long Claude takes in the app to think through and write the "
        "report once the data is gathered, on the app's model and effort, from what recent "
        "reports took; it comes after each choice's estimated_seconds. Taken outside the "
        "app, the model and effort chosen there set it instead. Null where not worked out.",
    )
    web_search_seconds: int | None = Field(
        default=None,
        ge=0,
        description="About how long the web search takes when it is on, between gathering "
        "and writing. Null where not worked out.",
    )
    full: WaitPlan | None = Field(
        default=None,
        description="The shortest wait that gathers everything the keys allow, which may "
        "be longer than any choice: past an hour, a list of picks can be made with it only "
        "in the background (POST /picks/background). Null without a Finnhub key, when "
        "waiting adds nothing, or when even seven hours would leave something out.",
    )


class FirstPassContext(BaseModel):
    """What one part of the first pass over the whole screener is given, besides its
    table of securities."""

    profile: PicksProfile
    horizon: str = Field(description="The holding period in words.")
    horizon_weeks: float = Field(gt=0)
    today: date
    added: list[str] = Field(description="Tickers the person added to weigh.")
    held: list[str] = Field(
        description="Tickers the person already holds, in the portfolios shown."
    )
    additional_context: str | None = None
    sectors: list[SectorSnapshot] = Field(
        description="The whole screener's medians, then each sector's."
    )
    prices_as_of: date | None = None
    part: int = Field(ge=1)
    parts: int = Field(ge=1)
    part_sectors: list[str] = Field(description="The sectors this part covers.")
    part_securities: int = Field(ge=0, description="Securities in this part.")
    eligible: int = Field(ge=0, description="Securities the whole first pass reads.")
    quota: int = Field(ge=1, description="Securities to name from this part.")
    purpose: Literal["picks", "review"] = Field(
        default="picks",
        description="What the shortlist is for: new picks, or securities a review of the "
        "person's portfolio may suggest buying, to improve what they hold.",
    )
