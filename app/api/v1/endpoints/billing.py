"""Paying for the nightly refresh: prepaid credit, bought by hand or automatically on a
saved card, the usage subscriptions older accounts may have, and their history.

PyQxel charges each user, at cost, what their nightly screener refreshes cost it to
compute; using the website and app is free. Payments happen on Stripe's own pages: these
routes return a link to one, and Stripe's webhook (:mod:`app.api.webhooks`) records the
result.
"""

import html
import logging
import shlex
from datetime import datetime, timedelta, timezone
from typing import Annotated

import stripe
from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.api.sign_in_ways import PersonOnly
from app.api.mail import MailUnavailableError, deliver
from app.billing import stripe_api
from app.core.config import Settings, get_settings
from app.core.email import Email, email_sender
from app.core.rate_limit import RateLimitExceeded, check_rate_limit
from app.db import billing
from app.db.session import get_session
from app.db.tables import BillingAccountRecord, BillingEntryRecord
from app.models.billing import (
    DEFAULT_TOP_UP_BELOW_CENTS,
    DEFAULT_TOP_UP_CENTS,
    BILLING_FEE_RATE,
    DISPUTE_FEE_CENTS,
    INTERNATIONAL_FEE_RATE,
    CARD_FEE_CENTS,
    CARD_FEE_RATE,
    MAX_TOP_UP_CENTS,
    MIN_CHARGE_CENTS,
    MIN_TOP_UP_CENTS,
    AutoTopUp,
    AutoTopUpRequest,
    BillingEntry,
    BillingStatus,
    CheckoutLink,
    RefundRequestSent,
    Subscription,
    SubscriptionRequest,
    TopUpRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter()

Session = Annotated[AsyncSession, Depends(get_session)]

DEV_WEB_ORIGIN: str = "http://localhost:5173"


def _dollars(micros: int) -> float:
    """Micros as dollars."""
    return micros / billing.MICROS_PER_DOLLAR


def _entry(entry: BillingEntryRecord) -> BillingEntry:
    """A billing entry as the API shows it."""
    return BillingEntry.model_validate(
        {
            "kind": entry.kind,
            "credit_usd": _dollars(entry.credit_micros),
            "subscription_usd": _dollars(entry.subscription_micros),
            "created_at": entry.created_at,
        }
    )


def _subscription(account: BillingAccountRecord | None) -> Subscription | None:
    """``account``'s subscription as the API shows it."""
    if account is None or account.subscription_id is None or account.subscription_interval is None:
        return None
    return Subscription.model_validate(
        {
            "interval": account.subscription_interval,
            "status": account.subscription_status or "incomplete",
            "renews_at": account.subscription_renews_at,
            "cancels": account.subscription_cancels,
        }
    )


def _auto_top_up(account: BillingAccountRecord | None) -> AutoTopUp:
    """``account``'s automatic top-ups as the API shows them."""
    below = (
        account.auto_top_up_below_micros
        if account is not None and account.auto_top_up_below_micros is not None
        else DEFAULT_TOP_UP_BELOW_CENTS * billing.MICROS_PER_CENT
    )
    cents = (account.auto_top_up_cents if account else None) or DEFAULT_TOP_UP_CENTS
    return AutoTopUp(
        enabled=bool(account and account.auto_top_up and account.payment_method_id),
        card=(
            None
            if account is None or account.payment_method_id is None
            else account.card_label or "Saved card"
        ),
        below_usd=_dollars(below),
        amount_usd=cents / 100,
        last_at=None if account is None else account.auto_top_up_at,
        error=None if account is None else account.auto_top_up_error,
    )


def _return_url(origin: str | None) -> str:
    """The Settings page Stripe's pages send the browser back to: the site that asked, if
    the server allows it, else the public one."""
    settings = get_settings()
    if origin and origin.startswith("http") and origin in settings.cors_origins:
        base = origin
    else:
        base = settings.public_url or DEV_WEB_ORIGIN
    return f"{base.rstrip('/')}/settings"


def _unavailable(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail)


def _require_billing() -> None:
    """Raise 404 on a server that does not bill."""
    if not stripe_api.billing_enabled():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This server does not bill for anything.")


@router.get("", response_model=BillingStatus, summary="Your billing")
async def read_billing(user: CurrentUser, session: Session) -> BillingStatus:
    """Your prepaid credit, automatic top-ups, any usage subscription, what your nightly
    refreshes cost in the last 30 days, what the next is expected to cost and whether your
    credit covers it, and your latest billing history.

    Returns 503 when the database is unavailable.
    """
    try:
        account = await billing.get_account(session, user.id)
        since = datetime.now(timezone.utc) - timedelta(days=30)
        spent, runs = await billing.usage_since(session, user.id, since)
        if user.is_admin:
            # Never billed, so its refreshes are counted from the runs themselves.
            runs = await billing.refreshes_since(session, user.id, since)
        entries = await billing.recent_entries(session, user.id)
        expected = await billing.expected_run_micros(session, user.id)
    except SQLAlchemyError as exc:
        raise _unavailable("The database is unavailable.") from exc
    enabled = stripe_api.billing_enabled()
    exempt = user.is_admin
    picks_expected = billing.run_cost_micros(billing.PICKS_RUN_SECONDS)
    return BillingStatus(
        enabled=enabled,
        exempt=exempt,
        credit_usd=_dollars(account.credit_micros) if account else 0.0,
        subscription=_subscription(account),
        can_refresh=not enabled or exempt or billing.can_refresh(account, expected),
        next_refresh_usd=_dollars(expected),
        can_make_scheduled_picks=not enabled
        or exempt
        or billing.can_refresh(account, picks_expected),
        scheduled_picks_usd=_dollars(picks_expected),
        last_30_days_usd=_dollars(spent),
        last_30_days_runs=runs,
        entries=[_entry(entry) for entry in entries],
        min_top_up_cents=MIN_TOP_UP_CENTS,
        max_top_up_cents=MAX_TOP_UP_CENTS,
        card_fee_cents=CARD_FEE_CENTS,
        card_fee_rate=CARD_FEE_RATE,
        billing_fee_rate=BILLING_FEE_RATE,
        international_fee_rate=INTERNATIONAL_FEE_RATE,
        dispute_fee_cents=DISPUTE_FEE_CENTS,
        min_charge_cents=MIN_CHARGE_CENTS,
        closed_country=account.closed_country if account else None,
        auto_top_up=_auto_top_up(account) if enabled else None,
        refund_requests=enabled and _refund_inbox(get_settings()) is not None,
        subscriptions_offered=False,
    )


async def _account(session: AsyncSession, user: CurrentUser) -> BillingAccountRecord:
    """The user's billing account, with a Stripe customer made the first time.

    Raises:
        HTTPException: 403 when a payment of the account's came from the European Union or
            the United Kingdom, where PyQxel does not take payments.
    """
    account = await stripe_api.account_of(session, user.id, user.email)
    if account.closed_country is not None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "PyQxel cannot take payments from the European Union or the United Kingdom, "
            "since it is not registered to collect their VAT.",
        )
    return account


