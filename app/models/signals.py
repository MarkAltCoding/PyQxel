"""Schemas for what analysts, earnings, and insiders say about a company, from Finnhub
and, for what it cannot give, the user's other keys."""

from datetime import date
from datetime import date as Day
from typing import Literal

from pydantic import BaseModel, Field

SignalsProvider = Literal["finnhub", "fmp", "eodhd", "alpha_vantage"]
"""A provider that can supply part of a stock's signals."""


class RecommendationMonth(BaseModel):
    """How many analysts rated the stock each way in one month."""

    period: date = Field(description="The month, as its first day.")
    strong_buy: int = Field(ge=0)
    buy: int = Field(ge=0)
    hold: int = Field(ge=0)
    sell: int = Field(ge=0)
    strong_sell: int = Field(ge=0)

    @property
    def total(self) -> int:
        """Analysts rating the stock that month."""
        return self.strong_buy + self.buy + self.hold + self.sell + self.strong_sell


class EarningsSurprise(BaseModel):
    """Reported earnings per share for one quarter against the analysts' estimate."""

    period: date = Field(
        description="The quarter's end, or, from Financial Modeling Prep, which gives no "
        "quarter, the day the results were reported."
    )
    year: int | None = None
    quarter: int | None = None
    actual: float | None = None
    estimate: float | None = None
    surprise: float | None = Field(default=None, description="Actual less estimate, per share.")
    surprise_percent: float | None = Field(
        default=None, description="The surprise as a decimal of the estimate (0.05 = 5%)."
    )
    currency: str | None = Field(
        default=None,
        description="A foreign company's currency for these figures, each for one share of its "
        "home listing, which may not be one US share; null when in the listing's own currency.",
    )


class EarningsDate(BaseModel):
    """A company's next scheduled earnings report."""

    date: Day
    hour: str | None = Field(
        default=None,
        description="``bmo`` before the market opens, ``amc`` after it closes, ``dmh`` "
        "during market hours; null when not announced.",
    )
    year: int | None = None
    quarter: int | None = None
    eps_estimate: float | None = None
    revenue_estimate: float | None = None
    currency: str | None = Field(
        default=None,
        description="A foreign company's currency for these estimates, the EPS for one share of "
        "its home listing, which may not be one US share; null when in the listing's own "
        "currency.",
    )


class InsiderTrade(BaseModel):
    """An open-market purchase or sale by a company insider, as filed on SEC Form 4."""

    name: str
    transaction_date: date
    filing_date: date | None = None
    code: str = Field(description="``P`` for a purchase, ``S`` for a sale.")
    shares: float = Field(description="Shares bought (positive) or sold (negative).")
    price: float | None = Field(default=None, description="Price per share.")
    value: float | None = Field(default=None, description="Shares times price, signed.")


class InsiderSentimentMonth(BaseModel):
    """Finnhub's monthly insider sentiment for a company."""

    month: date = Field(description="The month, as its first day.")
    mspr: float = Field(
        ge=-100,
        le=100,
        description="Monthly share purchase ratio: 100 when insiders only bought, -100 "
        "when they only sold.",
    )
    net_shares: float = Field(description="Shares insiders bought less shares they sold.")


class InsiderSummary(BaseModel):
    """Insiders' open-market trades over a window. Grants, option exercises, and tax
    withholding are left out, since they say nothing about insiders' views."""

    start: date
    end: date
    purchases: int = Field(ge=0)
    sales: int = Field(ge=0)
    insiders_buying: int = Field(ge=0)
    insiders_selling: int = Field(ge=0)
    shares_bought: float = Field(ge=0)
    shares_sold: float = Field(ge=0)
    value_bought: float = Field(ge=0, description="Value of purchases with a price.")
    value_sold: float = Field(ge=0, description="Value of sales with a price.")
    net_value: float = Field(description="Value bought less value sold.")


class PriceTarget(BaseModel):
    """The analysts' consensus price target, which only a paid Finnhub plan gives."""

    mean: float | None = Field(default=None, description="The average target price.")
    median: float | None = Field(default=None, description="The middle target price.")
    high: float | None = Field(default=None, description="The highest target price.")
    low: float | None = Field(default=None, description="The lowest target price.")
    analysts: int | None = Field(default=None, ge=0, description="Analysts with a target.")
    updated: date | None = Field(default=None, description="When the consensus last changed.")


class MarketSignals(BaseModel):
    """Analyst ratings, earnings results and dates, and insider trading for a company."""

    symbol: str
    recommendations: list[RecommendationMonth] = Field(
        description="Monthly analyst rating counts, newest first; empty without coverage."
    )
    earnings: list[EarningsSurprise] = Field(
        description="Recent quarters' reported against estimated EPS, newest first."
    )
    next_earnings: EarningsDate | None = Field(
        default=None,
        description="The next scheduled earnings report within three months, if announced.",
    )
    insiders: InsiderSummary | None = Field(
        default=None, description="Insiders' open-market trades; null when unavailable."
    )
    insider_trades: list[InsiderTrade] = Field(
        description="The newest open-market insider trades, newest first."
    )
    insider_sentiment: list[InsiderSentimentMonth] = Field(
        default_factory=list, description="Monthly insider sentiment for a year, newest first."
    )
    price_target: PriceTarget | None = Field(
        default=None,
        description="Analysts' consensus price target, in the listing's currency: from a "
        "paid Finnhub plan, Financial Modeling Prep (its free plan for large companies), "
        "or a paid EODHD or Alpha Vantage plan; null when none of the keys gives it.",
    )
    insider_window: tuple[date, date] | None = Field(
        default=None,
        exclude=True,
        description="The days insider trades were fetched for; null when they could not be.",
    )
    notice: str | None = Field(
        default=None, description="Says which parts no key could supply, if any."
    )
    sources: list[SignalsProvider] = Field(
        default_factory=list,
        description="The providers that supplied any part, Finnhub first; the other keys "
        "fill in the parts Finnhub cannot give.",
    )


class SignalsContext(BaseModel):
    """Analyst ratings, earnings, and insider trading as given to Claude."""

    recommendations: list[RecommendationMonth] = Field(
        description="The last few months of analyst rating counts, newest first."
    )
    earnings: list[EarningsSurprise]
    next_earnings: EarningsDate | None = None
    insiders: InsiderSummary | None = None
    insider_sentiment: list[InsiderSentimentMonth] = Field(
        default_factory=list, description="The last few months' insider sentiment."
    )
    price_target: PriceTarget | None = Field(
        default=None, description="Analysts' consensus price target, on a paid plan."
    )
