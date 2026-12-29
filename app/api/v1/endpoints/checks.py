"""Checks on a list of Claude's Picks: a run's checks, its automatic-check switch, and the
keys automatic checks run on. The checks themselves run in :mod:`app.jobs.checks`."""

import logging
from datetime import date
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Response, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.checks import check_prompt, check_summary, settle_check, stream_check
from app.ai.claude import AIRateLimitError, AnalysisError, Written, anthropic_client
from app.ai.external import (
    PASTED_MODEL,
    ExternalResponseError,
    outside_effort,
    parse_response,
    pasted_model,
)
from app.ai.prompt_budget import fit_to_window
from app.api.auth import CurrentUser
from app.api.limits import one_import, one_stream
from app.api.v1.endpoints.research import ai_error, anthropic_key, check_ai_limits
from app.core.config import get_settings
from app.core.clock import market_today
from app.core.credentials import current_provider_keys
from app.core.security import CredentialsUnavailableError, encryption_available
from app.db.checks import (
    RunEndedError,
    active_runs,
    checks_of,
    delete_check,
    mark_seen,
    set_automatic,
    settings_of,
    store_keys,
    stored_keys,
)
from app.data.fetcher import DataFetchError
from app.db.checks import keep_check_prompt, kept_check_prompt, save_check
from app.db.picks import get_picks
from app.db.screener import universe_stocks, visible_universe
from app.db.session import get_session, get_sessionmaker
from app.models.checks import (
    AutomaticChecksSettings,
    AutomaticChecksStatus,
    CheckContext,
    CheckPromptExport,
    ClaudeCheckImport,
    ClaudeCheckReport,
    ClaudeCheckRequest,
    PicksCheck,
    PicksChecks,
)
from app.models.picks import PicksBenchmark, PicksResponse
from app.models.security_facts import ScreenerFacts
from app.stats.picks import screener_facts
from app.models.research import AnalysisDelta, AnalysisStreamError
from app.stats.check_state import check_offers, check_state, offered_symbols
from app.stats.picks_performance import ends_on, start_day

logger = logging.getLogger(__name__)

router = APIRouter()

Session = Annotated[AsyncSession, Depends(get_session)]


def _unavailable(exc: Exception) -> HTTPException:
    logger.warning("Checks could not be read or saved: %s", exc)
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The database is unavailable.")


def _no_list(picks_id: UUID) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"No picks with ID {picks_id}.")


@router.get(
    "/checks/keys",
    response_model=AutomaticChecksStatus,
    summary="The keys automatic checks on picks run on",
)
async def read_check_keys(session: Session, user: CurrentUser) -> AutomaticChecksStatus:
    """Say whether automatic checks have market data keys to run on (the nightly refresh's,
    scheduled picks', or ones stored for checks alone), whether this server can store
    keys, and how many lists have automatic checks on. Returns 503 when the database is
    unavailable."""
    try:
        keys = await stored_keys(session, user.id, decrypt=False)
        runs = await active_runs(session, user.id, market_today())
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc
    return AutomaticChecksStatus(available=encryption_available(), keys=keys.status(), runs=runs)


async def _checks(session: Session, user_id: str, picks_id: UUID) -> PicksChecks:
    """The run's checks and setting.

    Raises:
        HTTPException: 404 for unknown IDs and other accounts' picks.
        SQLAlchemyError: When the database cannot be read.
    """
    picks = await get_picks(session, user_id, picks_id)
    if picks is None:
        raise _no_list(picks_id)
    setting = await settings_of(session, user_id, picks_id)
    last = ends_on(picks)
    keys = await stored_keys(session, user_id, decrypt=False)
    return PicksChecks(
        picks_id=picks_id,
        automatic=setting is not None and setting.automatic,
        running=market_today() <= last,
        ends_on=last,
        checked_through=None if setting is None else setting.checked_through,
        last_checked_at=None if setting is None else setting.last_checked_at,
        last_notice=None if setting is None else setting.last_notice,
        available=encryption_available(),
        keys=keys.status(),
        checks=await checks_of(session, user_id, picks_id),
    )


@router.get(
    "/{picks_id}/checks",
    response_model=PicksChecks,
    summary="A stored list's checks and its automatic-check setting",
)
async def read_checks(picks_id: UUID, session: Session, user: CurrentUser) -> PicksChecks:
    """Return the list's checks, newest first (automatic ones only from evenings something
    was flagged), whether automatic checks are on, through which day they have read, and
    the keys they run on. Returns 404 for unknown IDs and other accounts' picks, and 503
    when the database is unavailable."""
    try:
        return await _checks(session, user.id, picks_id)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc


@router.put(
    "/{picks_id}/checks/automatic",
    response_model=PicksChecks,
    summary="Turn a list's automatic checks on or off",
)
async def switch_automatic_checks(
    picks_id: UUID,
    session: Session,
    user: CurrentUser,
    body: Annotated[AutomaticChecksSettings, Body()],
) -> PicksChecks:
    """Turn the list's automatic checks on or off while its holding period is running.
    Each trading evening they flag, with no AI, a stop-loss or profit target the day's
    prices reached and earnings, SEC filings, and news for its holdings, in the app and
    by email. They run on the market data keys already stored for the nightly refresh or
    scheduled picks; with none, and ``store_keys``, the request's market data keys are
    stored, encrypted (never the Anthropic key), and deleted once no list has checks on.
    With no keys at all, they read only keyless SEC filings. Turning the last one off
    deletes keys stored for checks alone.

    Returns 404 for unknown IDs and other accounts' picks, 409 when turning them on after
    the holding period ended, and 503 when the database is unavailable or keys must be
    stored and this server cannot store them.
    """
    try:
        picks = await get_picks(session, user.id, picks_id)
        if picks is None:
            raise _no_list(picks_id)
        today = market_today()
        if body.enabled and body.store_keys:
            stored = await stored_keys(session, user.id, decrypt=False)
            if not stored.providers:
                await store_keys(session, user.id, current_provider_keys())
        await set_automatic(session, user.id, picks_id, ends_on(picks), body.enabled, today)
        return await _checks(session, user.id, picks_id)
    except RunEndedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except CredentialsUnavailableError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "This server cannot store keys, so checks can read only SEC filings. Turn them on "
            "without storing keys.",
        ) from exc
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc


@router.post(
    "/{picks_id}/checks/{check_id}/seen",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Dismiss a check's notice on the list",
)
async def dismiss_check(
    picks_id: UUID, check_id: UUID, session: Session, user: CurrentUser
) -> Response:
    """Mark the check as seen, so its notice no longer shows on the list; it stays in the
    list's checks. Returns 404 for unknown checks and other accounts', and 503 when the
    database is unavailable."""
    try:
        found = await mark_seen(session, user.id, picks_id, check_id)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No check with ID {check_id}.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/{picks_id}/checks/{check_id}",
    response_model=PicksChecks,
    summary="Delete a check, with the Claude checks made after it",
)
async def remove_check(
    picks_id: UUID, check_id: UUID, session: Session, user: CurrentUser
) -> PicksChecks:
    """Delete the check from the list and return the list's checks left. Deleting a Claude
    check also deletes every Claude check made on the list after it, since each was based
    on the state that assumed its advice was followed; automatic checks give no advice, so
    they are kept. The state the next check starts from, the performance adjusted by
    checks, and the next list's handoff all read the checks left. Returns 404 for unknown
    checks and other accounts', and 503 when the database is unavailable."""
    try:
        deleted = await delete_check(session, user.id, picks_id, check_id)
        if deleted is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"No check with ID {check_id}.")
        return await _checks(session, user.id, picks_id)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc


CHECK_BENCHMARK: PicksBenchmark = "SPY"
"""The benchmark a check's state is scored against; it does not change the state."""


async def _running_list(session: AsyncSession, user_id: str, picks_id: UUID) -> PicksResponse:
    """The run, while its holding period is still going.

    Raises:
        HTTPException: 404 for unknown IDs and other accounts' picks, 409 once it ended.
        SQLAlchemyError: When the database cannot be read.
    """
    picks = await get_picks(session, user_id, picks_id)
    if picks is None:
        raise _no_list(picks_id)
    if market_today() > ends_on(picks):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This list’s holding period is over, so there is nothing to check.",
        )
    return picks


async def _figures(
    session: AsyncSession, picks: PicksResponse, symbols: list[str]
) -> tuple[list[ScreenerFacts], date]:
    """The holdings' company figures from the newer of the run's saved context and the
    latest screener universe, and the day they are from."""
    facts: dict[str, ScreenerFacts] = {
        c.symbol.upper(): c for c in picks.context.candidates if c.symbol.upper() in symbols
    }
    facts.update({s.symbol: screener_facts(s) for s in picks.securities if s.symbol in symbols})
    as_of = start_day(picks.generated_at)
    universe = await visible_universe(session)
    if universe is not None and universe.refreshed_at is not None:
        if universe.refreshed_at > picks.generated_at:
            fresh = await universe_stocks(session, universe, symbols)
            if fresh:
                facts.update({symbol: screener_facts(s) for symbol, s in fresh.items()})
                as_of = universe.prices_as_of or universe.refreshed_at.date()
    return [facts[symbol] for symbol in symbols if symbol in facts], as_of