@router.post(
    "/top-up", response_model=CheckoutLink, summary="Buy credit", dependencies=[PersonOnly]
)
async def buy_credit(
    user: CurrentUser,
    session: Session,
    request: TopUpRequest,
    origin: Annotated[str | None, Header()] = None,
) -> CheckoutLink:
    """A Stripe Checkout page that buys ``amount_cents`` of credit, from $5 to $500, charging
    Stripe's fee on top so the credit is the amount asked for. The credit is added when
    Stripe reports the payment, usually within seconds. With ``save_card``, the card is
    saved and the same amount is bought on it automatically whenever the credit runs low.

    Returns 403 when an earlier payment came from the European Union or the United Kingdom,
    where PyQxel does not take payments, 404 when this server does not bill, 422 for an
    amount out of range, 502 when
    Stripe cannot be reached, and 503 when the database is unavailable.
    """
    _require_billing()
    try:
        account = await _account(session, user)
        url = await stripe_api.top_up_link(
            account, request.amount_cents, _return_url(origin), save_card=request.save_card
        )
    except SQLAlchemyError as exc:
        raise _unavailable("The database is unavailable.") from exc
    except (stripe.StripeError, stripe_api.BillingCatalogError) as exc:
        logger.warning("No top-up page for user %s: %s", user.id, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Stripe could not be reached.") from exc
    return CheckoutLink(url=url)


@router.post(
    "/subscription",
    response_model=CheckoutLink,
    summary="Start a usage subscription",
    dependencies=[PersonOnly],
)
async def subscribe(
    user: CurrentUser,
    session: Session,
    request: SubscriptionRequest,
    origin: Annotated[str | None, Header()] = None,
) -> CheckoutLink:
    """No longer starts a subscription: automatic top-ups replaced them. A subscription
    started before keeps working until it is canceled in the billing portal.

    Returns 404 when this server does not bill, and 409 otherwise, saying what to use
    instead.
    """
    _require_billing()
    raise HTTPException(
        status.HTTP_409_CONFLICT,
        "Usage subscriptions are no longer offered. Buy credit with “Top up automatically” "
        "checked instead: the same amount is bought again whenever your credit runs low.",
    )


@router.put(
    "/auto-top-up",
    response_model=AutoTopUp,
    summary="Change automatic top-ups",
    dependencies=[PersonOnly],
)
async def change_auto_top_up(
    user: CurrentUser, session: Session, request: AutoTopUpRequest
) -> AutoTopUp:
    """Turn automatic top-ups on or off, and set the credit below which one is made and
    how much each buys. Turning them on needs a card saved by an earlier top-up.

    Returns 404 when this server does not bill, 409 when turning them on with no card
    saved, and 503 when the database is unavailable.
    """
    _require_billing()
    try:
        account = await billing.get_account(session, user.id)
        if request.enabled and (account is None or account.payment_method_id is None):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Save a card first: buy credit with “Top up automatically” checked.",
            )
        if account is not None:
            await billing.set_auto_top_up(
                session,
                account,
                enabled=request.enabled,
                below_cents=request.below_cents,
                amount_cents=request.amount_cents,
            )
    except SQLAlchemyError as exc:
        raise _unavailable("The database is unavailable.") from exc
    return _auto_top_up(account)


