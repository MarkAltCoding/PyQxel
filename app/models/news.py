"""Schemas for company news from Finnhub or Alpha Vantage, the overview built from it,
and the news an analysis is written from."""

from datetime import date, datetime
from typing import Literal, Self

from pydantic import BaseModel, Field, PrivateAttr, field_validator

from app.core.text import tidy_summary

NewsProvider = Literal["finnhub", "alpha_vantage", "tiingo", "fmp", "eodhd"]

Sentiment = Literal["positive", "negative", "neutral"]
"""Whether an article reads as good, bad, or neither for the company."""
"""The providers news can come from: Finnhub first, then Tiingo's and Alpha Vantage's
paid plans."""


class NewsArticle(BaseModel):
    """One news article about a company."""

    published_at: datetime = Field(description="When the article was published, in UTC.")
    headline: str
    summary: str | None = Field(
        default=None,
        description="The publisher's summary, shortened; null when it has none, or only "
        "repeats the headline.",
    )
    source: str = Field(description="Publisher or aggregator, e.g. Reuters.")
    url: str
    category: str | None = Field(default=None, description="Finnhub's category, if any.")
    importance: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="How much the headline looks to matter, from 0 to 1: for market news, "
        "how market-moving it looks; for a company's news, how much it looks to matter for "
        "its shares, where an article mainly about another company scores below every one "
        "about this company. Both weigh the topics it names, its publisher, and how recent "
        "it is; null where not scored.",
    )
    about_company: bool | None = Field(
        default=None,
        description="For a company's news, whether the article is about the company rather "
        "than only mentioning it (its headline names it, its summary is about it, or the "
        "provider scores it relevant); null for market news and where not scored.",
    )
    tickers: list[str] | None = Field(
        default=None,
        description="The tickers the provider tagged the article with, as PyQxel writes "
        "them (BRK-B); null when it sends none.",
    )
    relevance: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="The provider's own score of how much a company's article is about "
        "the company, from 0 to 1 (Alpha Vantage's relevance score); null when it sends "
        "none.",
    )
    sentiment: float | None = Field(
        default=None,
        ge=-1,
        le=1,
        description="How good the news reads for the company, from -1 (bad) to 1 (good): "
        "Alpha Vantage's sentiment score toward the company where its feed sends one, "
        "EODHD's article polarity where its news is used, otherwise a reading of the "
        "headline's and summary's words; null where not scored.",
    )
    sentiment_label: Sentiment | None = Field(
        default=None,
        description="positive from 0.15 up, negative from -0.15 down, otherwise neutral; "
        "null where not scored.",
    )

    @field_validator("summary")
    @classmethod
    def _tidy(cls, summary: str | None) -> str | None:
        """Tidy what feeds mangle in a summary (:func:`~app.core.text.tidy_summary`)."""
        return None if summary is None else tidy_summary(summary) or None


class CompanyNews(BaseModel):
    """A company's news over a window, newest first, without duplicate headlines."""

    symbol: str
    start: date = Field(description="First day of the window.")
    end: date = Field(description="Last day of the window, today.")
    articles: list[NewsArticle]
    fetched_at: datetime = Field(description="When the provider was asked, in UTC.")
    stale: bool = Field(
        default=False,
        description="Whether Finnhub could not be reached and an earlier answer is shown.",
    )
    provider: NewsProvider = Field(
        default="finnhub",
        description="Where the articles came from: Finnhub's company news, Tiingo's or "
        "Financial Modeling Prep's (paid plans), EODHD's, or Alpha Vantage's market-wide "
        "feed (a paid plan), which covers the companies the latest thousand articles "
        "mention.",
    )
    counted_from: datetime | None = Field(
        default=None,
        description="When the counts begin, if later than the window's start: the provider "
        "sent only its newest articles (Finnhub's newest 500, or Alpha Vantage's latest "
        "1,000 across the market), so earlier days are not counted; null when the whole "
        "window is.",
    )


class NewsDay(BaseModel):
    """Articles published on one day of the window."""

    day: date
    articles: int = Field(ge=0)


class NewsSource(BaseModel):
    """A publisher and how many of the window's articles it wrote."""

    source: str
    articles: int = Field(ge=1)