async def check_context(
    session: AsyncSession, user_id: str, picks_id: UUID, request: ClaudeCheckRequest
) -> CheckContext:
    """Everything a Claude check of the run is written from: the state had the plan and
    every earlier check been followed, on fresh prices, the holdings' events since the list
    was made, what automatic checks flagged, and company figures; for the person's last
    check before their next list (``for_next_picks``), the list's own handoff note too.

    Raises:
        HTTPException: 404, 409 as :func:`_running_list`; 502 when nothing can be priced.
        SQLAlchemyError: When the database cannot be read.
    """
    from app.api.v1.endpoints.picks import _closes
    from app.jobs.checks import holding_events

    picks = await _running_list(session, user_id, picks_id)
    earlier = await checks_of(session, user_id, picks_id)
    today = market_today()
    try:
        # Fresh prices for what the money may go into, and for earlier checks' buys.
        extra = offered_symbols(picks) + [buy.symbol for check in earlier for buy in check.buys]
        closes, bars = await _closes([picks], CHECK_BENCHMARK, extra)
    except DataFetchError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    state = check_state(picks, closes, CHECK_BENCHMARK, today, bars, earlier)
    held = [h.symbol for h in state.holdings if h.status == "held"]
    funds = {p.symbol for p in picks.report.picks if p.kind == "etf"}
    events, notices = await holding_events(
        [symbol for symbol in held if symbol not in funds],
        start_day(picks.generated_at),
        picks.generated_at,
        today,
        state.ends_on,
    )
    offers = check_offers(picks, state, closes, today)
    figures, as_of = await _figures(
        session, picks, list(dict.fromkeys(held + [offer.symbol for offer in offers]))
    )
    return CheckContext(
        picks_id=picks_id,
        today=today,
        made_on=start_day(picks.generated_at),
        horizon=picks.context.horizon,
        horizon_weeks=picks.context.horizon_weeks,
        recurring=picks.context.profile.recurring,
        state=state,
        events=events,
        flagged=[flag for check in earlier if check.kind == "automatic" for flag in check.flags],
        figures=figures,
        figures_as_of=as_of,
        offers=offers,
        additional_context=(request.extra_context or "").strip() or None,
        for_next_picks=request.for_next_picks,
        list_handoff=(
            (picks.report.handoff or "").strip() or None if request.for_next_picks else None
        ),
        notices=notices,
    )


async def _fitted(context: CheckContext, outside: bool) -> tuple[CheckContext, int, bool]:
    """``context`` trimmed, if it must be, to fit what Claude reads at once: figures rows
    first, then the oldest events."""
    fitted = await fit_to_window(
        context,
        check_prompt,
        events="events",
        tables=("figures",),
        web_search=False,
        outside=outside,
        api_key=current_provider_keys().anthropic,
        kind="holdings",
    )
    return fitted.context, fitted.tokens, fitted.counted


async def _save(
    user_id: str, context: CheckContext, report: ClaudeCheckReport, model: str, effort: str
) -> PicksCheck:
    """Store the check (settled first) under the run."""
    report = settle_check(context, report)
    async with get_sessionmaker()() as session:
        return await save_check(
            session,
            user_id,
            str(context.picks_id),
            context.state.as_of or context.today,
            "claude",
            [],
            summary=check_summary(report),
            model=model,
            effort=effort,
            advice=report.advice,
            buys=report.buys,
            next_picks_note=report.next_picks_note,
        )


async def prepare_check(
    picks_id: UUID,
    session: Session,
    user: CurrentUser,
    request: Annotated[ClaudeCheckRequest, Body()] = ClaudeCheckRequest(),
) -> tuple[str, SecretStr, CheckContext]:
    """The user, Anthropic key, and fitted context of a check made in the app, refusing
    it (403, 404, 409, 429, 502, 503) before any stream opens."""
    api_key = anthropic_key()
    await check_ai_limits(user)
    try:
        context = await check_context(session, user.id, picks_id, request)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc
    context, _, _ = await _fitted(context, outside=False)
    return user.id, api_key, context


