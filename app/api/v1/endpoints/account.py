"""The authenticated user's account: AI limits, PyQxel API keys, admin settings, and
deleting the account.

Each account pays for its own usage, with provider keys PyQxel never stores: the browser
keeps them and sends them with each request (see :mod:`app.core.credentials`), so AI
analyses run on the Anthropic key the request carries, market data on its Financial
Modeling Prep key, the gaps on its Alpha Vantage key, and news on its Finnhub key.

The one exception is the nightly screener refresh, which runs while no browser is open: a
user who opts in has their market data keys stored, encrypted, until they opt out or
delete the account (see :mod:`app.db.nightly`).
"""

import re
from datetime import datetime, timezone
import logging
from collections.abc import Mapping
from typing import Annotated, Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Body,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Match

import stripe
from app.version import __version__
from app.api.auth import CurrentUser, authenticate, presented_key, uses_restricted_sources
from app.api.sign_in_ways import PersonOnly, require_person
from app.api.v1.endpoints.two_factor import require_code
from app.billing import stripe_api
from app.core.config import get_settings
from app.core.credentials import ProviderKeys, current_provider_keys
from app.core.security import CredentialsUnavailableError, encryption_available, key_hint
from app.db.scheduled_picks import (
    MissingAnthropicKeyError,
    NothingScheduledError,
    schedule_conflicts,
    schedule_status,
)
from app.db.scheduled_picks import disable as disable_picks_schedule
from app.db.scheduled_picks import enable as enable_picks_schedule
from app.models.picks import (
    PicksScheduleSettings,
    PicksScheduleStatus,
    ScheduleConflictCheck,
    ScheduleConflicts,
)
from app.db import billing
from app.db.app_settings import (
    STYLE_FACTORS,
    ARTICLE_PAGES,
    RESTRICTED_SOURCE_USES,
    RESTRICTED_SOURCES,
    server_offers_style_factors,
    server_reads_article_pages,
    server_uses_restricted_sources,
    set_setting,
)
from app.db.nightly import (
    MissingFinnhubKeyError,
    PriceLimits,
    UniverseChoice,
    add_custom_symbols,
    disable,
    enable,
    refresh_status,
    sharing,
)
from app.db.refresh_coverage import refresh_tickers, ticker_coverage
from app.db.session import get_session
from app.db.users import (
    User,
    ai_usage,
    create_api_key,
    delete_user,
    list_api_keys,
    is_own_key,
    revoke_api_key,
    update_limits,
    update_own_restricted_sources,
)
from app.models.account import (
    Account,
    AdminSettingsUpdate,
    AiLimits,
    ApiKeyCreate,
    ApiKeyInfo,
    NewApiKey,
    ProviderCredential,
)
from app.models.nightly import (
    EVERYTHING,
    MAX_CUSTOM_SYMBOLS,
    MAX_PRICE_HISTORIES,
    PRICE_KEY_ORDER,
    NightlyProvider,
    NightlyRefreshSettings,
    NightlyRefreshStatus,
    NightlySharing,
    NightlySharingCheck,
    NightlyUniverse,
    RefreshTickerList,
    TickerCoverageList,
    TickerCoverageRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter()

ALL_METHODS: list[str] = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

Session = Annotated[AsyncSession, Depends(get_session)]


def _database_error(exc: SQLAlchemyError | CredentialsUnavailableError) -> HTTPException:
    logger.error("Account database request failed: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="The account database is unavailable.",
    )


def _sent(keys: ProviderKeys, provider: str) -> ProviderCredential:
    """Whether the request carried ``provider``'s key, and its last characters."""
    secret = getattr(keys, provider)
    if secret is None:
        return ProviderCredential(configured=False)
    return ProviderCredential(configured=True, hint=key_hint(secret.get_secret_value()))


async def _account(session: AsyncSession, user: User) -> Account:
    keys = current_provider_keys()
    return Account(
        server_version=__version__,
        id=UUID(user.id),
        email=user.email,
        created_at=user.created_at,
        anthropic=_sent(keys, "anthropic"),
        fmp=_sent(keys, "fmp"),
        alpha_vantage=_sent(keys, "alpha_vantage"),
        finnhub=_sent(keys, "finnhub"),
        tiingo=_sent(keys, "tiingo"),
        eodhd=_sent(keys, "eodhd"),
        limits=user.limits,
        usage=await ai_usage(session, user.id),
        rate_limit_per_minute=get_settings().rate_limit_per_minute,
        market_data_fallback=False,
        sec_filings=bool(get_settings().sec_user_agent),
        style_factors=(
            uses_restricted_sources(user)
            or await server_uses_restricted_sources()
            or await server_offers_style_factors()
        ),
        admin=(
            {
                # Released apps' admin cards read these two; no source stands behind them.
                "yfinance_fallback": False,
                "yfinance_fallback_from_server": False,
                "restricted_sources": await server_uses_restricted_sources(),
                "own_restricted_sources": user.own_restricted_sources,
                "style_factors": await server_offers_style_factors(),
                "article_pages": await server_reads_article_pages(),
                "restricted_source_uses": list(RESTRICTED_SOURCE_USES),
            }
            if user.is_admin
            else None
        ),
    )


@router.get("", response_model=Account, summary="Your account")
async def read_account(user: CurrentUser, session: Session) -> Account:
    """Return the account: which provider keys this request carried, AI limits, and recent
    usage."""
    try:
        return await _account(session, user)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.put("/limits", response_model=Account, summary="Set your AI request limits")
async def store_limits(
    user: CurrentUser, session: Session, limits: Annotated[AiLimits, Body()]
) -> Account:
    """Cap how many new AI analyses may be written for you per hour and per day.

    They are billed to your own Anthropic key, so the limits are yours to choose; ``null``
    removes a cap. Analyses beyond a cap are refused with 429 until the window passes.
    """
    try:
        updated = await update_limits(session, user.id, limits)
        return await _account(session, updated)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.get("/api-keys", response_model=list[ApiKeyInfo], summary="List your API keys")
async def read_api_keys(user: CurrentUser, session: Session) -> list[ApiKeyInfo]:
    """Return your PyQxel API keys, oldest first, without the keys themselves."""
    try:
        return await list_api_keys(session, user.id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.post(
    "/api-keys",
    response_model=NewApiKey,
    status_code=status.HTTP_201_CREATED,
    summary="Create an API key",
    dependencies=[PersonOnly],
)
async def add_api_key(
    user: CurrentUser,
    session: Session,
    request: Annotated[ApiKeyCreate, Body()],
    http_request: Request,
) -> NewApiKey:
    """Create another PyQxel API key, e.g. one per device. The key is shown only now.
    With two-factor sign-in on, it needs ``code``, so a stolen sign-in cannot make itself
    a key that outlasts it.

    Returns 400 for a missing or wrong code and 429 beyond the codes allowed.
    """
    try:
        await require_code(session, user.id, request.code, http_request)
        return await create_api_key(session, user.id, request.name)
    except (SQLAlchemyError, CredentialsUnavailableError) as exc:
        await session.rollback()
        raise _database_error(exc) from exc


@router.delete(
    "/api-keys/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Revoke an API key",
)
async def remove_api_key(
    key_id: UUID, user: CurrentUser, session: Session, request: Request
) -> Response:
    """Revoke one of your API keys; requests with it are refused from now on.

    Returns 404 for keys that are not yours, and 403 for a script key revoking another
    key; it may revoke itself.
    """
    try:
        if not await is_own_key(session, presented_key(request), key_id):
            await require_person(request, user, session)
        revoked = await revoke_api_key(session, user.id, key_id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    if not revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such API key.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/nightly-refresh",
    response_model=NightlyRefreshStatus,
    summary="Your nightly screener refresh",
)
async def read_nightly_refresh(
    user: CurrentUser,
    session: Session,
    use_key: Annotated[
        list[NightlyProvider],
        Query(description="Keys being considered, to preview what a refresh would use."),
    ] = [],  # noqa: B006
    price_limit: Annotated[
        list[str],
        Query(
            max_length=4,
            description="Price-history limits being considered, likewise, as KEY:COUNT, or "
            "KEY:all for as many as that key's plan allows (tiingo:50, eodhd:all); a key "
            "left out takes its free plan's allowance.",
        ),
    ] = [],  # noqa: B006
    universe: Annotated[
        list[NightlyUniverse],
        Query(
            description="The sets a refresh would rebuild, likewise; every US stock and ETF "
            "when none is given."
        ),
    ] = [],  # noqa: B006
    custom_symbol: Annotated[
        list[str],
        Query(max_length=MAX_CUSTOM_SYMBOLS, description="Tickers it would add, likewise."),
    ] = [],  # noqa: B006
) -> NightlyRefreshStatus:
    """Return whether your nightly screener refresh is on, when it runs, which of your
    keys it stores, how its latest runs went, and about how many requests one refresh
    sends on each key (``key_use``). With ``use_key``, ``key_use`` previews a choice of
    keys, of each price-history key's limit (``price_limit``), and of the sets
    (``universe``) and tickers (``custom_symbol``) it rebuilds, before they are saved.

    Returns 422 for a malformed ``price_limit``, and 503 when the database is unavailable.
    """
    choice = UniverseChoice(
        universes=(
            tuple(dict.fromkeys(universe)) if universe or custom_symbol else tuple(EVERYTHING)
        ),
        custom_symbols=tuple(dict.fromkeys(symbol.strip().upper() for symbol in custom_symbol)),
    )
    preview = (list(use_key), _price_limits(price_limit), choice) if use_key else None
    try:
        return await refresh_status(session, user.id, encryption_available(), preview=preview)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


def _price_limits(given: list[str]) -> PriceLimits:
    """The price-history limits a preview asks about, as KEY:COUNT or KEY:all.

    Raises:
        HTTPException: 422 for one that is not of a price-history key, or not a count
            from 0 to 10,000.
    """
    limits: PriceLimits = {}
    for item in given:
        key, _, count = item.partition(":")
        if key not in PRICE_KEY_ORDER:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"No price-history key {key!r}."
            )
        if count == "all":
            limits[key] = None
        elif re.fullmatch(r"[0-9]{1,9}", count) and int(count) <= MAX_PRICE_HISTORIES:
            limits[key] = int(count)
        else:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"{item!r} is not KEY:COUNT or KEY:all."
            )
    return limits