class NewsOverview(BaseModel):
    """How much news a company drew over the window, and from whom."""

    total_articles: int = Field(ge=0)
    last_day_articles: int = Field(ge=0, description="Articles in the last 24 hours.")
    last_week_articles: int = Field(ge=0, description="Articles in the last seven days.")
    daily_average: float = Field(ge=0, description="Articles per day over the window.")
    busiest_day: NewsDay | None = Field(
        default=None, description="The day with most articles; null without any."
    )
    latest_at: datetime | None = Field(default=None, description="The newest article's time.")
    sources: list[NewsSource] = Field(description="Publishers with most articles, most first.")
    daily: list[NewsDay] = Field(description="Every day of the window, oldest first.")
    counted_from: datetime | None = Field(
        default=None,
        description="When the counts begin, if later than the window's start: the provider "
        "sent only its newest articles (Finnhub's newest 500, or Alpha Vantage's latest "
        "1,000 across the market), so earlier days are not counted; null when the whole "
        "window is.",
    )


class NewsResponse(BaseModel):
    """A company's recent news and its overview."""

    symbol: str
    start: date
    end: date
    overview: NewsOverview
    articles: list[NewsArticle] = Field(description="The newest articles, newest first.")
    fetched_at: datetime
    notice: str | None = Field(
        default=None, description="Says when the news is older than requested, if it is."
    )
    provider: NewsProvider = Field(
        default="finnhub",
        description="Where the articles came from: Finnhub, Tiingo, Financial Modeling "
        "Prep, EODHD, or Alpha Vantage.",
    )


class NewsHeadline(BaseModel):
    """An article as given to Claude: no link, a shorter summary, and for the articles that
    matter most, the article itself."""

    published_at: datetime
    source: str
    headline: str
    summary: str | None = None
    sentiment: Sentiment | None = Field(
        default=None,
        description="Whether the article reads as good (positive), bad (negative), or "
        "neither (neutral) for the company: the provider's score where sent, otherwise a "
        "reading of the headline's words, so a rough guide.",
    )
    text: str | None = Field(
        default=None,
        description="The article itself, in Markdown, cut to a length, for the articles "
        "that matter most; null when it was not read or its page could not be (a paywall, "
        "a refusal, or too little text).",
    )
    _link: str | None = PrivateAttr(default=None)
    _rank: int | None = PrivateAttr(default=None)

    def linked(self, url: str | None, rank: int | None = None) -> Self:
        """This headline, knowing its article's link and where it stands among those
        chosen (0 for the one that looks to matter most), which choose the articles to
        read. Neither is stored or given to Claude."""
        self._link = url
        self._rank = rank
        return self

    @property
    def link(self) -> str | None:
        """The article's link, if known."""
        return self._link

    @property
    def rank(self) -> int | None:
        """Where the article stands among those chosen, if known."""
        return self._rank


class NewsContext(BaseModel):
    """The news an analysis is written from."""

    start: date
    end: date
    total_articles: int = Field(ge=0, description="Articles in the window, given or not.")
    last_week_articles: int = Field(ge=0)
    counted_from: datetime | None = Field(
        default=None,
        description="When the counts begin, if later than the window's start: the provider "
        "sent only its newest articles (Finnhub's newest 500, or Alpha Vantage's latest "
        "1,000 across the market), so earlier days are not counted; null when the whole "
        "window is.",
    )
    provider: NewsProvider = Field(
        default="finnhub",
        description="Where the articles came from: Finnhub, Tiingo, Financial Modeling "
        "Prep, EODHD, or Alpha Vantage.",
    )
    articles: list[NewsHeadline] = Field(
        description="The newest articles, newest first; empty when Finnhub has none."
    )
    last_day_articles: int | None = Field(
        default=None, ge=0, description="Articles about it in the last 24 hours."
    )
    daily_average: float | None = Field(
        default=None, ge=0, description="Articles about it per day over the counted days."
    )
    busiest_day: NewsDay | None = Field(
        default=None, description="The day with the most articles about it."
    )
    daily_articles: list[int] = Field(
        default_factory=list,
        description="Articles about it on each day of the window, oldest first: a jump "
        "marks news breaking.",
    )
    top_sources: list[NewsSource] = Field(
        default_factory=list, description="The publishers that wrote most about it, most first."
    )
    good_news: int | None = Field(
        default=None,
        ge=0,
        description="Of the articles about it in the window, those that read as good news "
        "for the shares (by the provider's score where it gives one, else the headline).",
    )
    bad_news: int | None = Field(default=None, ge=0, description="Those that read as bad news.")
