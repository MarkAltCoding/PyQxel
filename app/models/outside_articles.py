"""Schemas for writing up a Claude's Picks prompt's news articles in Claude outside the app.

In the app, the articles behind the news that matters most are read and written up on the
person's Anthropic key (:mod:`app.ai.articles`). With ``outside_articles``, the prompt is
gathered the same way, the same articles chosen, but none is read: the export carries the
article prompts instead, one per batch, each pasted into its own chat on claude.ai, whose
web fetch tool reads the pages. The answers are pasted back and the main prompt is
completed with their write-ups (``POST /picks/articles/import``). A link with no write-up
keeps its headline and summary, as a page the app could not read does.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.models.news import Sentiment

ArticleKind = Literal["company", "market", "deals"]
"""Whose news a group of articles is: one company's, the market's, or the deals'."""

OutsideEffort = Literal["low", "medium", "high", "xhigh", "max"]

UnreadableReason = Literal[
    "rate_limited", "blocked", "paywall", "not_found", "not_reached", "other"
]
"""Why Claude outside the app could not read a link, as its answer gives it: its fetch tool
refused for too many requests; the site refused it or its robots rules barred it; a
paywall or sign-in; an error page, a missing page, or no article; never fetched, as when
the list was left unfinished; or anything else, an answer that gives no reason included."""

SITE_REASONS: frozenset[UnreadableReason] = frozenset({"blocked", "paywall", "not_found"})
"""The reasons a link was not read that are its site's doing, which count against the site
(:mod:`app.db.publisher_outcomes`); a refusal for too many requests never does."""
"""An effort a chat outside the app was written at, as the person notes it."""

MAX_OUTSIDE_BATCHES: int = 20
"""Most article batches one prompt is split into: an "All data" list takes 9 or 10."""

MAX_GROUPS: int = 3_000
"""Most groups (stocks, the market, the deals) one plan or one batch may list. A list that
weighs the whole screener with all its data gathers news for the leaders (up to 720), the
first pass's shortlist, the holdings, and the tickers added, so it can name well over 600
stocks (650 on December 21, 2026); this is only a bound against a runaway request."""

MAX_GROUP_LINKS: int = 200
"""Most links one group may list, first choices and backups together."""

MAX_LINK_CHARS: int = 2_000
"""Longest link accepted."""

MAX_ARTICLE_ANSWER_CHARS: int = 600_000
"""Longest pasted answer to one batch: a hundred write-ups of about 1,300 characters, the
market's and the deals' longer ones, and the lines for pages that could not be read fit
in well under half of it."""

Link = Annotated[str, StringConstraints(min_length=1, max_length=MAX_LINK_CHARS)]


class OutsideLink(BaseModel):
    """One article Claude may read outside the app for a group."""

    link: Link = Field(
        description="The article's address as the batch lists it: the publisher's page, a "
        "provider's redirecting link already followed to where it leads."
    )
    publisher: str = Field(max_length=200, description="Who published it, as the feed names it.")
    sentiment: Sentiment | None = Field(
        default=None, description="Whether it reads as good, bad, or neutral news; null if unknown."
    )
    headline: str = Field(max_length=2_000, description="Its headline, to find it in the context.")
    published_at: datetime = Field(description="When it was published, to find it in the context.")
    rank: int = Field(ge=0, description="Where it stands among the group's articles, 0 first.")
    first: bool = Field(
        description="One of the articles the app would read first; else a backup, read only in "
        "place of one that cannot be."
    )


class ArticleGroup(BaseModel):
    """One stock's articles (or the market's, or the deals'), most important first."""

    name: str = Field(max_length=40, description="The ticker, or the market's or deals' name.")
    count: int = Field(ge=0, le=MAX_GROUP_LINKS, description="Write-ups the group gets.")
    links: list[OutsideLink] = Field(
        default_factory=list,
        max_length=MAX_GROUP_LINKS,
        description="Its first choices and backups, the most important first; empty for a "
        "group none of whose articles would be read.",
    )


class ArticleJob(BaseModel):
    """One choice of articles the gathering made, as the app would have read them: the
    same groups and shares, so the write-ups pasted back are chosen among as the app
    chooses among the pages it could read."""

    kind: ArticleKind
    each: int = Field(ge=0, description="Articles for each group after the first ones.")
    total: int | None = Field(default=None, ge=0, description="Articles in all; null for no cap.")
    first_groups: int = Field(default=0, ge=0, description="Groups that matter most, first.")
    first_each: int = Field(default=0, ge=0, description="Articles for each of those.")
    max_chars: int = Field(gt=0, description="Characters each write-up is kept to.")
    groups: list[ArticleGroup] = Field(max_length=MAX_GROUPS)


class BatchGroup(BaseModel):
    """A group as one batch lists it: what its answer is checked against."""

    name: str = Field(max_length=40)
    count: int = Field(ge=0, le=MAX_GROUP_LINKS, description="Write-ups the group gets.")
    links: list[Link] = Field(max_length=MAX_GROUP_LINKS, description="Every link it lists.")


class ArticleBatch(BaseModel):
    """One prompt of article links, to paste into its own chat on claude.ai."""

    number: int = Field(ge=1, le=MAX_OUTSIDE_BATCHES)
    of: int = Field(ge=1, le=MAX_OUTSIDE_BATCHES)
    asked: int = Field(ge=0, description="Write-ups it asks for, its groups' counts added up.")
    groups: list[BatchGroup] = Field(max_length=MAX_GROUPS)
    prompt: str = Field(description="The whole message to paste: the rules and the links.")
    filename: str = Field(description="A name to save the prompt under.")
    found: int | None = Field(
        default=None, description="Write-ups its answer gave, once pasted; null before."
    )


class OutsideArticles(BaseModel):
    """The article step of a prompt whose articles are written up in Claude outside the
    app: the batches to paste, and once their answers are back, what they gave."""

    jobs: list[ArticleJob] = Field(max_length=10)
    batches: list[ArticleBatch] = Field(max_length=MAX_OUTSIDE_BATCHES)
    asked: int = Field(ge=0, description="Write-ups asked for in all.")
    pending: bool = Field(
        default=True,
        description="Whether the answers are still to be pasted: until they are, the prompt "
        "holds headlines and summaries alone.",
    )
    found: int | None = Field(
        default=None, description="Write-ups the main prompt holds, once completed."
    )
    skipped: list[int] = Field(
        default_factory=list,
        description="Batches with no answer when the prompt was completed: their stocks keep "
        "their headlines only.",
    )
    effort: OutsideEffort | None = Field(
        default=None, description="The effort the article chats were written at, as noted."
    )


class ArticleAnswer(BaseModel):
    """Claude's answer to one batch, pasted back."""

    number: int = Field(ge=1, le=MAX_OUTSIDE_BATCHES, description="The batch it answers.")
    response: str = Field(min_length=1, max_length=MAX_ARTICLE_ANSWER_CHARS)
    groups: list[BatchGroup] | None = Field(
        default=None,
        max_length=MAX_GROUPS,
        description="The batch's ``groups``, as the export gave them: the answer is read "
        "against these, links the plan's jobs hold alone, rather than the batch made again "
        "from the jobs, so an answer to a batch made at an earlier batch size keeps its "
        "write-ups. Left out, the batch numbered ``number`` is made again.",
    )


class ArticleBatchCheck(BaseModel):
    """An answer to one batch, to count before the main prompt is built."""

    groups: list[BatchGroup] = Field(
        max_length=MAX_GROUPS, description="The batch's ``groups``, as the export gave them."
    )
    response: str = Field(min_length=1, max_length=MAX_ARTICLE_ANSWER_CHARS)


class UnreadableCounts(BaseModel):
    """Links an answer could not read, by why."""

    rate_limited: int = Field(
        default=0,
        ge=0,
        description="Refused for too many requests: running fewer chats at "
        "once, or pasting the batch again later, can recover them.",
    )
    blocked: int = Field(
        default=0, ge=0, description="Refused by the site, or barred by its robots rules."
    )
    paywall: int = Field(default=0, ge=0, description="Behind a paywall or a sign-in.")
    not_found: int = Field(
        default=0, ge=0, description="An error page, a missing page, or a page with no article."
    )
    not_reached: int = Field(
        default=0, ge=0, description="Never fetched, as when the list was left unfinished."
    )
    other: int = Field(default=0, ge=0, description="Any other reason, or none given.")


class ArticleBatchCount(BaseModel):
    """What one pasted answer gave."""

    asked: int = Field(ge=0, description="Write-ups the batch asks for.")
    found: int = Field(
        ge=0, description="Write-ups it gave, up to each group's count, for links it listed."
    )
    short: list[str] = Field(
        default_factory=list, description="Groups that got fewer write-ups than they asked."
    )
    ignored: int = Field(
        default=0, ge=0, description="Sections for links the batch did not list, left out."
    )
    unreadable: UnreadableCounts = Field(
        default_factory=UnreadableCounts,
        description="The links the answer marked as not read, counted by the reason it gave; "
        "an answer that gives none counts as ``other``.",
    )
    unfinished: bool = Field(
        default=False,
        description="Whether the answer looks cut off: it lacks the line every answer ends "
        "with, so some of it may not have been pasted, or Claude stopped partway.",
    )
