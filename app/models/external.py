"""Schemas for taking a Claude request outside the app, and bringing its answer back.

An export holds the prompt to paste into Claude and the data it was built from; an
import sends that data back with the answer, so the stored report keeps the data it
was written from.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.ai.external import MAX_RESPONSE_LENGTH
from app.models.first_pass import MAX_FIRST_PASS_PARTS
from app.models.outside_articles import (
    MAX_OUTSIDE_BATCHES,
    ArticleAnswer,
    ArticleJob,
    OutsideArticles,
)
from app.models.picks import PicksContext, PicksRequest, PicksUsage
from app.models.portfolio_analysis import PortfolioAnalysisRequest, PortfolioContext
from app.models.research import AnalysisContext, AnalysisRequest


class PromptExport(BaseModel):
    """The request the app would send Claude, as one document to paste outside the app."""

    prompt: str = Field(description="Markdown to paste into one message to Claude.")
    filename: str = Field(description="A name to save the prompt under.")
    prompt_tokens: int | None = Field(
        default=None,
        description="The tokens the prompt holds, counted on the Anthropic key the request "
        "carries, else estimated; null where not measured.",
    )
    tokens_counted: bool = Field(
        default=False,
        description="Whether ``prompt_tokens`` was counted by Anthropic, not estimated.",
    )


class AnalysisPromptExport(PromptExport):
    """A stock analysis prompt and the data it holds; send ``context`` back with the answer."""

    context: AnalysisContext
    articles_to_read: int = Field(
        default=0,
        description="With ``outside_articles`` asked: how many news articles the prompt asks "
        "Claude outside the app to read itself, in the same chat, from the links it lists.",
    )


class PortfolioPromptExport(PromptExport):
    """A portfolio review prompt and the data it holds; send ``context`` back with the answer."""

    context: PortfolioContext
    outside_articles: OutsideArticles | None = Field(
        default=None,
        description="With ``outside_articles`` asked: the article prompts, one per batch, to "
        "paste into Claude outside the app, and once completed, what their answers gave. "
        "While ``pending``, ``prompt`` holds headlines and summaries alone; send the answers "
        "to ``/portfolio/analysis/articles/import`` for the prompt with the write-ups.",
    )


class PicksPromptExport(PromptExport):
    """A Claude's Picks prompt and the data it holds; send ``context`` back with the answer."""

    context: PicksContext
    usage: PicksUsage | None = Field(
        default=None,
        description="What gathering the prompt cost on the Anthropic key: the news articles "
        "read and written up by ``ARTICLE_MODEL``; null when nothing was asked of Claude. "
        "Send it back with the answer, so the saved list keeps it.",
    )
    outside_articles: OutsideArticles | None = Field(
        default=None,
        description="With ``outside_articles`` asked: the article prompts, one per batch, to "
        "paste into Claude outside the app, and once completed, what their answers gave. "
        "While ``pending``, ``prompt`` holds headlines and summaries alone; send the answers "
        "to ``/picks/articles/import`` for the prompt with the write-ups.",
    )


class OutsideSettings(BaseModel):
    """The effort a pasted analysis was written at, as the person noted it, so a saved
    report, and its performance, say exactly what wrote it: Claude cannot tell its own
    effort, which is a setting of the request, not part of what it reads, while it names
    its model in the answer (``written_by``)."""

    effort_used: Literal["low", "medium", "high", "xhigh", "max"] | None = Field(
        default=None,
        description="The effort used outside the app; null to take an ``Effort: high`` line "
        "at the end of the pasted answer, or to record none.",
    )


class AnalysisImport(OutsideSettings):
    """An answer Claude wrote outside the app to an exported stock analysis prompt."""

    request: AnalysisRequest = Field(description="The options the prompt was exported with.")
    context: AnalysisContext = Field(description="The context the export returned.")
    response: str = Field(min_length=1, max_length=MAX_RESPONSE_LENGTH)


