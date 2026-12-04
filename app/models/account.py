"""Schemas for accounts: API keys, provider keys sent with requests, and AI request limits."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints
from pydantic.json_schema import SkipJsonSchema


class ProviderCredential(BaseModel):
    """Whether the request carried a provider's key, and its last characters to recognize
    it by. PyQxel stores no provider keys."""

    configured: bool
    hint: str | None = Field(default=None, description="Last four characters, e.g. …a1b2.")


class AiLimits(BaseModel):
    """Caps on new AI requests (stock analyses, portfolio reviews, and coding assistant
    answers), which are billed to the account's own Anthropic key.

    Reused reports do not count. ``null`` means no cap.
    """

    ai_requests_per_hour: int | None = Field(default=None, ge=0, le=10_000)
    ai_requests_per_day: int | None = Field(default=None, ge=0, le=100_000)


class AiUsage(BaseModel):
    """New AI requests made for the account recently."""

    last_hour: int = Field(ge=0)
    last_day: int = Field(ge=0)


class AdminSettingsUpdate(BaseModel):
    """Changes to the admin's settings; omitted fields are left as they are."""

    yfinance_fallback: bool | None = Field(
        default=None,
        description="No longer used: accepted from released apps and ignored.",
    )
    restricted_sources: bool | None = Field(
        default=None,
        description="Whether the whole server uses data sources whose terms do not clearly "
        "allow use in a paid product.",
    )
    own_restricted_sources: bool | None = Field(
        default=None,
        description="Whether your own requests use them while the server does not.",
    )
    style_factors: bool | None = Field(
        default=None,
        description="Whether the whole server offers the size, value, and momentum factors "
        "estimated from ETFs when Ken French's library is not used.",
    )
    article_pages: bool | None = Field(
        default=None,
        description="Whether the whole server reads publishers' news pages itself, rather "
        "than through Anthropic's web fetch tool on each user's key.",
    )


class Account(BaseModel):
    """The authenticated user's account."""

    id: UUID
    email: str
    created_at: datetime
    anthropic: ProviderCredential
    fmp: ProviderCredential
    alpha_vantage: ProviderCredential
    finnhub: ProviderCredential
    tiingo: ProviderCredential = Field(default_factory=lambda: ProviderCredential(configured=False))
    eodhd: ProviderCredential = Field(default_factory=lambda: ProviderCredential(configured=False))
    limits: AiLimits
    server_version: str | None = Field(
        default=None,
        description="The server's PyQxel version, which an installed app compares with its own.",
    )
    usage: AiUsage
    rate_limit_per_minute: int = Field(description="Requests allowed per minute, server-wide.")
    market_data_fallback: bool = Field(
        description="Whether your requests have a price source beyond the provider keys "
        "they carry; always false, kept for released apps."
    )
    sec_filings: bool = Field(
        description="Whether the server reads financial statements and filings from SEC "
        "EDGAR, which needs no account key."
    )
    style_factors: bool = Field(
        default=True,
        description="Whether the size, value, and momentum factors are offered to you; "
        "without them, factor models fit the market factor alone.",
    )
    admin: SkipJsonSchema[dict[str, bool | list[str]] | None] = Field(
        default=None, exclude_if=lambda settings: settings is None
    )
    """The admin's switches, ``own_restricted_sources`` and the server-wide
    ``restricted_sources``, ``style_factors``, and ``article_pages``; ``yfinance_fallback``
    and ``yfinance_fallback_from_server``, always false, kept for released apps; and
    ``restricted_source_uses``, what turning ``restricted_sources`` off stops. Sent to the
    admin alone, and left out of the API schema, so other accounts cannot tell there are
    admin settings. A plain dict, since FastAPI would list a model's schema even for a
    field it skips."""


class ApiKeyCreate(BaseModel):
    """A new PyQxel API key for the account."""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    code: str | None = Field(
        default=None,
        max_length=32,
        description="With two-factor sign-in on, a code from the authenticator app or a "
        "recovery code: a key for a script outlasts any sign-in, so it needs one.",
    )


class ApiKeyInfo(BaseModel):
    """A PyQxel API key, without the key itself."""

    id: UUID
    name: str
    prefix: str = Field(description="The key's first characters, to tell keys apart.")
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    expires_at: datetime | None = Field(
        default=None,
        description="When the key stops working: set for keys issued by signing in, null "
        "for keys created for scripts.",
    )
    device: str | None = Field(
        default=None,
        description="The kind of device the sign-in came from, such as 'Safari on iPhone' "
        "or 'PyQxel app on Mac', from what the browser says of itself; null when unknown.",
    )
    app_version: str | None = Field(
        default=None,
        description="The version of the PyQxel app that last used the key, such as '0.3.0'; "
        "null for the website, scripts, and apps before 0.3.0.",
    )


class NewApiKey(ApiKeyInfo):
    """A newly created API key. ``key`` is shown this once and cannot be retrieved later."""

    key: str