@router.post(
    "/{picks_id}/checks/claude/stream",
    response_class=EventSourceResponse,
    dependencies=[Depends(one_stream)],
    summary="Stream a Claude check of a list as Server-Sent Events",
)
async def stream_claude_check(
    prepared: Annotated[tuple[str, SecretStr, CheckContext], Depends(prepare_check)],
) -> AsyncIterator[ServerSentEvent]:
    """Have Claude check the list now: for each holding still held, given what the person
    would hold had they followed the list's plan and every earlier check, it reads the
    holdings' news, filings, and earnings against what would prove each pick wrong, and
    advises keep, trim, or sell, a trim or sale for the next open, its money held as cash.
    The body is a :class:`ClaudeCheckRequest`.

    Written with, and billed to, your own Anthropic key, within your AI limits. Sends
    ``context`` (the :class:`CheckContext`), ``thinking`` and ``report`` fragments,
    ``fallback``, then ``result`` (the stored :class:`PicksCheck`) or ``error``.

    Returns 403 without an Anthropic key, 404 for unknown lists, 409 once the holding
    period ended, 429 beyond your AI limits, 502 when nothing can be priced, and 503 when
    the database is unavailable, before the stream opens.
    """
    user_id, api_key, context = prepared
    settings = get_settings()
    yield ServerSentEvent(event="context", data=context)
    try:
        async with anthropic_client(api_key) as client:
            async for item in stream_check(context, client=client):
                if isinstance(item, Written):
                    try:
                        saved = await _save(
                            user_id, context, item.output, item.model, settings.anthropic_effort
                        )
                    except SQLAlchemyError as exc:
                        raise AnalysisError("The check could not be saved.") from exc
                    yield ServerSentEvent(event="result", data=saved)
                elif isinstance(item, AnalysisDelta):
                    yield ServerSentEvent(event=item.channel, data=item)
                else:
                    yield ServerSentEvent(event="fallback", data=item)
    except AnalysisError as exc:
        error = ai_error(exc)
        yield ServerSentEvent(
            event="error",
            data=AnalysisStreamError(
                status=error.status_code,
                detail=str(error.detail),
                retry_after=exc.retry_after if isinstance(exc, AIRateLimitError) else None,
            ),
        )


@router.post(
    "/{picks_id}/checks/claude/prompt",
    response_model=CheckPromptExport,
    summary="A Claude check's prompt, to paste into Claude outside the app",
)
async def export_check_prompt(
    picks_id: UUID,
    session: Session,
    user: CurrentUser,
    request: Annotated[ClaudeCheckRequest, Body()] = ClaudeCheckRequest(),
) -> CheckPromptExport:
    """Return exactly what a Claude check of the list would send Claude, from the same
    state, fresh prices, and events. No Anthropic key is needed and nothing counts against
    your AI limits. Paste ``prompt`` into Claude, then send its answer to
    ``/{picks_id}/checks/claude/import`` with the ``prompt_id`` returned here: what the
    prompt was made from is kept on the server for it.

    Returns 404, 409, 502, and 503 as the stream does.
    """
    try:
        context = await check_context(session, user.id, picks_id, request)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc
    context, tokens, counted = await _fitted(context, outside=True)
    prompt_id: UUID | None = None
    try:
        prompt_id = await keep_check_prompt(session, user.id, context)
    except SQLAlchemyError as exc:
        # The prompt is still good: its answer comes back with the context instead.
        logger.warning("A check's prompt could not be kept: %s", type(exc).__name__)
    return CheckPromptExport(
        prompt_id=prompt_id,
        prompt=check_prompt(context),
        prompt_tokens=tokens,
        tokens_counted=counted,
        filename=f"pyqxel-picks-check-{context.today.isoformat()}-prompt.md",
        context=context,
    )


@router.post(
    "/{picks_id}/checks/claude/import",
    dependencies=[Depends(one_import)],
    response_model=PicksCheck,
    summary="Save a Claude check written outside the app",
)
async def import_claude_check(
    picks_id: UUID,
    session: Session,
    user: CurrentUser,
    body: Annotated[ClaudeCheckImport, Body()],
) -> PicksCheck:
    """Check Claude's answer to an exported check prompt, settle it as a check made in the
    app is (advice only on holdings still held, one each), and store it under the list,
    with the model Claude named and the effort you used.

    The answer is settled against the data its prompt was made from: the one kept under
    ``prompt_id``, else the ``context`` sent, else the list's newest prompt.

    Returns 404 for unknown lists, a context from another list, or a prompt no longer
    kept, 409 once the holding
    period ended, 422 when the answer does not match the check's format, and 503 when
    the database is unavailable.
    """
    if body.context is not None and body.context.picks_id != picks_id:
        raise _no_list(picks_id)
    try:
        report = parse_response(body.response, ClaudeCheckReport)
    except ExternalResponseError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    try:
        await _running_list(session, user.id, picks_id)
        context = body.context
        if body.prompt_id is not None or context is None:
            context = await kept_check_prompt(session, user.id, picks_id, body.prompt_id) or context
        if context is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                "PyQxel no longer has the data this check’s prompt was made from. Get the "
                "prompt again, then paste the same answer.",
            )
        return await _save(
            user.id,
            context,
            report,
            pasted_model(report.written_by),
            outside_effort(body.effort_used, body.response) or PASTED_MODEL,
        )
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc
