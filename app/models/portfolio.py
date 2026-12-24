"""Schemas for multi-asset requests: a set of symbols, or a weighted portfolio of them."""

import math
from collections import Counter
from datetime import date, datetime
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, Field, StringConstraints, model_validator

from app.models.accounts import AccountSettings
from app.models.stock import SYMBOL_PATTERN

MAX_SYMBOLS: int = 40
"""Most symbols one request may name; each is a separate price download."""

MAX_SHARES: float = 1e12
"""Most shares of one security a position may hold: more than any company has, and few
enough that every total stays a number."""

MAX_PORTFOLIOS: int = 5
"""Portfolios an account may save, numbered from 1."""

PortfolioNumber = Annotated[int, Field(ge=1, le=MAX_PORTFOLIOS)]
"""Which of the account's saved portfolios, from 1 to :data:`MAX_PORTFOLIOS`."""

MAX_PORTFOLIO_NAME: int = 40
"""Longest name a saved portfolio may be given."""

WEIGHT_TOLERANCE: float = 1e-6
"""How far portfolio weights may sum from one, absorbing rounding in clients."""

PortfolioPeriod = Literal["1y", "2y", "5y", "10y"]
"""Lookback windows of daily bars a multi-asset model may be fitted on."""

HistoryCut = Annotated[
    float | None,
    Field(
        gt=0,
        lt=1,
        description="Leave out any holding whose data starts so late that keeping it would "
        "cut more than this fraction (0.5 = half) off the history the others have, since "
        "the fit starts when every holding has data. Null keeps every holding with enough "
        "history of its own, however short the shared window.",
    ),
]
"""How much shared history a late-starting holding may cost before it is left out."""

PortfolioSymbol = Annotated[
    str,
    StringConstraints(strip_whitespace=True, to_upper=True, pattern=SYMBOL_PATTERN),
]
"""A ticker symbol, stripped and upper-cased."""


def _unique(symbols: list[str]) -> list[str]:
    """Reject a list naming any symbol twice, after normalization."""
    repeated = sorted(symbol for symbol, count in Counter(symbols).items() if count > 1)
    if repeated:
        raise ValueError(f"Symbols must be unique; repeated: {', '.join(repeated)}.")
    return symbols


SymbolList = Annotated[
    list[PortfolioSymbol],
    Field(min_length=2, max_length=MAX_SYMBOLS),
    AfterValidator(_unique),
]
"""Two to :data:`MAX_SYMBOLS` distinct symbols, normalized."""


class Holding(BaseModel):
    """One position in a portfolio."""

    symbol: PortfolioSymbol
    weight: float = Field(
        gt=0, le=1, description="Share of the portfolio's value, as a decimal (0.25 = 25%)."
    )


class Portfolio(BaseModel):
    """A long-only portfolio: distinct symbols with weights that sum to one."""

    holdings: list[Holding] = Field(min_length=1, max_length=MAX_SYMBOLS)

    @model_validator(mode="after")
    def _check_holdings(self) -> Self:
        """Reject repeated symbols and weights that do not sum to one."""
        _unique(self.symbols)
        total = math.fsum(holding.weight for holding in self.holdings)
        if abs(total - 1.0) > WEIGHT_TOLERANCE:
            raise ValueError(f"Weights must sum to 1; they sum to {total:.6g}.")
        return self

    @property
    def symbols(self) -> list[str]:
        """The portfolio's symbols, in the order given."""
        return [holding.symbol for holding in self.holdings]

    @property
    def weights(self) -> dict[str, float]:
        """Each symbol's weight."""
        return {holding.symbol: holding.weight for holding in self.holdings}


Matrix = list[list[float]]
"""A square matrix as rows, in the order of the response's ``symbols``."""


class CopulaRequest(BaseModel):
    """Assets whose dependence to model."""

    symbols: SymbolList
    period: PortfolioPeriod = Field(default="5y", description="Lookback window of daily bars.")
    max_history_cut: HistoryCut = None


class GaussianCopula(BaseModel):
    """A Gaussian copula: correlated, but with no tendency to crash together."""

    correlation: Matrix = Field(description="Correlation of the normal scores of the ranks.")
    log_likelihood: float
    aic: float