class PortfolioReviewImport(OutsideSettings):
    """An answer Claude wrote outside the app to an exported portfolio review prompt."""

    request: PortfolioAnalysisRequest = Field(
        default_factory=PortfolioAnalysisRequest,
        description="The options the prompt was exported with.",
    )
    context: PortfolioContext = Field(description="The context the export returned.")
    response: str = Field(min_length=1, max_length=MAX_RESPONSE_LENGTH)


class PicksImport(OutsideSettings):
    """An answer Claude wrote outside the app to an exported Claude's Picks prompt."""

    request: PicksRequest = Field(
        default_factory=PicksRequest, description="The options the prompt was exported with."
    )
    context: PicksContext = Field(description="The context the export returned.")
    response: str = Field(min_length=1, max_length=MAX_RESPONSE_LENGTH)
    usage: PicksUsage | None = Field(
        default=None,
        description="The ``usage`` the export returned: what gathering the prompt cost on "
        "the Anthropic key, kept as the list's usage.",
    )


class PicksArticlesImport(OutsideSettings):
    """Claude's answers to a picks prompt's article batches, written outside the app, to
    complete the prompt with; ``effort_used`` is the effort the article chats were written
    at. Send the export's ``context`` and ``outside_articles.jobs`` (the batches are made
    again from them, so their prompts need not be sent back), or ``background`` for the
    prompt your background run made."""

    request: PicksRequest = Field(
        default_factory=PicksRequest, description="The options the prompt was exported with."
    )
    background: bool = Field(
        default=False,
        description="Complete the prompt your latest background run made, stored on the "
        "server, in place of ``context`` and ``jobs``.",
    )
    context: PicksContext | None = Field(
        default=None, description="The context the export returned."
    )
    jobs: list[ArticleJob] = Field(
        default_factory=list, max_length=10, description="The export's ``outside_articles.jobs``."
    )
    answers: list[ArticleAnswer] = Field(
        default_factory=list,
        max_length=MAX_OUTSIDE_BATCHES,
        description="One answer per batch pasted, in any order; a batch left out keeps its "
        "stocks' headlines only.",
    )


class ReviewArticlesImport(OutsideSettings):
    """Claude's answers to a review prompt's article batches, written outside the app, to
    complete the prompt with; ``effort_used`` is the effort the article chats were written
    at. Send the export's ``context`` and ``outside_articles.jobs``: the batches are made
    again from them, so their prompts need not be sent back."""

    request: PortfolioAnalysisRequest = Field(
        default_factory=PortfolioAnalysisRequest,
        description="The options the prompt was exported with.",
    )
    context: PortfolioContext = Field(description="The context the export returned.")
    jobs: list[ArticleJob] = Field(
        min_length=1, max_length=10, description="The export's ``outside_articles.jobs``."
    )
    answers: list[ArticleAnswer] = Field(
        default_factory=list,
        max_length=MAX_OUTSIDE_BATCHES,
        description="One answer per batch pasted, in any order; a batch left out keeps its "
        "stocks' headlines only.",
    )


class AssistantImport(BaseModel):
    """An answer Claude wrote outside the app to an exported coding assistant prompt."""

    response: str = Field(min_length=1, max_length=MAX_RESPONSE_LENGTH)


class FirstPassImport(OutsideSettings):
    """The answers Claude wrote outside the app to the whole screener's first-pass
    prompts, one per part, in order; ``effort_used`` is the effort they were written at."""

    request: PicksRequest = Field(
        default_factory=PicksRequest, description="The options the prompts were made with."
    )
    responses: list[
        Annotated[str, StringConstraints(min_length=1, max_length=MAX_RESPONSE_LENGTH)]
    ] = Field(min_length=1, max_length=MAX_FIRST_PASS_PARTS)


class ReviewFirstPassImport(OutsideSettings):
    """The answers Claude wrote outside the app to the first-pass prompts of a review that
    weighs the whole screener, one per part, in order."""

    request: PortfolioAnalysisRequest = Field(
        default_factory=PortfolioAnalysisRequest,
        description="The review's options the prompts were made with.",
    )
    responses: list[
        Annotated[str, StringConstraints(min_length=1, max_length=MAX_RESPONSE_LENGTH)]
    ] = Field(min_length=1, max_length=MAX_FIRST_PASS_PARTS)