@router.delete(
    "/card",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Forget the saved card",
    dependencies=[PersonOnly],
)
async def forget_card(user: CurrentUser, session: Session) -> None:
    """Remove the card saved for automatic top-ups, from Stripe too, which turns them off.

    Returns 404 when this server does not bill or no card is saved, 502 when Stripe cannot
    be reached, and 503 when the database is unavailable.
    """
    _require_billing()
    try:
        account = await billing.get_account(session, user.id)
        if account is None or account.payment_method_id is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No card is saved.")
        await stripe_api.forget_card(session, account)
    except SQLAlchemyError as exc:
        raise _unavailable("The database is unavailable.") from exc
    except stripe.StripeError as exc:
        logger.warning("The card of user %s was not forgotten: %s", user.id, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Stripe could not be reached.") from exc


@router.post(
    "/portal", response_model=CheckoutLink, summary="Manage your billing", dependencies=[PersonOnly]
)
async def manage_billing(
    user: CurrentUser,
    session: Session,
    origin: Annotated[str | None, Header()] = None,
) -> CheckoutLink:
    """A Stripe page where you change your card, see your invoices and receipts, or cancel
    your subscription.

    Returns 404 when this server does not bill or you have never paid, 502 when Stripe
    cannot be reached, and 503 when the database is unavailable.
    """
    _require_billing()
    try:
        account = await billing.get_account(session, user.id)
        if account is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "You have not paid for anything yet.")
        url = await stripe_api.portal_link(account, _return_url(origin))
    except SQLAlchemyError as exc:
        raise _unavailable("The database is unavailable.") from exc
    except stripe.StripeError as exc:
        logger.warning("No billing portal for user %s: %s", user.id, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Stripe could not be reached.") from exc
    return CheckoutLink(url=url)


REFUND_REQUESTS_PER_DAY: int = 1
"""Refund requests one account may send a day: one is all a refund needs, and the owner's
inbox is not to be flooded."""


def _refund_inbox(settings: Settings) -> str | None:
    """Where refund requests go, when this server can send them: the support inbox."""
    to = settings.refund_request_email
    return to if to and email_sender(settings) is not None else None


def _plain(text: str) -> str:
    """``text`` with any line break or other control character removed, for a header."""
    return "".join(character for character in text if character.isprintable())


def _refund_email(to: str, email: str, user_id: str, credit: float) -> Email:
    """The owner's notice of a refund request, with the commands that make the refund."""
    command = (
        'DATABASE_URL="$(gcloud secrets versions access latest --secret pyqxel-database-url)" '
        'STRIPE_SECRET_KEY="$(gcloud secrets versions access latest --secret '
        'pyqxel-stripe-secret-key)" '
        # Quoted for the shell: an address may hold characters a shell would run.
        f"venv/bin/python -m app.jobs.billing refund {shlex.quote(email)}"
    )
    text = (
        f"{email} asked for a refund of their unused PyQxel credit, ${credit:,.2f} now.\n\n"
        f"Account ID: {user_id}\n\n"
        "See what would be refunded (changes nothing):\n"
        f"{command}\n\n"
        "Then refund it, which also turns their automatic top-ups off:\n"
        f"{command} --yes\n\n"
        "It returns the credit and any tax on it, never Stripe's fee. Do not refund the whole "
        "charge in Stripe's Dashboard, which would return the fee out of your balance.\n"
    )
    page = "".join(f"<p>{html.escape(part)}</p>" for part in text.strip().split("\n\n"))
    return Email(
        to=to,
        subject=_plain(f"PyQxel refund request from {email}"),
        text=text,
        html=page,
    )


@router.post(
    "/refund-request",
    response_model=RefundRequestSent,
    summary="Ask for a refund of your credit",
    dependencies=[PersonOnly],
)
async def request_refund(user: CurrentUser, session: Session) -> RefundRequestSent:
    """Ask PyQxel's support inbox to refund your unused credit to the card that paid for it, by
    an email the server sends; nothing is typed. The refund is the credit left and any tax
    on it; Stripe keeps its fee on every payment. Once a day.

    Returns 404 when this server does not bill or takes no refund requests, 409 when you
    have no credit to refund, 429 when you asked already today, 502 when the email could
    not be sent, and 503 when the database is unavailable.
    """
    _require_billing()
    settings = get_settings()
    to = _refund_inbox(settings)
    sender = email_sender(settings)
    if to is None or sender is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "Refund requests are not set up on this server."
        )
    try:
        account = await billing.get_account(session, user.id)
    except SQLAlchemyError as exc:
        raise _unavailable("The database is unavailable.") from exc
    if account is None or account.credit_micros < billing.MICROS_PER_CENT:
        raise HTTPException(status.HTTP_409_CONFLICT, "You have no credit left to refund.")
    try:
        await check_rate_limit(
            f"refund-request:{user.id}",
            REFUND_REQUESTS_PER_DAY,
            window_seconds=86_400,
            shared=True,
        )
    except RateLimitExceeded as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Your refund request was sent already today; it is handled within a few days.",
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc
    credit = _dollars(account.credit_micros)
    try:
        await deliver(session, sender, _refund_email(to, user.email, user.id, credit), "refund")
    except MailUnavailableError as exc:
        logger.error("A refund request for user %s was not sent: %s", user.id, exc.detail)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "The request could not be sent; try again later."
        ) from exc
    except SQLAlchemyError as exc:
        raise _unavailable("The database is unavailable.") from exc
    logger.info("User %s asked for a refund of $%.2f.", user.id, credit)
    return RefundRequestSent(credit_usd=credit)