class StudentTCopula(BaseModel):
    """A Student t copula: correlated, with joint extremes likelier at fewer degrees of freedom."""

    correlation: Matrix = Field(description="sin(pi tau / 2) from Kendall's tau.")
    degrees_of_freedom: float = Field(
        description="Fitted by maximum likelihood; lower means more joint extremes."
    )
    degrees_of_freedom_at_bound: bool = Field(
        description="True when the fit reached the upper bound of 100: no sign of fat joint "
        "tails, and the copula is effectively Gaussian."
    )
    log_likelihood: float
    aic: float


class PairDependence(BaseModel):
    """How two assets move together, especially in extremes."""

    symbols: tuple[str, str]
    kendall_tau: float = Field(ge=-1, le=1, description="Rank correlation.")
    tail_dependence: float = Field(
        ge=0,
        le=1,
        description="Under the t copula, the limiting chance that one asset has an extreme "
        "day given the other does, in either tail. Zero under the Gaussian copula.",
    )
    empirical_lower_tail: float = Field(
        ge=0,
        le=1,
        description="Observed share of one asset's worst 5% of days on which the other was "
        "also in its worst 5%; about 0.05 for independent assets.",
    )
    empirical_upper_tail: float = Field(ge=0, le=1, description="The same for the best 5% of days.")
    own_kendall_tau: float | None = Field(
        default=None,
        ge=-1,
        le=1,
        description="Rank correlation over every day the two share, which can be longer than "
        "the window every holding shares; null when they share too few days.",
    )
    own_observations: int | None = Field(
        default=None, ge=1, description="Days ``own_kendall_tau`` is computed on."
    )


LeftOutReason = Literal["cash", "short_history", "late_start", "no_data"]
"""Why a holding was left out of a multi-asset model: ``cash`` for a money-market fund
or other holding whose price does not move; ``short_history`` for too few daily closes
in the window; ``late_start`` for history starting so late that keeping it would leave
the rest too few common days; ``no_data`` when its prices could not be fetched."""


class LeftOutHolding(BaseModel):
    """A holding a multi-asset model could not use, and why."""

    symbol: str
    reason: LeftOutReason
    detail: str = Field(description="The reason in words, e.g. how much history it has.")


class CopulaFitResponse(BaseModel):
    """Gaussian and Student t copulas fitted to several assets' daily returns, and compared."""

    symbols: list[str]
    period: PortfolioPeriod
    start: date = Field(description="First day whose return is in the fit.")
    end: date = Field(description="Last day whose return is in the fit.")
    observations: int = Field(ge=1, description="Days on which every asset has a return.")
    excluded_dates: int = Field(
        ge=0, description="Dates some assets traded but not all, left out of the fit."
    )
    kendall_tau: Matrix
    gaussian: GaussianCopula
    student_t: StudentTCopula
    preferred: Literal["gaussian", "student_t"] = Field(
        description="The copula with the lower AIC."
    )
    aic_difference: float = Field(
        ge=0,
        description="How much lower the preferred copula's AIC is. Above about 10 is strong "
        "evidence for it.",
    )
    pairs: list[PairDependence]
    left_out: list[LeftOutHolding] = Field(
        default_factory=list,
        description="Requested symbols the fit does not include; ``symbols`` are the rest.",
    )
    warnings: list[str] = Field(default_factory=list)
    notice: str | None = Field(
        default=None, description="Explains any part of the window without data."
    )
    history_cut: float = Field(
        default=0.0,
        ge=0,
        le=1,
        description="How much of the other holdings' history the latest-starting one would "
        "cut off, as a fraction, whether or not it was kept: 0 when all start together.",
    )


class HoldingShares(BaseModel):
    """A saved position: how many shares of a symbol the account holds."""

    symbol: PortfolioSymbol
    shares: float = Field(gt=0, le=MAX_SHARES, allow_inf_nan=False)


PortfolioName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_PORTFOLIO_NAME)
]
"""A saved portfolio's name, stripped."""


class HoldingsUpdate(BaseModel):
    """One of the account's portfolios in full, replacing what was saved; empty clears it."""

    holdings: list[HoldingShares] = Field(default_factory=list, max_length=MAX_SYMBOLS)
    name: PortfolioName | None = Field(
        default=None, description="A new name for the portfolio; null keeps its name."
    )

    @model_validator(mode="after")
    def _check_distinct(self) -> Self:
        _unique([holding.symbol for holding in self.holdings])
        return self


class HoldingValue(BaseModel):
    """A saved position valued at the latest price."""

    symbol: str
    shares: float
    name: str | None = None
    sector: str | None = None
    industry: str | None = None
    price: float | None = Field(
        default=None,
        description="Latest price in US dollars; a listing abroad's is converted at the "
        "latest reference rate. Null if unavailable.",
    )
    value: float | None = Field(default=None, description="``shares`` x ``price``, in dollars.")
    weight: float | None = Field(
        default=None,
        description="Share of the priced holdings' total value, as a decimal; null when "
        "the price is unavailable.",
    )
    cash: bool = Field(
        default=False,
        description="A money-market fund, held at a steady $1 a share: simulations hold it "
        "as cash, and it is left out of how the holdings move together.",
    )
    currency: str | None = Field(
        default=None, description="The currency the listing trades in, e.g. EUR or GBX (pence)."
    )
    kind: str | None = Field(
        default=None,
        description="What it is, as the provider classes it: EQUITY, ETF, MUTUALFUND, or "
        "MONEYMARKET; null when it does not say.",
    )
    local_price: float | None = Field(
        default=None,
        description="The latest price in ``currency``, for a listing priced in another "
        "currency than dollars; null for dollar listings.",
    )


def default_portfolio_name(portfolio: int) -> str:
    """The name of a portfolio never given one."""
    return f"Portfolio {portfolio}"


class HoldingsResponse(BaseModel):
    """One of the account's saved portfolios, valued now, in the order it was saved."""

    portfolio: PortfolioNumber = 1
    name: str = Field(default_factory=lambda: default_portfolio_name(1))
    holdings: list[HoldingValue]
    total_value: float = Field(description="Sum of the priced holdings' values.")
    priced_at: datetime
    notice: str | None = Field(
        default=None, description="Which holdings could not be priced, and why."
    )


GainWindow = Literal["1d", "1w", "1mo", "3mo", "6mo", "ytd", "1y", "2y", "3y", "5y", "10y"]
"""Windows a holding's gain or loss may be measured over, back from its latest close."""

ChangeUnavailable = Literal["cash", "too_new", "no_data"]
"""Why a holding has no change over a window: a money-market fund, whose price holds at $1
and whose return is paid as interest; a listing newer than the window; or no prices."""


class HoldingChange(BaseModel):
    """One holding's total return over a window, or why it has none."""

    symbol: str
    start: date | None = Field(
        default=None, description="Date of the close the change is measured from."
    )
    change: float | None = Field(
        default=None,
        description="Total return from ``start`` to the latest close, as a decimal, with "
        "dividends reinvested; null when ``unavailable`` says why there is none.",
    )
    unavailable: ChangeUnavailable | None = None
    detail: str | None = Field(default=None, description="Why there is no change, in words.")


class HoldingChangesResponse(BaseModel):
    """Each holding's total return since the same day, in the order asked."""

    window: GainWindow | None = Field(
        default=None, description="The preset window, or null for a custom ``since``."
    )
    start: date = Field(description="The window's first day.")
    changes: list[HoldingChange]


class HoldingRange(BaseModel):
    """One holding's lowest and highest prices over the last 52 weeks."""

    symbol: str
    low: float | None = None
    high: float | None = None
    latest: float | None = Field(default=None, description="The latest daily close.")
    unavailable: ChangeUnavailable | None = Field(
        default=None, description="Why there is no range: ``cash`` or ``no_data``."
    )
    detail: str | None = None


class HoldingRangesResponse(BaseModel):
    """Each holding's 52-week range, in the order asked."""

    ranges: list[HoldingRange]


class PortfolioSummary(AccountSettings):
    """One of the account's portfolio slots, without prices, and what kind of account it is."""

    portfolio: PortfolioNumber
    name: str
    holdings: int = Field(ge=0, description="How many holdings it has saved.")


class PortfolioList(BaseModel):
    """Every portfolio the account may save, saved or still empty, in order."""

    portfolios: list[PortfolioSummary]
