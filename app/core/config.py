"""Application configuration loaded from environment variables and ``.env``."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import make_url

from app.core.identity import normalize_email

PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Typed runtime settings for PyQxel.

    Values are read from the process environment first, then from ``.env`` at the
    project root. Secrets are wrapped in :class:`SecretStr` so they are not leaked
    through ``repr`` or logging.
    """

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Secrets pasted into a secret manager often end with a newline.
        str_strip_whitespace=True,
        # A blank line in .env, as copied from .env.example, means unset, not an empty key.
        env_ignore_empty=True,
    )

    app_name: str = "PyQxel"
    api_v1_prefix: str = "/api/v1"
    cors_origins: list[str] = [
        "http://localhost",
        "http://localhost:3000",
        # The native apps (Tauri) load their bundled pages from these origins: the first
        # on macOS and iOS, the second on Windows and Android.
        "tauri://localhost",
        "http://tauri.localhost",
    ]

    anthropic_api_key: SecretStr | None = Field(
        default=None,
        description="The server owner's Anthropic key. Never used to serve requests: each "
        "user's analyses run on the key their request carries. Only the test suite reads it.",
    )
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    picks_effort: Literal["low", "medium", "high", "xhigh", "max"] = Field(
        default="high",
        description="The effort lists of Claude's Picks are written at in the app (by "
        "hand, scheduled, or in the background), on ``anthropic_model``: a list weighs "
        "hundreds of candidates and the whole portfolio at once, so it thinks longer than "
        "a report, a review, the first pass, or a Claude check, which keep "
        "``anthropic_effort``.",
    )
    first_pass_model: str = Field(
        default="claude-sonnet-5-5",
        description="The model of the first pass over the whole screener for Claude's "
        "Picks: a cheaper one, since it reads thousands of securities' figures.",
    )
    first_pass_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    assistant_model: str = Field(
        default="claude-sonnet-5-5",
        description="The model the Backtest page's coding assistant runs on: writing and "
        "fixing strategy code needs less than research does, and Sonnet costs a fraction "
        "of Opus.",
    )
    assistant_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    article_model: str = Field(
        default="claude-sonnet-5-5",
        description="The model that reads news articles through Anthropic's web fetch tool "
        "and writes them up for the reports, on each user's key: faithful note-taking "
        "needs no more, and costs a fraction of what the reports' model does.",
    )
    article_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    anthropic_timeout_seconds: float = 180.0
    financial_data_api_key: SecretStr | None = Field(
        default=None,
        description="The server owner's Financial Modeling Prep key. Like "
        "``anthropic_api_key``, never used to serve requests.",
    )
    alpha_vantage_api_key: SecretStr | None = Field(
        default=None,
        description="The server owner's Alpha Vantage key. Like ``anthropic_api_key``, never "
        "used to serve requests.",
    )
    finnhub_api_key: SecretStr | None = Field(
        default=None,
        description="The server owner's Finnhub key. Like ``anthropic_api_key``, never used to "
        "serve requests.",
    )
    github_client_id: str | None = Field(
        default=None,
        description="Client ID of the GitHub OAuth app people sign in with; GitHub sign-in "
        "is offered when it and ``github_client_secret`` are set.",
    )
    github_client_secret: SecretStr | None = None
    google_client_id: str | None = Field(
        default=None,
        description="Client ID of the Google OAuth client people sign in with; Google "
        "sign-in is offered when it and ``google_client_secret`` are set.",
    )
    google_client_secret: SecretStr | None = None
    apple_sign_in_enabled: bool = Field(
        default=False,
        description="Offer Sign in with Apple. Off by default; it also needs the four "
        "``apple_*`` values below, from a paid Apple Developer account.",
    )
    apple_client_id: str | None = Field(
        default=None, description="The Services ID people sign in to with Apple."
    )
    apple_team_id: str | None = Field(
        default=None, description="The Apple Developer team that owns the Services ID."
    )
    apple_key_id: str | None = Field(
        default=None, description="The ID of the Sign in with Apple key below."
    )
    apple_private_key: SecretStr | None = Field(
        default=None,
        description="The Sign in with Apple private key: the text of the ``.p8`` file Apple "
        "issues, which signs a client secret for each sign-in.",
    )
    public_url: str | None = Field(
        default=None,
        description="The website's address, such as https://pyqxel.example, which emailed "
        "sign-in links point to. It is set rather than read from each request, since a "
        "request's Host header is the sender's to write and would let them point a link "
        "carrying someone's sign-in token at their own site.",
    )
    smtp_host: str | None = Field(
        default=None,
        description="Mail server that sends sign-in emails, such as smtp.gmail.com, reached "
        "with STARTTLS on ``smtp_port``. Signing in with an email and password is offered "
        "when it, ``smtp_username``, ``smtp_password``, ``email_from``, and ``public_url`` "
        "are set, or when ``email_to_console`` is on.",
    )
    smtp_port: int = Field(default=587, ge=1, le=65535, description="The mail server's port.")
    smtp_username: str | None = Field(
        default=None,
        description="The account that signs in to the mail server, such as "
        "pyqxel.app@gmail.com.",
    )
    smtp_password: SecretStr | None = Field(
        default=None,
        description="Its password; for Gmail, an app password made for PyQxel, never the "
        "account's own password.",
    )
    email_from: str | None = Field(
        default=None,
        description="Who sign-in emails come from, such as 'PyQxel <pyqxel.app@gmail.com>'; "
        "with Gmail, the account in ``smtp_username``, since Gmail sends only as it.",
    )
    email_to_console: bool = Field(
        default=False,
        description="For development only: write sign-in emails to the server's log instead "
        "of sending them, with links to ``public_url`` or else http://localhost:5173.",
    )
    admin_email: str | None = Field(
        default=None,
        description="Email of the account that sees admin settings. Accounts are matched by "
        "the verified email they sign in with; no account is admin when unset.",
    )
    refund_request_email: str | None = Field(
        default="pyqxel.app@gmail.com",
        description="Where Settings' refund requests are emailed: PyQxel's support inbox, "
        "the address the policy pages give. Without it, or a way to send email, the button "
        "is not offered.",
    )
    sign_in_key_days: int = Field(
        default=30,
        ge=1,
        le=365,
        description="Days an API key issued by signing in on the website stays valid; keys "
        "created for scripts do not expire.",
    )
    min_app_version: str = Field(
        default="0.3.0",
        pattern=r"^[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}$",
        description="The oldest native app version served; older apps, and the v0.1.0 and "
        "v0.2.0 apps, which send no version, are asked to update. Never applied above the "
        "server's own version.",
    )
    rate_limit_per_minute: int = Field(
        default=120,
        ge=1,
        description="Requests each user may make per minute, across all endpoints.",
    )
    sec_user_agent: str | None = None
    sec_section_max_chars: int = Field(default=60_000, ge=1_000)
    web_dist_dir: Path = Field(
        default=PROJECT_ROOT / "web" / "dist",
        description="The built web frontend (``npm run build`` in ``web/``), served at ``/`` "
        "when present.",
    )

    database_url: str = Field(
        default=f"sqlite+aiosqlite:///{PROJECT_ROOT / 'data_cache' / 'pyqxel.db'}",
        description="SQLAlchemy async URL for stored backtests, e.g. "
        "postgresql+asyncpg://user:pass@host/pyqxel. Plain postgres:// URLs, as hosting "
        "platforms provide them, are converted.",
    )
    database_pgbouncer: bool = Field(
        default=False,
        description="Set when DATABASE_URL goes through PgBouncer in transaction mode, as "
        "pooled URLs from Neon and Supabase do: asyncpg's "
        "prepared statement cache then breaks, so it is turned off. Harmless otherwise.",
    )
    redis_url: SecretStr | None = Field(
        default=None,
        description="Redis URL for caching market data; caching is off when unset.",
    )
    screener_min_market_cap: float = Field(
        default=50_000_000.0,
        ge=0,
        description="Smallest market cap, in US dollars, a stock needs to enter the screened "
        "universe.",
    )
    screener_min_dollar_volume: float = Field(
        default=1_000_000.0,
        ge=0,
        description="Smallest average daily dollar volume a stock needs to enter the universe.",
    )
    screener_min_price: float = Field(
        default=2.0,
        ge=0,
        description="Smallest share price a stock needs to enter the universe, leaving out "
        "penny stocks.",
    )
    screener_fmp_api_key: SecretStr | None = Field(
        default=None,
        description="Financial Modeling Prep key the screener refresh uses for prices, "
        "market caps, sectors, and exchange rates. Every account sees the universe it builds, "
        "so it must be on a plan whose terms allow showing FMP data to your users, and cover "
        "the company screener. Without it, the refresh runs only its shared SEC stage.",
    )
    screener_fmp_requests_per_minute: int = Field(
        default=300,
        ge=1,
        description="FMP requests the screener refresh makes per minute at most; set it to "
        "your plan's limit. A full price download takes one request per listed stock.",
    )
    screener_fundamentals_refresh_days: float = Field(
        default=7.0,
        gt=0,
        description="How often the universe's financials are rebuilt from the SEC's bulk "
        "archive; companies file quarterly, so weekly keeps them current.",
    )
    credentials_encryption_key: SecretStr | None = Field(
        default=None,
        description="Fernet key that encrypts the provider keys of users who opt in to the "
        "nightly screener refresh, the only keys PyQxel stores; generate one with "
        "``python -m app.jobs.users generate-encryption-key``. Without it, no one can opt in.",
    )
    nightly_refresh_concurrency: int = Field(
        default=8,
        ge=1,
        description="Users whose nightly screener refreshes run at once. Each runs on its "
        "own keys and within its own providers' rate limits.",
    )
    nightly_job: str | None = Field(
        default=None,
        description="The Cloud Run job that runs nightly refreshes, as "
        "projects/PROJECT/locations/REGION/jobs/JOB. Cloud Scheduler calls the service "
        "every hour, which starts this job only when a refresh is due. Unset, as in "
        "development, that hourly call answers 404.",
    )
    nightly_bursts: bool = Field(
        default=False,
        description="Whether nightly refreshes ask Finnhub in one-minute bursts, storing "
        "their progress between bursts, rather than running whole in the nightly job, which "
        "mostly waits on Finnhub's limit a minute. On, ``python -m app.jobs.nightly`` runs the "
        "bursts itself, a minute apart, then finishes the refreshes (as on a laptop), and "
        "``python -m app.jobs.nightly finish`` only finishes the refreshes whose bursts are "
        "done. Off, every refresh runs whole in the job, as before.",
    )
    nightly_trigger_caller: str | None = Field(
        default=None,
        description="The service account Cloud Scheduler signs its hourly call with; a call "
        "signed by any other account is refused.",
    )
    stripe_secret_key: SecretStr | None = Field(
        default=None,
        description="The Stripe key PyQxel bills users with (a restricted key, rk_, or a "
        "secret one, sk_). Set, users pay for their nightly refreshes from prepaid credit or a "
        "usage subscription; unset, as in development, refreshes are free and billing is off.",
    )
    nightly_billed: bool = Field(
        default=False,
        description="Whether nightly refreshes must be paid for, on the nightly job, which "
        "has no Stripe key: deploy/cloud-run.sh sets it when the service bills, so the job "
        "runs only refreshes someone is paying for.",
    )
    stripe_webhook_secret: SecretStr | None = Field(
        default=None,
        description="The signing secret (whsec_) of the Stripe webhook endpoint that tells "
        "PyQxel about payments; events whose signature does not match it are refused.",
    )
    job_cpu_second_usd: float = Field(
        default=0.000018,
        ge=0,
        description="What Cloud Run charges for one vCPU-second of a job, in dollars "
        "(us-central1), from which each user's nightly refresh is billed at cost.",
    )
    job_gib_second_usd: float = Field(
        default=0.000002,
        ge=0,
        description="What Cloud Run charges for one GiB-second of a job's memory, in dollars.",
    )
    service_cpu_second_usd: float = Field(
        default=0.000024,
        ge=0,
        description="What Cloud Run charges for one vCPU-second of the request-billed "
        "service, in dollars (us-central1), from which a nightly refresh's one-minute "
        "bursts are billed at cost.",
    )
    service_gib_second_usd: float = Field(
        default=0.0000025,
        ge=0,
        description="What Cloud Run charges for one GiB-second of the service's memory, in "
        "dollars.",
    )
    nightly_service_cpus: float = Field(
        default=1.0,
        gt=0,
        description="The vCPUs the service runs with (deploy/cloud-run.sh), which a nightly "
        "refresh's bursts are billed for.",
    )
    nightly_service_memory_gib: float = Field(
        default=2.0, gt=0, description="The memory the service runs with, in GiB."
    )
    nightly_job_cpus: float = Field(
        default=1.0, gt=0, description="The vCPUs the nightly job runs with (deploy/cloud-run.sh)."
    )
    nightly_job_memory_gib: float = Field(
        default=1.0, gt=0, description="The memory the nightly job runs with, in GiB."
    )
    database_cu_hour_usd: float = Field(
        default=0.0,
        ge=0,
        description="What the database host charges for one compute-unit-hour, in dollars: "
        "0 while Neon's free plan covers the database, 0.106 on Neon's Launch plan. The "
        "database's compute sleeps when nothing reads it, so a nightly refresh, which reads "
        "it through its run, pays its share of the time it keeps it awake, at cost.",
    )
    database_compute_units: float = Field(
        default=0.25,
        gt=0,
        description="The compute units the database runs at while a refresh keeps it awake: "
        "Neon's smallest size, where autoscaling rests under a refresh's light load.",
    )
    database_suspend_seconds: float = Field(
        default=300.0,
        ge=0,
        description="How long the database's compute stays awake after its last query "
        "before it sleeps (Neon's scale-to-zero delay), which a refresh's end also costs.",
    )
    cache_100k_commands_usd: float = Field(
        default=0.0,
        ge=0,
        description="What the hosted Redis charges for 100,000 commands, in dollars: 0 while "
        "Upstash's free plan covers it, 0.20 on its pay-as-you-go plan. A nightly refresh, "
        "and a list of picks made with no one waiting, pays for those it sends, at cost.",
    )
    web_search_max_uses: int = Field(
        default=6,
        ge=1,
        le=20,
        description="Most web searches Claude may make for one report when the user asks "
        "for the web to be searched; Anthropic bills each search to the user's key.",
    )
    picks_web_searches: int = Field(
        default=40,
        ge=1,
        le=100,
        description="Most web searches the research step before a list of picks may make, "
        "a safety cap on the user's key: the task asks for the backdrop, the likeliest "
        "picks' news, the case against each new buy, and the holdings' events in the "
        "holding period, and stops when more searches add nothing.",
    )
    analysis_cache_ttl_seconds: float = Field(
        default=86_400.0,
        ge=0,
        description="How long a stored AI analysis is reused instead of paying for a new "
        "one; 0 always writes a new one.",
    )

    @field_validator("database_url")
    @classmethod
    def _use_asyncpg(cls, value: str) -> str:
        """Point plain Postgres URLs at the asyncpg driver.

        asyncpg names libpq's ``sslmode`` ``ssl`` and rejects ``channel_binding``, which it
        negotiates by itself.
        """
        url = make_url(value)
        if url.drivername not in ("postgres", "postgresql", "postgresql+asyncpg"):
            return value
        query = dict(url.query)
        if "sslmode" in query:
            query["ssl"] = query.pop("sslmode")
        query.pop("channel_binding", None)
        return url.set(drivername="postgresql+asyncpg", query=query).render_as_string(
            hide_password=False
        )

    @field_validator("admin_email")
    @classmethod
    def _normalize_email(cls, value: str | None) -> str | None:
        """Store the address as accounts store theirs, so they compare equal; blank is unset."""
        return normalize_email(value) or None if value is not None else None


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide :class:`Settings` instance, created on first use."""
    return Settings()
