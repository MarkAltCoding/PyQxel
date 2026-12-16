"""Portfolios that keep in step with a list of Claude's Picks that rebuilt them."""

from datetime import date
from uuid import UUID

from pydantic import BaseModel, Field

FOLLOW_NOTICE: str = (
    "A saved portfolio holds shares, not cash, so money a sale frees, or an order that has "
    "not filled leaves, is not written; a money-market fund it held is kept, cut only as "
    "far as the cash the plan says is left."
)
"""What a followed portfolio cannot show, said wherever it is shown."""


class FollowedPortfolio(BaseModel):
    """One saved portfolio whose holdings follow a list of Claude's Picks."""

    portfolio: int = Field(description="The portfolio's number.")
    name: str = Field(description="The portfolio's name.")
    picks_id: UUID = Field(description="The list it follows.")
    made_at: date | None = Field(
        default=None, description="The day the list was made, New York time."
    )
    followed_on: date | None = Field(
        default=None,
        description="The last trading day whose closing prices its holdings were set from; "
        "null until the list's first session has traded.",
    )
    final: bool = Field(
        default=False,
        description="Whether the list's period is over and its holdings are final: what "
        "the plan sold at the end has left, and what it keeps past the end stays.",
    )


class FollowStatus(BaseModel):
    """Every portfolio that follows a list of picks, and those just brought up to date."""

    portfolios: list[FollowedPortfolio] = Field(default_factory=list)
    updated: list[int] = Field(
        default_factory=list, description="The portfolios whose holdings this call rewrote."
    )
    notice: str = Field(default=FOLLOW_NOTICE, description="What a followed portfolio omits.")


class FollowRequest(BaseModel):
    """Start or stop keeping a list's portfolios in step with it."""

    on: bool = Field(
        description="True to keep the portfolios the list rebuilt in step with it; false to "
        "stop, leaving their holdings as they are now."
    )