@router.put(
    "/nightly-refresh",
    response_model=NightlyRefreshStatus,
    summary="Turn on your nightly screener refresh",
)
async def store_nightly_refresh(
    user: CurrentUser, session: Session, settings: Annotated[NightlyRefreshSettings, Body()]
) -> NightlyRefreshStatus:
    """Opt in to a nightly refresh of your own screener, or change when it runs.

    Each night at ``refresh_time`` in ``time_zone``, your own universe (every US stock and
    ETF, or the sets ``universes`` chooses, combined, with the tickers in
    ``custom_symbols``) is rebuilt from the SEC's shared list of stocks and financials,
    Finnhub's free metrics on your Finnhub key, and price-history columns from whichever
    price-history key you have (Tiingo, FMP, EODHD, or Alpha Vantage). It runs with no
    browser open, so the market data keys this request carries are stored, encrypted,
    replacing any stored before; this refresh never stores your Anthropic key. Send this again after
    changing a key.

    Returns 422 without a Finnhub key, or for an unknown time zone; 503 when this server
    cannot store keys or the database is unavailable.
    """
    try:
        await enable(session, user.id, settings, current_provider_keys())
        return await refresh_status(session, user.id, encryption_available())
    except MissingFinnhubKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except CredentialsUnavailableError as exc:
        logger.error("Cannot store keys for a nightly refresh: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="This server cannot store keys, so the nightly refresh is not available.",
        ) from None
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.delete(
    "/nightly-refresh",
    response_model=NightlyRefreshStatus,
    summary="Turn off your nightly screener refresh",
)
async def remove_nightly_refresh(user: CurrentUser, session: Session) -> NightlyRefreshStatus:
    """Opt out of the nightly refresh: your stored keys are deleted at once, and no more
    refreshes run. Your last universe stays, with its date, until you delete your account.

    Returns 503 when the database is unavailable.
    """
    try:
        await disable(session, user.id)
        return await refresh_status(session, user.id, encryption_available())
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.get(
    "/nightly-refresh/tickers",
    response_model=RefreshTickerList,
    summary="Every ticker your screener refresh would fetch",
)
async def read_refresh_tickers(user: CurrentUser, session: Session) -> RefreshTickerList:
    """List every ticker your nightly refresh's settings cover: the stocks of each set you
    chose (every US stock, Nasdaq, the S&P 500, the Nasdaq-100, international companies),
    the ETFs your last refresh kept, and the tickers you added, each with the sets that
    bring it in and whether your stored screener holds it (with the date of the refresh
    that fetched it). Built from stored data alone, so it costs no provider request.

    Returns 503 when the database is unavailable.
    """
    try:
        return await refresh_tickers(session, user.id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.post(
    "/nightly-refresh/custom-symbols",
    response_model=NightlyRefreshStatus,
    summary="Add tickers to your screener refresh",
)
async def add_refresh_symbols(
    user: CurrentUser, session: Session, body: Annotated[TickerCoverageRequest, Body()]
) -> NightlyRefreshStatus:
    """Add ``symbols`` to the tickers your nightly refresh fetches as well as its sets,
    after those already there, keeping its time, keys, and every other setting as they
    are; the next refresh brings them in, whatever their size. Nothing is fetched now.

    Returns 404 when you have no nightly refresh, 422 when it would add more than its
    most tickers, and 503 when the database is unavailable.
    """
    try:
        added = await add_custom_symbols(session, user.id, body.symbols)
        if not added:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Turn on your nightly refresh first, on the Refresh Schedule tab.",
            )
        return await refresh_status(session, user.id, encryption_available())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.post(
    "/nightly-refresh/sharing",
    response_model=NightlySharing,
    summary="Which other refreshes would start with yours",
)
async def check_refresh_sharing(
    user: CurrentUser, session: Session, body: Annotated[NightlySharingCheck, Body()]
) -> NightlySharing:
    """Say, for each run of a refresh schedule being considered over the next two weeks,
    how many other users' refreshes start with it and split the server's time, counting
    each of theirs only on the days it runs; and when most of theirs start. Nothing is
    saved.

    Returns 503 when the database is unavailable.
    """
    try:
        return await sharing(session, user.id, body, datetime.now(timezone.utc))
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.post(
    "/nightly-refresh/coverage",
    response_model=TickerCoverageList,
    summary="Whether your screener refresh fetches some tickers",
)
async def check_refresh_coverage(
    user: CurrentUser, session: Session, body: Annotated[TickerCoverageRequest, Body()]
) -> TickerCoverageList:
    """Say, for each ticker in ``symbols``, whether your stored screener holds it, the next
    refresh will fetch it, the last refresh left it out, or your settings do not cover it,
    and whether adding it to the refresh's tickers would bring it in. Built from stored
    data alone, so it costs no provider request. Nothing is saved.

    Returns 503 when the database is unavailable.
    """
    try:
        return await ticker_coverage(session, user.id, body.symbols)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.post(
    "/schedule-conflicts",
    response_model=ScheduleConflicts,
    summary="Check scheduled picks against the screener refresh",
)
async def check_schedule_conflicts(
    user: CurrentUser, session: Session, body: Annotated[ScheduleConflictCheck, Body()]
) -> ScheduleConflicts:
    """Say where scheduled picks would start while your screener refresh runs, over the
    next two months, for a schedule about to be saved (either side; the other as stored).
    Such picks wait for the refresh to finish, so they come later than set; the warnings
    let you choose another time or keep it. Nothing is saved. Returns 503 when the
    database is unavailable."""
    try:
        warnings = await schedule_conflicts(session, user.id, body.nightly, body.picks)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    return ScheduleConflicts(warnings=warnings)


@router.get(
    "/picks-schedule",
    response_model=PicksScheduleStatus,
    summary="Your scheduled Claude's Picks",
)
async def read_picks_schedule(user: CurrentUser, session: Session) -> PicksScheduleStatus:
    """Return whether Claude's Picks are made on a schedule for you, when each schedule
    runs next, and how the last run went. Returns 503 when the database is unavailable."""
    try:
        return await schedule_status(session, user.id, encryption_available())
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.put(
    "/picks-schedule",
    response_model=PicksScheduleStatus,
    summary="Make Claude's Picks on a schedule",
)
async def store_picks_schedule(
    user: CurrentUser, session: Session, settings: Annotated[PicksScheduleSettings, Body()]
) -> PicksScheduleStatus:
    """Have Claude's Picks made weekly, monthly, or both, for a week's or a month's holding
    period, with the rest of ``request`` (profile, web search, waiting, holdings shown).

    Each runs at its day and time in ``time_zone``, on the next hourly check, and never
    while your own screener refresh is running: it then waits for the refresh to finish.
    Both falling due together run in one go. The picks are made with no browser open, so
    the Anthropic key and market data keys this request carries are stored, encrypted,
    replacing any stored before; send this again after changing a key. They are written
    on your Anthropic key, within your AI limits, and stored with your other picks.

    Returns 422 without an Anthropic key, with neither schedule, or for an unknown time
    zone; 503 when this server cannot store keys or the database is unavailable.
    """
    try:
        await enable_picks_schedule(session, user.id, settings, current_provider_keys())
        return await schedule_status(session, user.id, encryption_available())
    except (MissingAnthropicKeyError, NothingScheduledError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except CredentialsUnavailableError as exc:
        logger.error("Cannot store keys for scheduled picks: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="This server cannot store keys, so scheduled picks are not available.",
        ) from None
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.delete(
    "/picks-schedule",
    response_model=PicksScheduleStatus,
    summary="Stop making Claude's Picks on a schedule",
)
async def remove_picks_schedule(user: CurrentUser, session: Session) -> PicksScheduleStatus:
    """Turn both schedules off: the stored keys are deleted at once. Picks already made
    stay with your others. Returns 503 when the database is unavailable."""
    try:
        await disable_picks_schedule(session, user.id)
        return await schedule_status(session, user.id, encryption_available())
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


@router.delete(
    "",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete your account",
    dependencies=[PersonOnly],
)
async def delete_account(user: CurrentUser, session: Session) -> Response:
    """Delete your account and everything it holds, at once and for good.

    Your PyQxel API keys, sign-in links to GitHub and Google, holdings, stored backtests,
    analyses, and simulations, and your nightly screener refresh with the keys it stored
    and the universe it built are deleted, and every API key stops
    working. Signing in again afterwards starts a new, empty account. A usage subscription
    ends at the end of its period, billing the refreshes so far, and credit left is
    refunded to the cards that paid for it.
    """
    try:
        await _close_billing(session, user.id)
        await delete_user(session, user.id)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc
    logger.info("Deleted account %s at its owner's request.", user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _close_billing(session: AsyncSession, user_id: str) -> None:
    """End the user's subscription, forget their saved card, and refund their credit left,
    before the account that records them is deleted. Stripe's failures are logged, not
    raised: the account is deleted either way, and a subscription with no usage reported
    bills nothing."""
    if not stripe_api.billing_enabled():
        return
    account = await billing.get_account(session, user_id)
    if account is None:
        return
    try:
        # Usage not yet reported would be lost with the account; its last bill needs it.
        await stripe_api.report_usage(session)
        await stripe_api.cancel_subscription(account)
        # No automatic top-up may charge the card once the account is gone.
        await stripe_api.forget_card(session, account)
        refunded = await stripe_api.refund_unused_credit(session, account)
    except stripe.StripeError as exc:
        logger.warning("Billing for account %s was not closed: %s", user_id, exc)
        return
    if refunded:
        logger.info("Refunded $%.2f of unused credit to account %s.", refunded / 100, user_id)


async def _as_if_missing(request: Request) -> HTTPException:
    """The error the app gives ``request`` when the admin route is not there.

    Routing tries the other routes as Starlette would: a full match is the web frontend's
    catch-all, which answers API paths with 404; a path match with the wrong method is
    405, naming that route's methods as the route itself names them (Starlette's order has
    changed between versions, so it is never copied here); anything else is 404.
    """
    for route in request.app.router.routes:
        if getattr(route, "endpoint", None) is store_admin_settings:
            continue
        match, _ = route.matches(request.scope)
        if match is Match.FULL:
            break
        if match is Match.PARTIAL:
            return await _wrong_method(route, request)
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


async def _wrong_method(route: Any, request: Request) -> HTTPException:
    """The 405 ``route`` gives ``request``, whose method it does not take: a route raises
    it before reading or sending anything, given a scope with the app in it."""

    async def never_sends(message: Any) -> None:
        raise RuntimeError("A route sent a response for a method it does not take.")

    headers: Mapping[str, str] | None = None
    try:
        await route.handle(request.scope, request.receive, never_sends)
    except StarletteHTTPException as exc:
        headers = exc.headers
    methods = getattr(route, "methods", None) or ()
    return HTTPException(
        status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
        detail="Method Not Allowed",
        headers=dict(headers) if headers else {"Allow": ", ".join(sorted(methods))},
    )


async def store_admin_settings(request: Request, session: Session) -> Account:
    """Turn on or off, with ``PUT``, the whole server's use of data sources not cleared for
    commercial use (``restricted_sources``), or the admin's own use of them while the
    server does not (``own_restricted_sources``), and
    whether the whole server offers the size, value, and momentum factors estimated from
    ETFs (``style_factors``), and whether the server reads publishers' news pages itself for
    every account (``article_pages``); an omitted field is left as it is.

    Only the account ``ADMIN_EMAIL`` names may. Everyone else, signed in or not, gets the
    answer a path that does not exist gets, and the route is left out of the API schema,
    so no one can tell there are admin settings, or whose they are. ``yfinance_fallback``,
    which released apps may still send, is accepted and ignored: yfinance is gone.
    """
    try:
        user = await authenticate(request)
    except HTTPException:
        raise await _as_if_missing(request) from None
    if request.method != "PUT" or not user.is_admin:
        raise await _as_if_missing(request)
    await require_person(request, user, session)
    try:
        changes = AdminSettingsUpdate.model_validate_json(await request.body())
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
    try:
        if changes.restricted_sources is not None:
            await set_setting(session, RESTRICTED_SOURCES, changes.restricted_sources)
        if changes.style_factors is not None:
            await set_setting(session, STYLE_FACTORS, changes.style_factors)
        if changes.article_pages is not None:
            await set_setting(session, ARTICLE_PAGES, changes.article_pages)
        if changes.own_restricted_sources is not None:
            user = await update_own_restricted_sources(
                session, user.id, changes.own_restricted_sources
            )
        logger.info("Admin %s changed admin settings: %s.", user.id, changes.model_dump())
        return await _account(session, user)
    except SQLAlchemyError as exc:
        raise _database_error(exc) from exc


def add_admin_route(application: FastAPI, prefix: str) -> None:
    """Add :func:`store_admin_settings` at ``{prefix}/admin``, outside the API router.

    The API router checks API keys before any of its routes run, answering 401; this
    route checks them itself instead, so it can answer like a path that does not exist.
    It is added as a plain route, which :func:`_as_if_missing` can tell from the others.
    """
    application.add_api_route(
        f"{prefix}/admin",
        store_admin_settings,
        methods=ALL_METHODS,
        response_model=Account,
        include_in_schema=False,
    )
