"""ORM table definitions for the results database."""

from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    LargeBinary,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def as_utc(moment: datetime) -> datetime:
    """Return a stored ``moment`` as aware UTC; SQLite hands back naive datetimes."""
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
"""The effort settings a report can be asked for with."""


def stated_effort(effort: str) -> str | None:
    """The effort a stored report was written at, or ``None`` for one pasted from outside
    the app, which is stored with a marker in place of an effort."""
    return effort if effort in EFFORTS else None


class Base(DeclarativeBase):
    """Declarative base shared by every table."""


class UserRecord(Base):
    """A PyQxel account and the AI limits its owner set.

    Provider keys are not stored: browsers keep them and send them with each request.
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ai_requests_per_hour: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ai_requests_per_day: Mapped[int | None] = mapped_column(Integer, nullable=True)
    yfinance_fallback: Mapped[bool] = mapped_column(Boolean, server_default=false())
    own_restricted_sources: Mapped[bool] = mapped_column(Boolean, server_default=false())
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """The Argon2id hash of the password the account signs in with, set only through a
    link emailed to its address; null when it signs in only with GitHub, Google, Apple,
    or an API key."""
    totp_secret: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """The authenticator app's shared secret, Fernet-encrypted under
    ``CREDENTIALS_ENCRYPTION_KEY``, while two-factor sign-in is on; null when it is off."""
    totp_pending_secret: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """A secret being set up, encrypted the same way, until a code from it confirms that
    the authenticator app has it and two-factor sign-in is turned on."""
    two_factor_enabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    """When two-factor sign-in was turned on; null while it is off."""
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """The 30-second step of the last authenticator code accepted, so no code works
    twice: only a later step's code is accepted after it."""
    """Whether the admin's own requests use data sources not cleared for a paid product
    while the server does not; it applies only to the admin."""
    """Whether the admin had turned on the yfinance fallback for their own requests; no
    longer read, since yfinance was removed, and kept so the column stays readable."""


class ApiKeyRecord(Base):
    """A PyQxel API key, stored as the SHA-256 hash of the key."""

    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    signed_in_with: Mapped[str | None] = mapped_column(String(16), nullable=True)
    """The provider a sign-in issued the key through, such as ``github``; null for keys
    created for scripts, which signing out leaves alone."""
    signed_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When the person last signed in on this device with their first step (a password,
    GitHub, or Google): set by a sign-in, kept by a renewal, so turning two-factor on can
    ask for a recent sign-in that a stolen, renewed key cannot fake."""
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When a key issued by signing in stops working; null for keys created for scripts."""
    device: Mapped[str | None] = mapped_column(String(80), nullable=True)
    """The kind of device the sign-in came from, such as ``Safari on iPhone``, so the
    account's owner can tell sign-ins apart; null when unknown, and for keys made before
    it was recorded."""
    app_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    """The version of the native app that last used the key, from ``X-PyQxel-Version``;
    null for the website, scripts, and apps before v0.3.0."""


class IdentityRecord(Base):
    """A GitHub or Google account that signs in to a PyQxel account.

    ``subject`` is the provider's own, permanent ID for the person; ``email`` is the
    verified address they had when they last signed in. One PyQxel account may have an
    identity at each provider.
    """

    __tablename__ = "identities"
    __table_args__ = (UniqueConstraint("provider", "subject", name="uq_identities_provider"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(16))
    subject: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When the account's owner removed it in Settings: it cannot sign in until they allow
    it again. The row is kept, since without it, signing in would link it once more by its
    email."""


class AppSignInRecord(Base):
    """A sign-in finished in the system browser for the native app, waiting to be
    collected by it.

    The browser hands the app a one-time code through a ``pyqxel://`` link, which another
    app could also claim, so the code alone is not enough: the app must also present the
    verifier whose SHA-256 ``challenge`` it sent when the sign-in started. Only the code's
    hash is stored, and a row is deleted when it is collected or soon after it expires.
    """

    __tablename__ = "app_sign_ins"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(16))
    challenge: Mapped[str] = mapped_column(String(64))
    destination: Mapped[str] = mapped_column(Text)
    """The page of the app to open once signed in."""
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TwoFactorRecoveryCodeRecord(Base):
    """One unused recovery code of an account with two-factor sign-in, which signs in in
    place of an authenticator code once. Only its SHA-256 hash is stored; a used code's
    row is deleted, and making new codes deletes the old ones."""

    __tablename__ = "two_factor_recovery_codes"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TwoFactorChallengeRecord(Base):
    """A sign-in that passed its first step (a password, or GitHub, Google, or Apple) and
    waits for a two-factor code before a key is issued.

    Only the token's hash is stored. A row is deleted when its code is accepted, after
    ``attempts`` reaches its limit, or soon after it expires. For a sign-in the native app
    started in the system browser, ``app_challenge`` keeps the app's PKCE challenge, so the
    code accepted in the browser hands the app a one-time code rather than a key.
    """

    __tablename__ = "two_factor_challenges"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    signed_in_with: Mapped[str] = mapped_column(String(16))
    """How the first step signed in: ``email`` for a password, else the provider."""
    key_name: Mapped[str] = mapped_column(String(100))
    """The name the issued key gets, such as ``GitHub sign-in``."""
    app_challenge: Mapped[str | None] = mapped_column(String(64), nullable=True)
    destination: Mapped[str] = mapped_column(Text)
    """The page to open once signed in."""
    from_email_link: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    """Whether the first step was an emailed link, which proves only the mailbox: such a
    sign-in cannot ask for recovery by email, which would be the same proof again."""
    pending_password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    """A password chosen from an emailed link, hashed, applied only once the code is
    accepted, so the mailbox alone can neither change it nor sign devices out."""
    pending_sign_out: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    """Whether that password comes with signing out everywhere, scripts' keys included."""
    pending_identity_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """The provider's ID of a GitHub or Google identity new to this account, linked only
    once the code is accepted. Until then it proves only the mailbox the provider
    verified, so, like an emailed link, it cannot ask for recovery by email."""
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TwoFactorRecoveryRecord(Base):
    """A request to turn two-factor sign-in off by email, for someone who lost both their
    phone and their recovery codes.

    It is started only after the first step of signing in (a password, or GitHub, Google,
    or Apple), and its emailed link works only from ``ready_at``, a day later, so someone
    who has the password and the mailbox cannot turn two-factor sign-in off at once. The
    same email carries a link that cancels it, as does any accepted two-factor code. Only
    the two links' hashes are stored; one request at a time per account.
    """

    __tablename__ = "two_factor_recoveries"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    cancel_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TwoFactorRecoveryCancelRecord(Base):
    """A cancel link emailed for an account's recovery by email. Every one sent while a
    recovery is pending cancels it, so asking again cannot quietly disable the link in an
    earlier email. Only the hash is stored."""

    __tablename__ = "two_factor_recovery_cancels"

    cancel_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TwoFactorFailureRecord(Base):
    """A wrong two-factor code tried on an account, kept a day, so codes are limited per
    account across every server instance and however many client addresses send them."""

    __tablename__ = "two_factor_failures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    failed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SentEmailRecord(Base):
    """One email PyQxel sent, or tried to: when, and what kind, never to whom. Kept two
    days, so the emails of the last 24 hours, from every server instance, are counted
    against the mail provider's daily limit."""

    __tablename__ = "sent_emails"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    """What it was, such as ``password_link`` or ``two_factor_notice``."""


class EmailLinkRecord(Base):
    """A link emailed to an address to choose a password, waiting to be used.

    It is how an address is proven to belong to whoever signs in with it: an account is
    made, or a password added to the account already using the address, only when the
    link is used. Only the token's hash is stored. It is kept by address rather than by
    account, since a new address has no account yet; asking again replaces it, and using
    it deletes every link to that address.
    """

    __tablename__ = "email_links"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BacktestRecord(Base):
    """One stored backtest.

    The full response is kept as JSON in ``result``; the columns beside it copy the
    fields used to filter and list results, so listing does not parse every curve. A
    custom strategy's source and language are kept in ``code`` and ``language`` instead
    of ``result``.
    """

    __tablename__ = "backtests"
    __table_args__ = (Index("ix_backtests_symbol_created_at", "symbol", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    symbol: Mapped[str] = mapped_column(String(16))
    strategy: Mapped[str] = mapped_column(String(32))
    period: Mapped[str] = mapped_column(String(8))
    interval: Mapped[str] = mapped_column(String(8))
    total_return: Mapped[float] = mapped_column(Float)
    sharpe_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_drawdown: Mapped[float] = mapped_column(Float)
    benchmark_total_return: Mapped[float] = mapped_column(Float)
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    code: Mapped[str | None] = mapped_column(Text, nullable=True)
    """A custom strategy's source; null for built-in strategies."""
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    """The language of ``code``; null for built-in strategies."""
    symbols: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    """Every symbol a strategy run on several allocated between; null for one symbol,
    which ``symbol`` holds alone."""
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """The PyQxel version that made it (``app.version``); null for one made before versions
    were recorded, or ``pre-release`` for the owner's from before v0.1.0."""


class AnalysisRecord(Base):
    """One AI-written analysis, kept so the same request can reuse it instead of paying again.

    ``requested_model`` and ``effort`` are the settings the report was asked for with;
    ``model`` is the one that wrote it, which differs after a fallback.
    ``context_version`` is the version of the data it was written from, so reports
    written from older, thinner contexts are not reused. The full response is kept as
    JSON in ``result``.
    """

    __tablename__ = "analyses"
    __table_args__ = (
        Index(
            "ix_analyses_reuse",
            "symbol",
            "kind",
            "period",
            "include_filings",
            "requested_model",
            "effort",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    symbol: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(16))
    period: Mapped[str] = mapped_column(String(8))
    include_filings: Mapped[bool] = mapped_column(Boolean)
    requested_model: Mapped[str] = mapped_column(String(64))
    effort: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(64))
    context_version: Mapped[int] = mapped_column(Integer, server_default="1")
    headline: Mapped[str] = mapped_column(Text)
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """The PyQxel version that made it (``app.version``); null for one made before versions
    were recorded, or ``pre-release`` for the owner's from before v0.1.0."""


class SimulationRecord(Base):
    """One stored Monte Carlo simulation.

    ``symbols`` holds the portfolio's symbols as ``,A,B,`` so one can be matched with a
    portable ``LIKE``. The full response is kept as JSON in ``result``.
    """

    __tablename__ = "simulations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    symbols: Mapped[str] = mapped_column(Text)
    horizon: Mapped[int] = mapped_column(Integer)
    paths: Mapped[int] = mapped_column(Integer)
    dependence: Mapped[str] = mapped_column(String(16))
    marginals: Mapped[str] = mapped_column(String(16))
    rebalancing: Mapped[str] = mapped_column(String(16), server_default="daily")
    expected_return: Mapped[float] = mapped_column(Float)
    probability_of_loss: Mapped[float] = mapped_column(Float)
    value_at_risk_95: Mapped[float] = mapped_column(Float)
    conditional_value_at_risk_95: Mapped[float] = mapped_column(Float)
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """The PyQxel version that made it (``app.version``); null for one made before versions
    were recorded, or ``pre-release`` for the owner's from before v0.1.0."""


class PortfolioRecord(Base):
    """The name an account gave one of its saved portfolios, and what kind of account it
    is; portfolios with neither have no row."""

    __tablename__ = "portfolios"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    portfolio: Mapped[int] = mapped_column(Integer, primary_key=True)
    """Which of the account's portfolios, from 1."""
    name: Mapped[str] = mapped_column(String(40))
    account_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    """What kind of account it is, such as ``roth_ira``; null when not said."""
    contribution_room: Mapped[float | None] = mapped_column(Float, nullable=True)
    """How much more may be put into it this tax year, in dollars; null when not said."""
    follows_picks_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    """The list of Claude's Picks whose rebuild its holdings keep in step with; null when
    none (no foreign key: deleting the list clears it, :func:`app.db.picks.delete_picks`)."""
    followed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    """The last trading day whose closing prices its holdings were set from."""
    follow_final_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    """The session the list's end-of-period sales happen at; once its holdings are set on
    or after it, they are final and kept as they are."""


class HoldingRecord(Base):
    """One position in one of an account's saved portfolios."""

    __tablename__ = "portfolio_holdings"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    portfolio: Mapped[int] = mapped_column(Integer, primary_key=True)
    """Which of the account's portfolios, from 1."""
    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    shares: Mapped[float] = mapped_column(Float)
    position: Mapped[int] = mapped_column(Integer)
    """Order in which the account listed its holdings."""


class PortfolioAnalysisRecord(Base):
    """One AI-written review of an account's saved portfolio.

    ``holdings_key`` fingerprints the holdings it was written for, so a review is reused
    only while the portfolio is unchanged. The full response is kept as JSON in
    ``result``.
    """

    __tablename__ = "portfolio_analyses"
    __table_args__ = (Index("ix_portfolio_analyses_user_created_at", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    portfolio: Mapped[int] = mapped_column(Integer, server_default="1")
    """Which of the account's portfolios it reviews; 0 for a review of several."""
    group_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    """For a review of several portfolios, ``combined`` (as one) or ``separate`` (each with
    its own plan); null for one portfolio's, and for a review of all stored before groups."""
    group_members: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """The portfolios a review of several covers, as ``,1,3,``."""
    period: Mapped[str] = mapped_column(String(8))
    holdings_key: Mapped[str] = mapped_column(String(64))
    requested_model: Mapped[str] = mapped_column(String(64))
    effort: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(64))
    headline: Mapped[str] = mapped_column(Text)
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """The PyQxel version that made it (``app.version``); null for one made before versions
    were recorded, or ``pre-release`` for the owner's from before v0.1.0."""


class PicksRecord(Base):
    """One list of Claude's Picks made for an account.

    ``request_key`` fingerprints the profile and the screener data they were made from, so
    picks are reused only while both are unchanged. The full response is kept as JSON in
    ``result``, and the picks' tickers in ``symbols``, best first, for lists.
    """

    __tablename__ = "claude_picks"
    __table_args__ = (Index("ix_claude_picks_user_created_at", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    request_key: Mapped[str] = mapped_column(String(64))
    requested_model: Mapped[str] = mapped_column(String(64))
    effort: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(64))
    horizon: Mapped[str] = mapped_column(String(80))
    """The holding period in words."""
    risk_tolerance: Mapped[str | None] = mapped_column(String(16), nullable=True)
    headline: Mapped[str] = mapped_column(Text)
    symbols: Mapped[list[str]] = mapped_column(JSON)
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """The PyQxel version that made it (``app.version``); null for one made before versions
    were recorded, or ``pre-release`` for the owner's from before v0.1.0."""
    outcome: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    """How the list did once its holding period was over, which no longer changes: each way
    of measuring it (``stats/picks_outcome.py: variant_key``) mapped to that measurement,
    small enough to read without ``result``. Null until it is first measured after its
    end (``stats/picks_outcome.py``)."""


class SavedStateRecord(Base):
    """One thing an account entered or chose in the app that is not a secret, kept so it
    follows the account to every browser and device and through every update: a strategy
    draft, a screen's filters, the answers given for a review, a display choice.

    The app names each by ``key`` and stores its value as text. The server reads only the
    plan each market data key is on, to order the keys background work runs on. Provider
    keys and sign-in keys are never stored here.
    """

    __tablename__ = "saved_state"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """The PyQxel version that made it (``app.version``); null for one made before versions
    were recorded, or ``pre-release`` for the owner's from before v0.1.0."""


class AssistantRequestRecord(Base):
    """One answer the strategy coding assistant wrote, kept only to count against the
    account's AI limits; the conversation itself is never stored."""

    __tablename__ = "assistant_requests"
    __table_args__ = (Index("ix_assistant_requests_user_created_at", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    model: Mapped[str] = mapped_column(String(64))


class ScreenedStockColumns:
    """The columns of a stock in a screened universe and its precomputed metrics, shared by
    the universe every account may see and each user's own.

    Metric columns are named as :data:`~app.models.screener.ScreenField` names them.
    """

    name: Mapped[str] = mapped_column(Text)
    exchange: Mapped[str] = mapped_column(String(16))
    asset_type: Mapped[str] = mapped_column(String(8), server_default="stock")
    """``stock`` or ``etf``; an ETF has no company figures, CIK, market cap, or rank."""
    sector: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    industry: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cik: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    market_cap_source: Mapped[str] = mapped_column(String(16))
    market_cap_rank: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    fundamentals_period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    price: Mapped[float] = mapped_column(Float)
    market_cap: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_dollar_volume: Mapped[float] = mapped_column(Float)
    pe_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_to_sales: Mapped[float | None] = mapped_column(Float, nullable=True)
    ev_to_ebitda: Mapped[float | None] = mapped_column(Float, nullable=True)
    fcf_yield: Mapped[float | None] = mapped_column(Float, nullable=True)
    gross_margin: Mapped[float | None] = mapped_column(Float, nullable=True)
    operating_margin: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_margin: Mapped[float | None] = mapped_column(Float, nullable=True)
    return_on_equity: Mapped[float | None] = mapped_column(Float, nullable=True)
    revenue_growth: Mapped[float | None] = mapped_column(Float, nullable=True)
    earnings_growth: Mapped[float | None] = mapped_column(Float, nullable=True)
    eps_5y_avg: Mapped[float | None] = mapped_column(Float, nullable=True)
    pe_5y_avg: Mapped[float | None] = mapped_column(Float, nullable=True)
    earnings_variability: Mapped[float | None] = mapped_column(Float, nullable=True)
    roic: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_debt_to_ebitda: Mapped[float | None] = mapped_column(Float, nullable=True)
    piotroski_f_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    forward_pe: Mapped[float | None] = mapped_column(Float, nullable=True)
    forward_eps: Mapped[float | None] = mapped_column(Float, nullable=True)
    forward_eps_change_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
    forward_eps_change_3m: Mapped[float | None] = mapped_column(Float, nullable=True)
    return_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
    return_3m: Mapped[float | None] = mapped_column(Float, nullable=True)
    return_6m: Mapped[float | None] = mapped_column(Float, nullable=True)
    momentum_12_1: Mapped[float | None] = mapped_column(Float, nullable=True)
    volatility: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_drawdown: Mapped[float | None] = mapped_column(Float, nullable=True)
    return_1w: Mapped[float | None] = mapped_column(Float, nullable=True)
    high_52w_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_daily_return_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
    beta_market: Mapped[float | None] = mapped_column(Float, nullable=True)
    beta_size: Mapped[float | None] = mapped_column(Float, nullable=True)
    beta_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    beta_momentum: Mapped[float | None] = mapped_column(Float, nullable=True)
    factor_r_squared: Mapped[float | None] = mapped_column(Float, nullable=True)


class ScreenerStockRecord(ScreenedStockColumns, Base):
    """One stock in the shared screened universe and its precomputed metrics.

    The table holds one snapshot: each refresh replaces every row.
    """

    __tablename__ = "screener_stocks"

    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)


class UserScreenerStockRecord(ScreenedStockColumns, Base):
    """One stock in a user's own screened universe, built by their nightly refresh from
    their own keys and shown only to them.

    Each of the user's refreshes replaces all of their rows.
    """

    __tablename__ = "user_screener_stocks"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)


class ScreenerListingRecord(Base):
    """A common stock listed on a US exchange, from the SEC's ticker list.

    The shared first stage of the screener refresh stores them, public data every user's
    nightly refresh starts from. Each refresh replaces every row.
    """

    __tablename__ = "screener_listings"

    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    cik: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(Text)
    exchange: Mapped[str] = mapped_column(String(16))
    shares_outstanding: Mapped[float | None] = mapped_column(Float, nullable=True)
    """Shares outstanding from the company's SEC filings, kept only for a company with a
    single listed share class, whose market cap is then price times shares."""


class ScreenerIndexMemberRecord(Base):
    """A company in the S&P 500 or the Nasdaq-100, from the SEC filing of a fund that
    tracks the index (:mod:`app.data.index_members`): public data, stored by the shared
    first stage of the screener refresh so a screen needs no live SEC request. Each
    refresh that reads an index's filing replaces that index's rows."""

    __tablename__ = "screener_index_members"

    index_name: Mapped[str] = mapped_column(String(16), primary_key=True)
    """``sp500`` or ``nasdaq100``."""
    cik: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    classes: Mapped[int] = mapped_column(Integer)
    """How many classes of the company's shares the fund holds (two of Alphabet's)."""
    as_of: Mapped[date] = mapped_column(Date)
    """The date of the fund's holdings the row was read from."""


class ScreenerCompanyRecord(Base):
    """A listed company's Standard Industrial Classification (SIC) code and its title, from
    its EDGAR submissions: public data, shared by every user's own screener, where the code
    gives the sector and its title the industry. Read again every 90 days."""

    __tablename__ = "screener_companies"

    cik: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    sic: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sic_description: Mapped[str | None] = mapped_column(String(160), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ScreenerFundamentalsRecord(Base):
    """A company's normalized financials, refreshed weekly for the screened universe.

    ``financials`` holds a :class:`~app.models.fundamentals.Financials` as JSON.
    """

    __tablename__ = "screener_fundamentals"

    cik: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    latest_period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    financials: Mapped[dict[str, Any]] = mapped_column(JSON)


class ScreenerRunRecord(Base):
    """One refresh of the screened universe, kept so its status and failures can be read."""

    __tablename__ = "screener_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    stocks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prices_as_of: Mapped[date | None] = mapped_column(Date, nullable=True)
    fundamentals_refreshed: Mapped[bool] = mapped_column(Boolean, server_default=false())
    factor_data_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    licensed: Mapped[bool] = mapped_column(Boolean, server_default=false())
    """Whether the refresh used licensed market data alone. Refreshes before December 2026
    could use yfinance and Nasdaq's feed; a universe built that way is never shown."""


class NightlyRefreshRecord(Base):
    """A user's opt-in to the nightly refresh of their own screener.

    The refresh runs while no browser is open, so it needs the user's keys: ``credentials``
    holds them as JSON encrypted with :func:`app.core.security.encrypt_secret`. This is one
    of the two places PyQxel stores provider keys (scheduled picks are the other), and the
    row is deleted when the user opts out or deletes the account. ``refresh_time`` is a
    local ``HH:MM`` in ``time_zone``.
    """

    __tablename__ = "nightly_refreshes"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    refresh_time: Mapped[str] = mapped_column(String(5))
    time_zone: Mapped[str] = mapped_column(String(64))
    credentials: Mapped[str] = mapped_column(Text)
    providers: Mapped[list[str]] = mapped_column(JSON)
    """Which providers' keys ``credentials`` holds, so they can be listed unencrypted. The
    user chooses them: the refresh uses no other key."""
    price_history_limits: Mapped[dict[str, int | None] | None] = mapped_column(JSON, nullable=True)
    """Most price histories each price-history key fetches a night, by provider; null in a
    value for as many as that key's plan allows, and a key left out takes its free plan's
    allowance (:data:`app.models.nightly.FREE_PLAN_HISTORIES`)."""
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    keys_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    etfs_scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When the refresh last checked every US ETF; on other nights it checks only the ETFs
    already in the user's universe."""
    universes: Mapped[list[str]] = mapped_column(JSON, server_default='["us_stocks", "us_etfs"]')
    """The sets each refresh rebuilds, combined (:data:`app.models.nightly.NightlyUniverse`)."""
    custom_symbols: Mapped[list[str]] = mapped_column(JSON, server_default="[]")
    """Tickers each refresh adds to those sets."""
    schedule: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    """Which days it runs on and each weekday's own time
    (:class:`app.models.schedule.RefreshSchedule`); null for every night at
    ``refresh_time``."""


class ScheduledPicksRecord(Base):
    """A user's opt-in to Claude's Picks made on a schedule, weekly, monthly, or both.

    The picks are made while no browser is open, so ``credentials`` holds the user's
    Anthropic key and market data keys as JSON encrypted with
    :func:`app.core.security.encrypt_secret`; the row is deleted when the user turns both
    schedules off or deletes the account. ``weekly`` and ``monthly`` are each a day and a
    local time, or null when that schedule is off; ``request`` is the picks request they
    make, the holding period aside, which each schedule sets.
    """

    __tablename__ = "scheduled_picks"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    time_zone: Mapped[str] = mapped_column(String(64))
    credentials: Mapped[str] = mapped_column(Text)
    providers: Mapped[list[str]] = mapped_column(JSON)
    """Which keys ``credentials`` holds, so they can be listed unencrypted."""
    weekly: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    """``{"weekday": 0-6, "time": "HH:MM"}``, Monday 0; null when off."""
    monthly: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    """``{"month_day": 1-31 or -1 for the last day, "time": "HH:MM"}``; null when off."""
    request: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    keys_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    weekly_ran_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    monthly_ran_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    running_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When a run started that has not finished, so two jobs do not make the same picks."""
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Why the last scheduled run made no picks; null when it did."""


class BackgroundPicksRecord(Base):
    """A user's latest list of Claude's Picks made in the background, one row per user.

    A run that gathers all the data can take longer than a request to the app may last,
    so it runs in the nightly job instead, while no browser need be open. ``credentials``
    holds the user's Anthropic key and market data keys as JSON encrypted with
    :func:`app.core.security.encrypt_secret`, from the moment it is asked for until it
    finishes, when they are deleted (null). ``request`` is the picks request it makes.
    """

    __tablename__ = "background_picks"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    request: Mapped[dict[str, Any]] = mapped_column(JSON)
    credentials: Mapped[str | None] = mapped_column(Text, nullable=True)
    """The keys, encrypted, while the run is waiting or running; null once it ends."""
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    estimated_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """About how long the run was expected to take, from the wait's plan."""
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    picks_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    """The list it made, once made."""
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Why it made no list; null when it did, or has not finished."""
    kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    """``prompt`` for a prompt to paste into Claude outside the app; null for a list."""
    prompt: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    """The prompt a ``prompt`` run made (a :class:`PicksPromptExport`), once made."""


class PicksCheckSettingsRecord(Base):
    """A run's automatic-check setting, one row per list of picks that ever had it on.

    ``automatic`` is switched on or off by the person while the run's holding period
    (to ``ends_on``) is still running. ``checked_through`` is the last trading day an
    automatic check read events for and ``priced_through`` the last day whose prices it
    read, so a day whose prices came late is still checked for exits the next evening.
    """

    __tablename__ = "picks_check_settings"

    picks_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("claude_picks.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    automatic: Mapped[bool] = mapped_column(Boolean, server_default=false())
    ends_on: Mapped[date] = mapped_column(Date)
    checked_through: Mapped[date | None] = mapped_column(Date, nullable=True)
    priced_through: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_notice: Mapped[str | None] = mapped_column(Text, nullable=True)
    """What the last automatic check could not read, such as prices with no key stored."""
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PicksCheckRecord(Base):
    """One check of a run: an automatic one (kept only when it flagged something) or one
    Claude wrote. ``flags``, ``advice``, and ``buys`` are lists of
    :class:`~app.models.checks.CheckFlag`, ``CheckAdvice``, and ``CheckBuy`` as JSON;
    an automatic check has no advice or buys. Later Claude checks start from the state
    the earlier ones' advice made, in ``created_at`` order."""

    __tablename__ = "picks_checks"
    __table_args__ = (Index("ix_picks_checks_picks_created_at", "picks_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    picks_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("claude_picks.id", ondelete="CASCADE")
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    market_day: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(16))
    """``automatic`` or ``claude``."""
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    effort: Mapped[str | None] = mapped_column(String(16), nullable=True)
    flags: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    advice: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    buys: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_picks_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    """A Claude check's note for the next list of picks, when the person marked it as their
    last check before that list."""
    notice: Mapped[str | None] = mapped_column(Text, nullable=True)
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When its notice on the run was dismissed."""
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)


class PicksCheckPromptRecord(Base):
    """What the prompt of a Claude check outside the app was made from, by list and day,
    kept until the answer comes back: the last few of each list
    (:data:`app.db.checks.CHECK_PROMPTS_KEPT`). ``context`` is a
    :class:`~app.models.checks.CheckContext`, read only when an answer is saved."""

    __tablename__ = "picks_check_prompts"
    __table_args__ = (Index("ix_picks_check_prompts_picks_day", "picks_id", "day"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    picks_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("claude_picks.id", ondelete="CASCADE")
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    day: Mapped[date] = mapped_column(Date)
    """The day the prompt was made, in New York."""
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    context: Mapped[dict[str, Any]] = mapped_column(JSON)


class CheckCredentialsRecord(Base):
    """Market data keys stored for automatic checks alone, when neither the nightly refresh
    nor scheduled picks stores some: JSON encrypted with
    :func:`app.core.security.encrypt_secret`, never an Anthropic key. Deleted once no run
    has automatic checks on, or with the account."""

    __tablename__ = "check_credentials"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    credentials: Mapped[str] = mapped_column(Text)
    providers: Mapped[list[str]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    keys_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class UserScreenerRunRecord(Base):
    """One nightly refresh of a user's own screener, kept so its status can be shown."""

    __tablename__ = "user_screener_runs"
    __table_args__ = (Index("ix_user_screener_runs_user_started_at", "user_id", "started_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    stocks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """Stocks in the universe the run built."""
    priced: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """Of those, the stocks whose price-history columns the user's keys could fill."""
    prices_as_of: Mapped[date | None] = mapped_column(Date, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage: Mapped[dict[str, int] | None] = mapped_column(JSON, nullable=True)
    """Requests the run sent to each provider, by provider name."""
    notes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    """What the run could not do as asked, and what it did instead."""
    choice: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    """What the run rebuilt and with which limits (``universes``, ``custom_symbols``, and
    ``price_history_limits``), so its request counts estimate only the same choice."""
    cost_micros: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """What the run cost to compute on Cloud Run, in millionths of a dollar: its share of the
    job's time at the job's rates (:func:`app.db.billing.run_cost_micros`)."""


class RefreshProgressRecord(Base):
    """Where a nightly refresh run in one-minute bursts has got to, so that each burst, on
    whichever instance sends it, carries on from the last one, and a crash or a deploy
    partway resumes rather than starts over.

    It exists only while the run is in progress: it is deleted, with the run's staged
    metrics, when the run finishes, fails, or stops. The run's record
    (:class:`UserScreenerRunRecord`) keeps everything released apps read.
    """

    __tablename__ = "user_screener_run_progress"

    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("user_screener_runs.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    stage: Mapped[str] = mapped_column(String(16))
    """``snapshot``, ``stocks``, ``etfs``, ``quotes``, or ``finishing``
    (:data:`app.db.refresh_progress.STAGES`)."""
    remaining: Mapped[list[str]] = mapped_column(JSON)
    """The symbols the current stage has still to ask Finnhub about, in order."""
    retries: Mapped[dict[str, int] | None] = mapped_column(JSON, nullable=True)
    """Times each symbol was put back after Finnhub said the minute's limit was reached."""
    ceiling: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """The most requests a burst sends, lowered when Finnhub answered that the limit was
    reached anyway; ``None`` for the key's own pace."""
    plan: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    """The listings the run chose, and the ETFs it asks about, from its first burst."""
    snapshot: Mapped[dict[str, float] | None] = mapped_column(JSON, nullable=True)
    """Tiingo's snapshot of the latest prices, taken in the first burst."""
    snapshot_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    usage: Mapped[dict[str, int] | None] = mapped_column(JSON, nullable=True)
    """Requests the bursts sent so far on each provider."""
    key_ids: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    """A one-way hash (:func:`app.data.usage.key_id`) of each key the run started on, never
    the key, so a key changed or unticked since stops it."""
    bursts: Mapped[int] = mapped_column(Integer, default=0)
    burst_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    """The time the bursts took on the server, which the run's cost counts."""
    cache_commands: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """The commands the bursts sent the shared cache, which the run's cost counts too."""
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_burst_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When the last burst started; the next waits until a minute and a second after it."""
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """Until when the caller that claimed the run may work on it; no other may meanwhile."""
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    """When the run last made progress; one with none for a while is ended as failed."""


class StagedMetricRecord(Base):
    """Finnhub's metrics for one stock or ETF, kept between a burst refresh's bursts until
    its finishing stage reads them; deleted when the run finishes, fails, or stops."""

    __tablename__ = "user_screener_staged_metrics"

    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("user_screener_runs.id", ondelete="CASCADE"), primary_key=True
    )
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(8))
    """``stock`` or ``etf``."""
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON)
    """The :class:`app.models.screener.ProviderScreenMetrics` read from Finnhub's answer."""


class ProviderUsageRecord(Base):
    """Requests PyQxel sent on one provider key in one clock hour (UTC), and the bytes the
    answers took, for showing a plan's use where the provider reports none.

    ``key_id`` is a one-way hash of the key (:func:`app.data.usage.key_id`), never the key.
    Rows older than :data:`app.data.usage.KEEP_DAYS` are deleted.
    """

    __tablename__ = "provider_usage"

    key_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), primary_key=True)
    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    requests: Mapped[int] = mapped_column(Integer)
    bytes: Mapped[int] = mapped_column(BigInteger)


class ProviderFeatureUsageRecord(Base):
    """Requests PyQxel sent on one provider key for one part of the app in one day, by the
    provider's own day (Tiingo's ends at midnight Eastern Standard Time, the rest at UTC
    midnight), so a daily limit the user sets on that part can be kept.

    ``key_id`` is a one-way hash of the key, never the key. Rows older than
    :data:`app.data.usage.KEEP_DAYS` are deleted.
    """

    __tablename__ = "provider_feature_usage"

    key_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), primary_key=True)
    feature: Mapped[str] = mapped_column(String(16), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    requests: Mapped[int] = mapped_column(Integer)


class ForwardEpsSnapshotRecord(Base):
    """A stock's forward EPS (analysts' estimate of next fiscal year's earnings per share)
    in one week, shared by every universe: the latest refresh in the week sets it. Kept so
    the screener can show how the estimate has moved (:mod:`app.db.estimate_revisions`)."""

    __tablename__ = "forward_eps_snapshots"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    week: Mapped[date] = mapped_column(Date, primary_key=True)
    forward_eps: Mapped[float] = mapped_column(Float)


class PublisherOutcomeRecord(Base):
    """How often Claude outside the app could read one publisher's articles in a month,
    from the answers pasted back, across every account: the site's host name and two
    counts, nothing about who pasted them or what they read. A host that nearly always
    fails is left out of new batches (:mod:`app.db.publisher_outcomes`)."""

    __tablename__ = "publisher_outcomes"

    host: Mapped[str] = mapped_column(String(253), primary_key=True)
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    read: Mapped[int] = mapped_column(Integer)
    """Articles written up."""
    failed: Mapped[int] = mapped_column(Integer)
    """Articles not read because the site blocked the fetch, a paywall stood in the way, or
    the page was missing; never one refused for too many requests, which says nothing of
    the site."""


class ProviderSymbolRecord(Base):
    """A symbol requested on one provider key in a month, for plans that limit the number
    of different symbols a month, such as Tiingo's free plan."""

    __tablename__ = "provider_usage_symbols"

    key_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), primary_key=True)
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)


class StoredHistoryRecord(Base):
    """A symbol's daily bars, as one provider served them on the user's own key, kept for
    that user alone so later pages and backtests reuse them instead of asking again.

    ``data`` is the frame as zlib-compressed JSON. ``requested_from`` is the first day
    asked for: bars starting later without a ``notice`` mean the listing began then.
    """

    __tablename__ = "stored_price_history"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    provider: Mapped[str] = mapped_column(String(16), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    requested_from: Mapped[date] = mapped_column(Date)
    first_day: Mapped[date] = mapped_column(Date)
    last_day: Mapped[date] = mapped_column(Date)
    bars: Mapped[int] = mapped_column(Integer)
    notice: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    read_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    data: Mapped[bytes] = mapped_column(LargeBinary)


class AppSettingRecord(Base):
    """A setting of the whole server, changed by its admin, such as whether data sources not
    cleared for commercial use are used at all. ``value`` holds JSON."""

    __tablename__ = "app_settings"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BillingAccountRecord(Base):
    """A user's billing with Stripe: their prepaid credit and usage subscription.

    PyQxel charges each user what their nightly refreshes cost it, at cost. Usage is paid
    from ``credit_micros`` first, and what credit does not cover goes to the subscription,
    which Stripe bills weekly, monthly, or yearly. Amounts are in millionths of a dollar,
    since one night's refresh can cost a fraction of a cent.
    """

    __tablename__ = "billing_accounts"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    stripe_customer_id: Mapped[str] = mapped_column(String(255), unique=True)
    credit_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    """Prepaid credit left; below zero when usage ran past it with no subscription to
    take the rest, which the next top-up repays."""
    subscription_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    subscription_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """Stripe's status for the subscription: ``active``, ``past_due``, ``canceled``, ..."""
    subscription_interval: Mapped[str | None] = mapped_column(String(8), nullable=True)
    """``week``, ``month``, or ``year``: how often Stripe bills the usage."""
    subscription_renews_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    subscription_cancels: Mapped[bool] = mapped_column(Boolean, default=False)
    """Whether the subscription ends when the current period does."""
    closed_country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    """The country, in the European Union or the United Kingdom, a payment of this
    account's came from and was turned away for; set, it cannot pay again."""
    payment_method_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """The card saved with a top-up for automatic top-ups, a Stripe PaymentMethod."""
    card_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    """The saved card in words, such as ``Visa ending in 4242``."""
    auto_top_up: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    """Whether credit is bought on the saved card when it falls below ``auto_top_up_below``."""
    auto_top_up_below_micros: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """The credit below which an automatic top-up is made."""
    auto_top_up_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """How much credit an automatic top-up buys, in cents, before Stripe's fee."""
    auto_top_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When the last automatic top-up was tried."""
    auto_top_up_pending: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """An automatic top-up's PaymentIntent still processing, credited once it succeeds."""
    auto_top_up_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """Why the last automatic top-up failed, which turned them off; ``None`` after one works."""
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BillingEntryRecord(Base):
    """One change to a user's billing: credit bought, refunded, or disputed, or one nightly
    refresh's cost, split between credit and the subscription.

    ``stripe_ref`` names the Stripe object or event an entry came from (a Checkout Session,
    a refund, a dispute), unique so that an event Stripe sends twice is applied once.
    """

    __tablename__ = "billing_entries"
    __table_args__ = (Index("ix_billing_entries_user_created_at", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))
    """``top_up``, ``usage``, ``refund``, or ``dispute``."""
    credit_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    """The change to the user's credit: positive for a top-up, negative for usage paid from
    it, a refund, or a dispute."""
    subscription_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    """Usage that credit did not cover, billed through the subscription."""
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When ``subscription_micros`` was reported to Stripe's meter; null until then."""
    stripe_ref: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    payment_intent: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    """The payment a top-up was paid with, so its refund or dispute can find it."""
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StageTimingRecord(Base):
    """How long one stage of an AI report took beside what was estimated, so the times the
    app shows before a report (gathering data, Claude's first pass, web search, and
    Claude's writing) can be corrected by what recent ones took
    (:mod:`app.db.timings`). No user is recorded, only the stage and the model.

    Rows older than :data:`app.db.timings.KEEP_DAYS` are deleted.
    """

    __tablename__ = "stage_timings"
    __table_args__ = (Index("ix_stage_timings_stage_recorded_at", "stage", "recorded_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stage: Mapped[str] = mapped_column(String(32))
    """What was timed, e.g. ``picks_gather`` or ``review_writing``."""
    variant: Mapped[str] = mapped_column(String(64), default="")
    """What else sets its pace: the model and effort for Claude's stages, else empty."""
    estimated_seconds: Mapped[float] = mapped_column(Float)
    """The uncorrected estimate made for it."""
    seconds: Mapped[float] = mapped_column(Float)
    """How long it took."""
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
