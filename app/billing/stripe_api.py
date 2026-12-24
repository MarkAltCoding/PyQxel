"""Everything PyQxel asks of Stripe: its catalog, Checkout and the customer portal, usage
reports, and the events Stripe sends back.

PyQxel bills at cost. A user pays for their nightly refreshes with prepaid credit, bought
on a Stripe Checkout page in any amount from $5 to $500. A top-up may save its card, and
then more credit is bought on it automatically whenever the credit runs low
(:func:`run_auto_top_ups`, called hourly). Usage subscriptions, which Stripe bills
weekly, monthly, or yearly for what the refreshes cost in that period, are no longer
started, but one started before still works. Users
pay Stripe's fees on their own payments too (:mod:`app.billing.fees`), so none costs
PyQxel's owner anything. The
ledger of credit and usage is PyQxel's own (:mod:`app.db.billing`); Stripe takes the
payments and, for subscriptions, adds up the usage PyQxel reports to its meter
(:data:`METER_EVENT`), billed at one ten-thousandth of a cent per micro, so a dollar of
refreshes is a dollar billed.

The catalog (two products, the meter, a price per interval, and the customer portal's
settings) is made once per Stripe account by ``python -m app.jobs.billing setup``, and
found again here by fixed IDs and lookup keys.

Sales tax and VAT are Stripe Tax's: once the account's tax settings are active
(:func:`collects_tax`), Checkout asks for a billing address and adds the tax due there on
top of the price, in the places where PyQxel is registered to collect it, which are set in
Stripe's Dashboard. The tax is never credit, and Stripe's fees on it are the user's
(:mod:`app.billing.fees`).

Webhook events are applied by :func:`handle_event`, idempotently, since Stripe may send
one more than once: credit for a paid top-up, the subscription's state, a refunded or
disputed top-up taken back out of the credit, and an early fraud warning on a top-up
refunded before it can become a dispute.
"""

import logging
from dataclasses import dataclass
import math
import time
from datetime import datetime, timezone
from decimal import Decimal
from functools import cache
from typing import Any

import httpx2
import stripe
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.billing import fees
from app.db import billing
from app.db.tables import BillingAccountRecord, BillingEntryRecord
from app.models.billing import (
    CLOSED_COUNTRIES,
    DEFAULT_TOP_UP_CENTS,
    DISPUTE_FEE_CENTS,
    MAX_TOP_UP_CENTS,
    MIN_TOP_UP_CENTS,
    BillingInterval,
)

logger = logging.getLogger(__name__)

CREDIT_PRODUCT: str = "pyqxel_credit"
"""The product a top-up buys, by its fixed ID."""
USAGE_PRODUCT: str = "pyqxel_refresh_usage"
"""The product a usage subscription bills, by its fixed ID."""
METER_EVENT: str = "pyqxel_refresh_usage"
"""The meter event each refresh's cost is reported as, in micros."""
PRICE_KEYS: dict[BillingInterval, str] = {
    "week": "pyqxel_usage_week",
    "month": "pyqxel_usage_month",
    "year": "pyqxel_usage_year",
}
"""Each interval's metered price, by lookup key."""
CENTS_PER_MICRO: Decimal = Decimal("0.0001")
"""What one reported micro (a millionth of a dollar) is billed, in cents."""
TAX_CODE: str = "txcd_10103000"
"""Stripe's product tax code for what PyQxel sells, credit and usage alike: Software as a
Service (SaaS), Personal Use, from Stripe's list of tax codes. Credit is taxed when it is
bought, as a prepayment for the same service."""
EXCLUSIVE: Any = "exclusive"
"""Tax is added on top of each price, so a price stays what the refreshes cost."""
TAX_CHECK_SECONDS: float = 3600
"""How long the answer to whether Stripe Tax is on is kept before asking Stripe again."""
NOT_COLLECTING: str = "not_collecting"
"""The reason Stripe gives for no tax where PyQxel is not registered to collect it."""
SAVE_CARD_KEY: str = "pyqxel_save_card"
"""The metadata a top-up's Checkout Session carries when its card is to be saved."""

AUTO_TOP_UP_KEY: str = "pyqxel_auto_top_up"
"""The metadata marking a PaymentIntent as an automatic top-up, naming its user."""

TAX_CENTS_KEY: str = "pyqxel_tax_cents"
"""The metadata on an automatic top-up holding the tax in it, in cents."""

TAX_REGISTERED_KEY: str = "pyqxel_tax_registered"
"""The metadata on an automatic top-up saying its tax was collected where PyQxel is
registered, so Stripe Tax kept its fee."""

TAX_CALCULATION_KEY: str = "pyqxel_tax_calculation"

PORTAL_TAG: str = "pyqxel"
"""The metadata key that marks the customer portal configuration PyQxel made."""

TOP_UP_FLOW: str = "pyqxel-top-up-kqmvxtrw"
"""The label Stripe's Dashboard groups top-up Checkout Sessions under."""

DOLLARS_ONLY: Any = {"enabled": False}
"""Checkout charges in dollars, never converting to the card's currency, which would add
Stripe's 1% conversion fee."""

FEE_LINE: str = "Stripe's processing fees on this bill, passed on at cost"
"""The description of the fee line added to each subscription bill."""

EXCLUDED: Any = fees.EXCLUDED_METHODS
"""Payment methods Checkout leaves out, so the fee passed on matches the fee paid."""

NOT_MANAGED: Any = {"enabled": False}
"""PyQxel sells as itself, not through Stripe's Managed Payments, in which Stripe is the
merchant of record and handles sales tax for a further fee: billing is at cost, and
Managed Payments, on by default for new accounts, would add to every payment."""

EVENTS: tuple[str, ...] = (
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed",
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "invoice.created",
    "invoice.paid",
    "invoice.payment_failed",
    "charge.refunded",
    "charge.dispute.created",
    "charge.dispute.closed",
    "radar.early_fraud_warning.created",
)
"""The events the webhook endpoint subscribes to: the ones :func:`handle_event` acts on."""


class BillingNotConfiguredError(RuntimeError):
    """``STRIPE_SECRET_KEY`` is unset, so this server does not bill."""


class BillingCatalogError(RuntimeError):
    """The Stripe account lacks the catalog that ``python -m app.jobs.billing setup`` makes."""


def billing_enabled() -> bool:
    """Whether this server bills for the nightly refresh."""
    return get_settings().stripe_secret_key is not None


@cache
def client() -> stripe.StripeClient:
    """The Stripe client, on the same HTTP library as the rest of the app.

    Raises:
        BillingNotConfiguredError: If ``STRIPE_SECRET_KEY`` is unset.
    """
    key = get_settings().stripe_secret_key
    if key is None:
        raise BillingNotConfiguredError("STRIPE_SECRET_KEY is unset.")
    return stripe.StripeClient(
        key.get_secret_value(),
        http_client=stripe.HTTPXClient(_lib=httpx2),
        max_network_retries=2,
    )


# --- The catalog ---------------------------------------------------------------------


async def _product(product_id: str, name: str, description: str) -> None:
    """Make product ``product_id`` unless it exists, and give it PyQxel's tax code."""
    try:
        product = await client().v1.products.retrieve_async(product_id)
    except stripe.InvalidRequestError:
        await client().v1.products.create_async(
            {"id": product_id, "name": name, "description": description, "tax_code": TAX_CODE}
        )
        return
    if _id(product.to_dict().get("tax_code")) is None:
        await client().v1.products.update_async(product_id, {"tax_code": TAX_CODE})


async def _meter() -> str:
    """The ID of the usage meter, made if it does not exist."""
    meters = await client().v1.billing.meters.list_async({"status": "active", "limit": 100})
    for meter in meters.data:
        if meter.event_name == METER_EVENT:
            return meter.id
    made = await client().v1.billing.meters.create_async(
        {
            "display_name": "PyQxel nightly refresh usage (millionths of a dollar)",
            "event_name": METER_EVENT,
            "default_aggregation": {"formula": "sum"},
            "customer_mapping": {"type": "by_id", "event_payload_key": "stripe_customer_id"},
            "value_settings": {"event_payload_key": "value"},
        }
    )
    return made.id


async def setup_catalog(public_url: str | None) -> dict[str, str]:
    """Make whatever of PyQxel's catalog the Stripe account lacks; return what it holds.

    Safe to run again: each piece is found by its fixed ID, event name, lookup key, or tag.
    """
    await _product(
        CREDIT_PRODUCT,
        "PyQxel credit",
        "Prepaid credit that pays for your nightly screener refreshes at cost.",
    )
    await _product(
        USAGE_PRODUCT,
        "PyQxel nightly refresh usage",
        "What your nightly screener refreshes cost PyQxel to compute, billed at cost.",
    )
    meter = await _meter()
    held = {"credit product": CREDIT_PRODUCT, "usage product": USAGE_PRODUCT, "meter": meter}
    existing = await client().v1.prices.list_async(
        {"lookup_keys": list(PRICE_KEYS.values()), "active": True, "limit": 10}
    )
    found = {price.lookup_key: price.id for price in existing.data}
    for price in existing.data:
        if price.tax_behavior in (None, "unspecified"):
            # Stripe lets a price's tax behavior be set once, if it never was.
            await client().v1.prices.update_async(price.id, {"tax_behavior": EXCLUSIVE})
    for interval, key in PRICE_KEYS.items():
        if key not in found:
            price = await client().v1.prices.create_async(
                {
                    "currency": "usd",
                    "product": USAGE_PRODUCT,
                    "lookup_key": key,
                    "unit_amount_decimal": CENTS_PER_MICRO,
                    "tax_behavior": EXCLUSIVE,
                    "recurring": {"interval": interval, "usage_type": "metered", "meter": meter},
                    "nickname": f"Usage, billed each {interval}",
                }
            )
            found[key] = price.id
        held[f"{interval} price"] = found[key]
    held["portal"] = await _portal(public_url)
    return held


async def _portal(public_url: str | None) -> str:
    """The ID of the customer portal configuration PyQxel uses, made if missing."""
    configurations = await client().v1.billing_portal.configurations.list_async(
        {"active": True, "limit": 100}
    )
    for configuration in configurations.data:
        if _metadata(configuration).get(PORTAL_TAG):
            return configuration.id
    params: Any = {
        "name": "PyQxel",
        "metadata": {PORTAL_TAG: "1"},
        "features": {
            "invoice_history": {"enabled": True},
            "payment_method_update": {"enabled": True},
            # Canceling at the period's end lets Stripe bill the usage up to then.
            "subscription_cancel": {"enabled": True, "mode": "at_period_end"},
        },
        "business_profile": {"headline": "Pay for your nightly screener refresh, at cost."},
    }
    if public_url:
        params["business_profile"]["privacy_policy_url"] = f"{public_url}/privacy"
        params["business_profile"]["terms_of_service_url"] = f"{public_url}/terms"
        params["default_return_url"] = f"{public_url}/settings#billing"
    made = await client().v1.billing_portal.configurations.create_async(params)
    return made.id


def _metadata(resource: Any) -> dict[str, str]:
    """A Stripe resource's metadata as a plain dictionary."""
    metadata = getattr(resource, "metadata", None)
    return {} if metadata is None else dict(metadata.to_dict())


@cache
def _cached() -> dict[str, str]:
    """IDs found in the catalog, kept for the process's life."""
    return {}


async def _portal_configuration() -> str | None:
    """PyQxel's customer portal configuration, or ``None`` for the account's default."""
    if PORTAL_TAG not in _cached():
        configurations = await client().v1.billing_portal.configurations.list_async(
            {"active": True, "limit": 100}
        )
        for configuration in configurations.data:
            if _metadata(configuration).get(PORTAL_TAG):
                _cached()[PORTAL_TAG] = configuration.id
    return _cached().get(PORTAL_TAG)


# --- Tax -----------------------------------------------------------------------------


@cache
def _tax_checked() -> dict[str, tuple[float, bool]]:
    """When Stripe was last asked whether its tax settings are active, and its answer."""
    return {}


async def collects_tax() -> bool:
    """Whether Stripe Tax is set up on the account (its tax settings are active), so
    Checkout should collect tax. Asked at most once an hour; a key not allowed to read
    the settings, or Stripe not answering, counts as no, so payments still work.

    Stripe Tax collects only where a registration is added in the Dashboard, so this being
    true does not by itself charge tax anywhere."""
    checked = _tax_checked().get("tax")
    if checked is not None and time.monotonic() - checked[0] < TAX_CHECK_SECONDS:
        return checked[1]
    try:
        settings = await client().v1.tax.settings.retrieve_async()
        active = settings.status == "active"
    except stripe.StripeError as exc:
        logger.warning("Stripe Tax's settings could not be read; tax is off: %s", exc)
        active = False
    _tax_checked()["tax"] = (time.monotonic(), active)
    return active


async def _tax_params() -> Any:
    """What a Checkout Session needs to collect tax, or nothing while Stripe Tax is off.

    The billing address is asked for every time and saved to the customer, since US tax
    needs a full address."""
    if not await collects_tax():
        return {}
    return {
        "automatic_tax": {"enabled": True},
        "billing_address_collection": "required",
        "customer_update": {"address": "auto"},
    }


def _tax_of(document: Any) -> tuple[int, bool]:
    """The tax on a Checkout Session's line items or an invoice, in cents, and whether any
    of it is in a place where PyQxel collects tax, where Stripe Tax keeps its fee."""
    taxes = document.get("total_taxes")
    if taxes is None:
        items = (document.get("line_items") or {}).get("data") or []
        taxes = [tax for item in items for tax in item.get("taxes") or []]
    cents = sum(int(tax.get("amount") or 0) for tax in taxes)
    registered = any(tax.get("taxability_reason") != NOT_COLLECTING for tax in taxes)
    return cents, registered


async def _top_up_tax(checkout_id: str) -> tuple[int, int]:
    """A top-up's whole payment and the tax in it, in cents, from its Checkout Session, or
    for an automatic top-up (``checkout_id`` is then its PaymentIntent) from the tax it
    recorded there."""
    if checkout_id.startswith("pi_"):
        try:
            intent = (await client().v1.payment_intents.retrieve_async(checkout_id)).to_dict()
        except stripe.StripeError as exc:
            logger.warning("Automatic top-up %s could not be read: %s", checkout_id, exc)
            return 0, 0
        metadata = intent.get("metadata") or {}
        return int(intent.get("amount") or 0), int(metadata.get(TAX_CENTS_KEY) or 0)
    try:
        checkout = (await client().v1.checkout.sessions.retrieve_async(checkout_id)).to_dict()
    except stripe.StripeError as exc:
        logger.warning("Checkout Session %s could not be read: %s", checkout_id, exc)
        return 0, 0
    tax = int((checkout.get("total_details") or {}).get("amount_tax") or 0)
    return int(checkout.get("amount_total") or 0), tax


def _without_tax(cents: int, total: int, tax: int) -> int:
    """The share of ``cents`` refunded from a payment of ``total`` that was not tax, in
    micros: Stripe splits a refund between price and tax in proportion."""
    if total <= 0 or tax <= 0:
        return cents * billing.MICROS_PER_CENT
    return cents * billing.MICROS_PER_CENT * (total - tax) // total


# --- Customers and Checkout ----------------------------------------------------------


async def account_of(session: AsyncSession, user_id: str, email: str) -> BillingAccountRecord:
    """``user_id``'s billing account, made with a new Stripe customer the first time."""
    account = await billing.get_account(session, user_id)
    if account is not None:
        return account
    customer = await client().v1.customers.create_async(
        {"email": email, "metadata": {"pyqxel_user_id": user_id}},
        # One customer per user, however many first payments are started at once.
        {"idempotency_key": f"pyqxel-customer-{user_id}"},
    )
    return await billing.create_account(session, user_id, customer.id)


async def top_up_link(
    account: BillingAccountRecord, cents: int, return_url: str, save_card: bool = False
) -> str:
    """A Checkout page that buys ``cents`` of credit, charging Stripe's fee on top so the
    user, not PyQxel, pays it (:func:`app.billing.fees.checkout_cents`). With
    ``save_card``, the card is kept for automatic top-ups of the same amount, which
    start once it has paid (:func:`_checkout_paid`)."""
    charged = fees.checkout_cents(cents)
    message = (
        f"${cents / 100:,.2f} goes to your PyQxel credit; the other "
        f"${(charged - cents) / 100:,.2f} is Stripe's processing fee, which PyQxel passes on "
        "at cost. A card issued outside the US costs Stripe 1.5% more, which is taken from "
        "the credit. Payments from the EU and the UK are not accepted."
    )
    tax = await _tax_params()
    if tax:
        message += (
            " Sales tax or VAT, where PyQxel collects it, is added for your billing address; "
            "Stripe's card fee on the tax, and Stripe Tax's 0.5% of the payment, come out of "
            "the credit."
        )
    params: Any = {
        "mode": "payment",
        "customer": account.stripe_customer_id,
        "line_items": [
            {
                "quantity": 1,
                "price_data": {
                    "currency": "usd",
                    "product": CREDIT_PRODUCT,
                    "unit_amount": charged,
                    "tax_behavior": EXCLUSIVE,
                },
            }
        ],
        "custom_text": {"submit": {"message": message}},
        "excluded_payment_method_types": EXCLUDED,
        "adaptive_pricing": DOLLARS_ONLY,
        "success_url": f"{return_url}?billing=paid#billing",
        "cancel_url": f"{return_url}#billing",
        # Held, then taken once the webhook sees where it came from (_checkout_paid).
        "payment_intent_data": {
            "capture_method": "manual",
            **({"setup_future_usage": "off_session"} if save_card else {}),
        },
        "integration_identifier": TOP_UP_FLOW,
        "managed_payments": NOT_MANAGED,
        **tax,
    }
    if save_card:
        params["metadata"] = {SAVE_CARD_KEY: "1"}
        message += (
            " Your card is saved, and this amount is bought again on it whenever your credit "
            "runs low; turn that off in Settings at any time."
        )
        params["custom_text"]["submit"]["message"] = message
    checkout = await client().v1.checkout.sessions.create_async(params)
    return _url(checkout.url)


async def portal_link(account: BillingAccountRecord, return_url: str) -> str:
    """A customer portal page where the user changes their card, sees invoices, or
    cancels their subscription."""
    params: Any = {
        "customer": account.stripe_customer_id,
        "return_url": f"{return_url}#billing",
    }
    configuration = await _portal_configuration()
    if configuration is not None:
        params["configuration"] = configuration
    portal = await client().v1.billing_portal.sessions.create_async(params)
    return portal.url


def _url(url: str | None) -> str:
    """A Checkout Session's URL, which a hosted session always has."""
    if url is None:
        raise BillingCatalogError("Stripe returned a Checkout Session without a URL.")
    return url


async def cancel_subscription(account: BillingAccountRecord) -> None:
    """End ``account``'s subscription at the end of its period, as when the account is
    deleted: no usage is added after, and its last bill is made like any other, as a draft
    that gets its fee line (:func:`_invoice_created`), where ending it now would bill at
    once, leaving no time to add it. A subscription Stripe already ended is left as it is."""
    if account.subscription_id is None:
        return
    try:
        await client().v1.subscriptions.update_async(
            account.subscription_id, {"cancel_at_period_end": True}
        )
    except stripe.InvalidRequestError as exc:
        logger.info("Subscription %s was not canceled: %s", account.subscription_id, exc)


async def _refundable(
    session: AsyncSession, account: BillingAccountRecord
) -> list[tuple[BillingEntryRecord, int]]:
    """``account``'s top-ups, latest first, each with the credit it added that no refund or
    dispute has taken back yet, in whole cents."""
    top_ups = await session.scalars(
        select(BillingEntryRecord)
        .where(
            BillingEntryRecord.user_id == account.user_id,
            BillingEntryRecord.kind == billing.TOP_UP,
        )
        .order_by(BillingEntryRecord.created_at.desc())
    )
    found: list[tuple[BillingEntryRecord, int]] = []
    for top_up in list(top_ups):
        if top_up.payment_intent is None:
            continue
        returned = await _taken_back(session, top_up.payment_intent, billing.REFUND)
        returned += await _taken_back(session, top_up.payment_intent, billing.DISPUTE)
        found.append((top_up, (top_up.credit_micros - returned) // billing.MICROS_PER_CENT))
    return found


async def _with_tax(top_up: BillingEntryRecord, credit: int) -> int:
    """What refunding ``credit`` cents of ``top_up``'s credit returns to the card: the
    credit and the tax paid on it, as Stripe splits a refund, but never Stripe's fee."""
    total, tax = (0, 0) if top_up.stripe_ref is None else await _top_up_tax(top_up.stripe_ref)
    if tax > 0:
        return min(math.ceil(credit * total / (total - tax)), total)
    return credit


async def refund_unused_credit(session: AsyncSession, account: BillingAccountRecord) -> int:
    """Refund the credit ``account`` has left to the cards that paid for it, latest
    top-up first, as when the account is deleted; return the cents refunded. A whole cent
    or more is refunded; what is less, or a refund Stripe refuses, is logged and kept."""
    cents_left = account.credit_micros // billing.MICROS_PER_CENT
    refunded = 0
    for top_up, refundable in await _refundable(session, account):
        credit = min(cents_left, refundable)
        if credit <= 0 or top_up.payment_intent is None:
            continue
        amount = await _with_tax(top_up, credit)
        try:
            await client().v1.refunds.create_async(
                {
                    "payment_intent": top_up.payment_intent,
                    "amount": amount,
                    "reason": "requested_by_customer",
                },
                {"idempotency_key": f"pyqxel-close-{top_up.id}-{amount}"},
            )
        except stripe.StripeError as exc:
            logger.warning("Top-up %s was not refunded: %s", top_up.payment_intent, exc)
            continue
        cents_left -= credit
        refunded += amount
    return refunded


@dataclass(frozen=True)
class CreditRefund:
    """One top-up's share of a refund of unused credit."""

    payment_intent: str
    credit_cents: int
    """The credit it returns, taken out of the account's credit."""
    amount_cents: int
    """What the card gets back: the credit and any tax paid on it, never Stripe's fee."""
    refunded: bool
    """Whether Stripe made it; false in a dry run, or when Stripe refused it."""
    error: str | None = None


async def refund_credit(
    session: AsyncSession, account: BillingAccountRecord, apply: bool
) -> list[CreditRefund]:
    """Refund the credit ``account`` has left, as its owner asked, to the cards that paid
    for it, latest top-up first, and take each refund out of the credit as it is made, so
    no one keeps both; Stripe's refund event then finds nothing more to take. Automatic
    top-ups are turned off first, so the next hour does not buy the credit back. Only the
    credit and the tax on it are returned, as the refund policy says: Stripe keeps its fee
    on every payment, refunded or not. Without ``apply``, nothing changes and the refunds
    it would make are returned."""
    if apply and account.auto_top_up:
        await billing.set_auto_top_up(
            session,
            account,
            enabled=False,
            below_cents=(account.auto_top_up_below_micros or 0) // billing.MICROS_PER_CENT,
            amount_cents=account.auto_top_up_cents or DEFAULT_TOP_UP_CENTS,
        )
    cents_left = account.credit_micros // billing.MICROS_PER_CENT
    made: list[CreditRefund] = []
    for top_up, refundable in await _refundable(session, account):
        credit = min(cents_left, refundable)
        if credit <= 0 or top_up.payment_intent is None:
            continue
        amount = await _with_tax(top_up, credit)
        earlier = await _taken_back(session, top_up.payment_intent, billing.REFUND)
        if not apply:
            made.append(CreditRefund(top_up.payment_intent, credit, amount, refunded=False))
            cents_left -= credit
            continue
        try:
            refund = await client().v1.refunds.create_async(
                {
                    "payment_intent": top_up.payment_intent,
                    "amount": amount,
                    "reason": "requested_by_customer",
                },
                # The same refund asked for twice (a command run again) is made once.
                {"idempotency_key": f"pyqxel-refund-{top_up.id}-{account.credit_micros}"},
            )
        except stripe.StripeError as exc:
            logger.warning("Top-up %s was not refunded: %s", top_up.payment_intent, exc)
            made.append(
                CreditRefund(top_up.payment_intent, credit, amount, refunded=False, error=str(exc))
            )
            continue
        await billing.take_back_credit(
            session,
            top_up.payment_intent,
            earlier + credit * billing.MICROS_PER_CENT,
            kind=billing.REFUND,
            stripe_ref=f"refund-{refund.id}",
            in_all=True,  # Stripe's event for this refund may have been applied already.
        )
        made.append(CreditRefund(top_up.payment_intent, credit, amount, refunded=True))
        cents_left -= credit
    return made


# --- Automatic top-ups ---------------------------------------------------------------


AUTH_NEEDED: str = (
    "Your bank asked to confirm the payment, which an automatic top-up cannot do. Buy "
    "credit by hand with “Top up automatically” checked to confirm the card again."
)


async def run_auto_top_ups(session: AsyncSession) -> int:
    """Settle automatic top-ups still processing, then make every one due
    (:func:`app.db.billing.due_auto_top_ups`); return how many added credit. Called hourly
    by the service, so a top-up Stripe could not be asked for is tried again next hour."""
    added = 0
    for account in await billing.pending_auto_top_ups(session):
        pending = account.auto_top_up_pending or ""
        try:
            intent = (
                await client().v1.payment_intents.retrieve_async(
                    pending, {"expand": ["latest_charge"]}
                )
            ).to_dict()
        except stripe.StripeError as exc:
            logger.warning("Automatic top-up %s could not be read: %s", pending, exc)
            continue
        added += await _settle_auto_top_up(session, account, intent)
    due = await billing.due_auto_top_ups(session, datetime.now(timezone.utc))
    for user_id in [account.user_id for account in due]:
        now_due = await billing.still_due(session, user_id, datetime.now(timezone.utc))
        if now_due is not None:
            added += await auto_top_up(session, now_due)
    return added


async def auto_top_up(session: AsyncSession, account: BillingAccountRecord) -> int:
    """Buy ``account``'s chosen amount of credit on its saved card, with Stripe's fee on
    top and any tax Stripe Tax finds due at the saved billing address; return 1 when the
    credit was added. A declined card, or one whose bank asks the cardholder to confirm,
    turns automatic top-ups off with the reason, shown in Settings."""
    cents = account.auto_top_up_cents or DEFAULT_TOP_UP_CENTS
    charged = fees.checkout_cents(cents)
    now = datetime.now(timezone.utc)
    metadata: dict[str, str] = {AUTO_TOP_UP_KEY: account.user_id}
    tax = 0
    try:
        if await collects_tax():
            calculation = (
                await client().v1.tax.calculations.create_async(
                    {
                        "currency": "usd",
                        "customer": account.stripe_customer_id,
                        "line_items": [
                            {
                                "amount": charged,
                                "reference": "credit",
                                "product": CREDIT_PRODUCT,
                                "tax_behavior": EXCLUSIVE,
                            }
                        ],
                    }
                )
            ).to_dict()
            tax = int(calculation.get("tax_amount_exclusive") or 0)
            breakdown = calculation.get("tax_breakdown") or []
            registered = any(
                part.get("taxability_reason") != NOT_COLLECTING and int(part.get("amount") or 0) > 0
                for part in breakdown
            )
            metadata[TAX_CENTS_KEY] = str(tax)
            metadata[TAX_REGISTERED_KEY] = "1" if registered else "0"
            metadata[TAX_CALCULATION_KEY] = str(calculation.get("id"))
        intent = (
            await client().v1.payment_intents.create_async(
                {
                    "amount": charged + tax,
                    "currency": "usd",
                    "customer": account.stripe_customer_id,
                    "payment_method": account.payment_method_id or "",
                    "off_session": True,
                    "confirm": True,
                    "description": f"PyQxel credit, ${cents / 100:,.2f}, topped up automatically",
                    "metadata": metadata,
                    "expand": ["latest_charge"],
                },
                # Two hourly calls at once make one payment: the key is the same within an
                # hour, and top-ups are at least AUTO_TOP_UP_GAP_HOURS apart.
                {"idempotency_key": f"pyqxel-auto-{account.user_id}-{now:%Y%m%d%H}"},
            )
        ).to_dict()
    except stripe.CardError as exc:
        reason = (
            AUTH_NEEDED
            if exc.code == "authentication_required"
            else (f"The card was declined ({exc.user_message or exc.code or 'no reason given'}).")
        )
        logger.info("User %s's automatic top-up failed: %s", account.user_id, exc.code)
        await billing.auto_top_up_tried(session, account, error=reason[:255])
        return 0
    except stripe.StripeError as exc:
        logger.warning("User %s's automatic top-up was not made: %s", account.user_id, exc)
        return 0
    return await _settle_auto_top_up(session, account, intent)


async def _settle_auto_top_up(
    session: AsyncSession, account: BillingAccountRecord, intent: dict[str, Any]
) -> int:
    """Credit an automatic top-up that succeeded, keep one still processing pending, and
    record one that needs the cardholder or failed; return 1 when credit was added."""
    status = intent.get("status")
    payment_intent = str(intent.get("id"))
    if status == "processing":
        await billing.auto_top_up_tried(session, account, pending=payment_intent)
        return 0
    if status != "succeeded":
        if status in ("requires_action", "requires_confirmation", "requires_payment_method"):
            try:
                await client().v1.payment_intents.cancel_async(payment_intent)
            except stripe.StripeError as exc:
                logger.info("Automatic top-up %s was not canceled: %s", payment_intent, exc)
        reason = AUTH_NEEDED if status == "requires_action" else "The card was declined."
        await billing.auto_top_up_tried(session, account, error=reason)
        return 0
    metadata = intent.get("metadata") or {}
    paid = int(intent.get("amount") or 0)
    tax = int(metadata.get(TAX_CENTS_KEY) or 0)
    # Read first: a payment seen before rolls the session back, which expires the account.
    user_id = account.user_id
    added = await billing.add_credit(
        session,
        account,
        fees.credit_micros(paid) - tax * billing.MICROS_PER_CENT,
        stripe_ref=payment_intent,
        payment_intent=payment_intent,
    )
    await billing.auto_top_up_tried(session, account)
    if added:
        logger.info("User %s's credit was topped up automatically: $%.2f.", user_id, paid / 100)
    # Each fee is charged once, by its own reference, so the same payment seen again
    # charges any fee a failure partway through left out, and none twice.
    charge = intent.get("latest_charge")
    charge = charge if isinstance(charge, dict) else {}
    if int(charge.get("amount_refunded") or 0) > 0:
        # Refunded before this hour's call saw it succeed, when there was no credit to take.
        await _refunded(
            session, {**charge, "payment_intent": payment_intent}, f"refunded-{payment_intent}"
        )
    if not fees.is_domestic(_card_country(charge.get("payment_method_details"))):
        await billing.charge_usage(
            session,
            user_id,
            fees.international_micros(paid),
            None,
            kind=billing.FEE,
            stripe_ref=f"abroad-{payment_intent}",
        )
    if metadata.get(TAX_REGISTERED_KEY) == "1":
        await billing.charge_usage(
            session,
            user_id,
            fees.tax_fee_micros(paid),
            None,
            kind=billing.FEE,
            stripe_ref=f"tax-{payment_intent}",
        )
    if metadata.get(TAX_CALCULATION_KEY):
        # Recorded so Stripe Tax's reports include it, as Checkout does by itself.
        try:
            await client().v1.tax.transactions.create_from_calculation_async(
                {"calculation": metadata[TAX_CALCULATION_KEY], "reference": payment_intent},
                {"idempotency_key": f"pyqxel-tax-{payment_intent}"},
            )
        except stripe.StripeError as exc:
            logger.warning("The tax on %s was not recorded: %s", payment_intent, exc)
    return 1 if added else 0


async def forget_card(session: AsyncSession, account: BillingAccountRecord) -> None:
    """Remove ``account``'s saved card from Stripe and from PyQxel, which turns automatic
    top-ups off. A card Stripe no longer has is forgotten all the same."""
    if account.payment_method_id is not None:
        try:
            await client().v1.payment_methods.detach_async(account.payment_method_id)
        except stripe.InvalidRequestError as exc:
            logger.info("Card %s was not detached: %s", account.payment_method_id, exc)
    await billing.forget_card(session, account)


# --- Usage reports -------------------------------------------------------------------


async def report_usage(session: AsyncSession) -> int:
    """Report to Stripe's meter the usage that subscriptions bill and Stripe has not been
    told of; return how many entries were reported.

    Each is sent with its entry's ID as the event's identifier, so Stripe counts an entry
    reported twice (if marking it failed) once. One that fails is left for the next try:
    the service calls this every hour.
    """
    reported = 0
    for entry, customer in await billing.unreported_usage(session):
        try:
            await client().v1.billing.meter_events.create_async(
                {
                    "event_name": METER_EVENT,
                    "identifier": entry.id,
                    "payload": {
                        "stripe_customer_id": customer,
                        "value": str(entry.subscription_micros),
                    },
                }
            )
        except stripe.InvalidRequestError as exc:
            if "identifier" not in str(exc).lower():
                logger.warning("Usage entry %s was not reported: %s", entry.id, exc)
                continue
            # Stripe already has this entry's event.
        except stripe.StripeError as exc:
            logger.warning("Stripe could not be told of usage entry %s: %s", entry.id, exc)
            break
        await billing.mark_reported(session, entry.id, datetime.now(timezone.utc))
        reported += 1
    return reported


# --- Webhook events ------------------------------------------------------------------


def verify_event(payload: bytes, signature: str) -> stripe.Event:
    """The event Stripe sent, once its signature proves Stripe sent it.

    Raises:
        BillingNotConfiguredError: If ``STRIPE_WEBHOOK_SECRET`` is unset.
        stripe.SignatureVerificationError: If the signature does not match.
        ValueError: If the payload is not an event.
    """
    secret = get_settings().stripe_webhook_secret
    if secret is None:
        raise BillingNotConfiguredError("STRIPE_WEBHOOK_SECRET is unset.")
    return client().construct_event(payload, signature, secret.get_secret_value())


def _id(value: Any) -> str | None:
    """The ID of an object Stripe gave as an ID or expanded."""
    if value is None or isinstance(value, str):
        return value
    return str(value.get("id")) if isinstance(value, dict) else None


def _time(value: Any) -> datetime | None:
    """A Stripe timestamp as a time."""
    return None if value is None else datetime.fromtimestamp(int(value), timezone.utc)


async def handle_event(session: AsyncSession, event: stripe.Event) -> None:
    """Apply one verified webhook event to PyQxel's records. Events PyQxel does not act on,
    or that name a customer it does not know, change nothing."""
    kind = event.type
    data = event.data.object.to_dict()
    if kind in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        await _checkout_paid(session, data, event.id)
    elif kind == "checkout.session.async_payment_failed":
        logger.info("Checkout Session %s: the payment failed.", data.get("id"))
    elif kind.startswith("customer.subscription."):
        await _subscription_changed(session, data, ended=kind.endswith(".deleted"))
    elif kind == "invoice.created":
        await _invoice_created(data)
    elif kind == "invoice.paid":
        logger.info("Invoice %s for %s was paid.", data.get("id"), data.get("customer"))
    elif kind == "invoice.payment_failed":
        # The subscription's own update event carries the state this changes (past_due,
        # then active again), so the failure is only logged.
        logger.info("Invoice %s for %s was not paid.", data.get("id"), data.get("customer"))
    elif kind == "charge.refunded":
        await _refunded(session, data, event.id)
    elif kind == "charge.dispute.created":
        await _disputed(session, data)
    elif kind == "charge.dispute.closed":
        await _dispute_closed(session, data)
    elif kind == "radar.early_fraud_warning.created":
        await _fraud_warning(session, data)


async def _checkout_paid(session: AsyncSession, checkout: Any, event_id: str) -> None:
    """Add a paid top-up's credit, or turn away a payment from where PyQxel does not sell
    (:func:`_closed_country`).

    A top-up's card is only held when Checkout completes (``capture_method: manual``), and
    taken here once the payment's billing address and card are known to be from where
    PyQxel sells; one from elsewhere is released, which costs nothing, as a refund would
    not. A subscription's Checkout is checked the same way; its own
    ``customer.subscription.created`` event records it."""
    if checkout.get("mode") == "subscription":
        await _subscription_checkout(session, checkout)
        return
    if checkout.get("mode") != "payment":
        return
    customer = _id(checkout.get("customer"))
    account = None if customer is None else await billing.account_for_customer(session, customer)
    if account is None:
        logger.warning("Checkout Session %s names no PyQxel customer.", checkout.get("id"))
        return
    payment_intent = _id(checkout.get("payment_intent"))
    if payment_intent is None:
        return
    # A failure here reaches Stripe as an error, so it sends the event again.
    intent = (
        await client().v1.payment_intents.retrieve_async(
            payment_intent, {"expand": ["latest_charge"]}
        )
    ).to_dict()
    charge = intent.get("latest_charge")
    charge = charge if isinstance(charge, dict) else {}
    card_country = _card_country(charge.get("payment_method_details"))
    if intent.get("status") == "requires_capture":
        closed = _closed_country(
            _address_country(checkout.get("customer_details")),
            _address_country(charge.get("billing_details")),
            card_country,
        )
        if closed is not None:
            await client().v1.payment_intents.cancel_async(payment_intent)
            await billing.close_account(session, account, closed)
            logger.info("User %s's top-up from %s was turned away.", account.user_id, closed)
            return
        await client().v1.payment_intents.capture_async(
            payment_intent, options={"idempotency_key": f"pyqxel-capture-{payment_intent}"}
        )
    elif intent.get("status") != "succeeded":
        return  # Still processing, or released.
    cents = int(checkout.get("amount_total") or 0)
    tax = int((checkout.get("total_details") or {}).get("amount_tax") or 0)
    # Read first: a checkout seen before rolls the session back, which expires the account.
    user_id = account.user_id
    added = await billing.add_credit(
        session,
        account,
        # The user paid Stripe's fee on top, and any tax goes to the tax authority; what is
        # left is their credit.
        fees.credit_micros(cents) - tax * billing.MICROS_PER_CENT,
        stripe_ref=str(checkout.get("id")),
        payment_intent=payment_intent,
    )
    if added:
        logger.info("User %s paid $%.2f for credit.", user_id, cents / 100)
        method = _id(intent.get("payment_method"))
        # Saved only the first time: the same event seen again after the card was removed
        # must not bring it back.
        if (checkout.get("metadata") or {}).get(SAVE_CARD_KEY) == "1" and method is not None:
            details = charge.get("payment_method_details")
            await billing.save_card(
                session, account, method, _card_label(details), _credit_cents(cents, tax)
            )
    if int(charge.get("amount_refunded") or 0) > 0:
        # Stripe sends events in any order: a refund reported before this payment found no
        # credit to take back, so it is taken now.
        await _refunded(session, {**charge, "payment_intent": payment_intent}, event_id)
    # Each fee is charged once, by its own reference, so the same event seen again
    # charges any fee a failure partway through left out, and none twice.
    if not fees.is_domestic(card_country):
        # Stripe's checkout priced the credit for a US card before the card was known.
        await billing.charge_usage(
            session,
            user_id,
            fees.international_micros(cents),
            None,
            kind=billing.FEE,
            stripe_ref=f"abroad-{checkout.get('id')}",
        )
    if (checkout.get("automatic_tax") or {}).get("enabled") and await _registered_checkout(
        str(checkout.get("id"))
    ):
        await billing.charge_usage(
            session,
            user_id,
            fees.tax_fee_micros(cents),
            None,
            kind=billing.FEE,
            stripe_ref=f"tax-{checkout.get('id')}",
        )


async def _subscription_checkout(session: AsyncSession, checkout: Any) -> None:
    """End at once a subscription just started from where PyQxel does not sell. It has
    billed nothing yet, since usage is billed at the end of each period."""
    customer = _id(checkout.get("customer"))
    subscription_id = _id(checkout.get("subscription"))
    account = None if customer is None else await billing.account_for_customer(session, customer)
    if account is None or subscription_id is None:
        return
    subscription = (
        await client().v1.subscriptions.retrieve_async(
            subscription_id, {"expand": ["default_payment_method"]}
        )
    ).to_dict()
    method = subscription.get("default_payment_method")
    method = method if isinstance(method, dict) else {}
    closed = _closed_country(
        _address_country(checkout.get("customer_details")),
        _address_country(method.get("billing_details")),
        _card_country(method),
    )
    if closed is None:
        return
    await client().v1.subscriptions.cancel_async(subscription_id)
    await billing.close_account(session, account, closed)
    logger.info("User %s's subscription from %s was turned away.", account.user_id, closed)


def _address_country(details: Any) -> str | None:
    """The country of the address in a Checkout Session's customer details or a payment's
    billing details, or ``None`` when none was given."""
    if not isinstance(details, dict):
        return None
    country = (details.get("address") or {}).get("country")
    return str(country) if country else None


def _closed_country(*countries: str | None) -> str | None:
    """The first of a payment's countries (its billing address, its card's) where PyQxel
    does not take payments (:data:`app.models.billing.CLOSED_COUNTRIES`), or ``None``.
    Every one is checked, since the EU and UK place a sale by any of them."""
    return next((country for country in countries if country in CLOSED_COUNTRIES), None)


async def _registered_checkout(checkout_id: str) -> bool:
    """Whether a paid Checkout Session was taxed where PyQxel collects tax, so Stripe Tax
    kept its fee; one that cannot be read counts as taxed, so it costs PyQxel nothing."""
    try:
        checkout = await client().v1.checkout.sessions.retrieve_async(
            checkout_id, {"expand": ["line_items.data.taxes"]}
        )
    except stripe.StripeError as exc:
        logger.warning("Checkout Session %s's tax could not be read: %s", checkout_id, exc)
        return True
    return _tax_of(checkout.to_dict())[1]


def _card_label(payment_method: Any) -> str | None:
    """A payment method's card in words, such as ``Visa ending in 4242``."""
    if not isinstance(payment_method, dict):
        return None
    card = payment_method.get("card") or {}
    brand = str(card.get("brand") or "card").replace("_", " ")
    brand = {"amex": "American Express", "mastercard": "Mastercard", "visa": "Visa"}.get(
        brand, brand.title()
    )
    return f"{brand} ending in {card['last4']}" if card.get("last4") else brand


def _credit_cents(paid_cents: int, tax_cents: int) -> int:
    """The credit a top-up of ``paid_cents`` asked for, before Stripe's fee and the tax:
    what automatic top-ups buy again."""
    asked = fees.credit_micros(paid_cents - tax_cents) // billing.MICROS_PER_CENT
    return min(max(asked, MIN_TOP_UP_CENTS), MAX_TOP_UP_CENTS)


def _card_country(payment_method: Any) -> str | None:
    """The country that issued a payment method's card, or ``None`` when it is not known."""
    if not isinstance(payment_method, dict):
        return None
    card = payment_method.get("card") or {}
    country = card.get("country")
    return str(country) if country else None


async def _invoice_created(invoice: Any) -> None:
    """Add Stripe's fees to a subscription bill while it is still a draft, so the user pays
    them on the bill itself, the last one included (:func:`app.billing.fees.invoice_fee_cents`).
    A card issued abroad, or one whose country cannot be read, pays the extra 1.5% too.
    Bills too small to charge, and ones already final, are left as they are."""
    if invoice.get("status") != "draft":
        return
    lines = (invoice.get("lines") or {}).get("data") or []
    if any(line.get("description") == FEE_LINE for line in lines):
        return
    parent = invoice.get("parent") or {}
    subscription_id = _id(
        (parent.get("subscription_details") or {}).get("subscription")
        or invoice.get("subscription")
    )
    if subscription_id is None:
        return
    country = None
    try:
        subscription = await client().v1.subscriptions.retrieve_async(
            subscription_id, {"expand": ["default_payment_method"]}
        )
        country = _card_country(subscription.to_dict().get("default_payment_method"))
    except stripe.StripeError as exc:
        logger.warning(
            "The card on %s could not be read; it pays the extra: %s", subscription_id, exc
        )
    due = int(invoice.get("amount_due") or 0)
    tax, registered = _tax_of(invoice) if invoice.get("total_taxes") else (0, False)
    untaxed = int(invoice.get("total_excluding_tax") or 0)
    fee = fees.invoice_fee_cents(
        due,
        fees.is_domestic(country),
        tax_rate=tax / untaxed if untaxed > 0 else 0.0,
        taxed=registered,
    )
    if fee <= 0:
        return
    await client().v1.invoice_items.create_async(
        {
            "customer": _id(invoice.get("customer")) or "",
            "invoice": str(invoice.get("id")),
            "amount": fee,
            "currency": "usd",
            "description": FEE_LINE,
            # Fees passed on are part of the price, taxed like the rest of the bill.
            "tax_code": TAX_CODE,
            "tax_behavior": EXCLUSIVE,
        },
        {"idempotency_key": f"pyqxel-fee-{invoice.get('id')}"},
    )


async def _subscription_changed(session: AsyncSession, subscription: Any, ended: bool) -> None:
    """Record a subscription's state, or that it ended.

    Stripe sends events in any order, and an old one again after a failure, so the state is
    read from Stripe rather than taken from the event: an update from before a subscription
    ended would otherwise bring it back, and refreshes would be billed to nothing."""
    customer = _id(subscription.get("customer"))
    account = None if customer is None else await billing.account_for_customer(session, customer)
    if account is None:
        return
    if not ended:
        # A failure here reaches Stripe as an error, so it sends the event again.
        try:
            current = await client().v1.subscriptions.retrieve_async(str(subscription.get("id")))
            subscription = current.to_dict()
        except stripe.InvalidRequestError as exc:
            logger.warning("Subscription %s is not at Stripe: %s", subscription.get("id"), exc)
        ended = subscription.get("status") in ("canceled", "incomplete_expired")
    if account.subscription_id not in (None, subscription.get("id")) and ended:
        return  # An older subscription ended; the user has started another since.
    if ended:
        await billing.set_subscription(
            session,
            account,
            subscription_id=None,
            status=None,
            interval=None,
            renews_at=None,
            cancels=False,
        )
        return
    items = (subscription.get("items") or {}).get("data") or []
    item = items[0] if items else {}
    recurring = (item.get("price") or {}).get("recurring") or {}
    await billing.set_subscription(
        session,
        account,
        subscription_id=subscription.get("id"),
        status=subscription.get("status"),
        interval=recurring.get("interval"),
        renews_at=_time(item.get("current_period_end") or subscription.get("current_period_end")),
        cancels=bool(subscription.get("cancel_at_period_end") or subscription.get("cancel_at")),
    )


async def _taken_back(session: AsyncSession, payment_intent: str, kind: str) -> int:
    """Micros already taken out of the credit for ``payment_intent``'s refunds or disputes."""
    entries = await session.scalars(
        select(BillingEntryRecord).where(
            BillingEntryRecord.payment_intent == payment_intent,
            BillingEntryRecord.kind == kind,
        )
    )
    return -sum(entry.credit_micros for entry in entries)


async def _refunded(session: AsyncSession, charge: Any, event_id: str) -> None:
    """Take a refunded top-up's money back out of the credit: what has been refunded in
    all, less its tax, which was never credit, less what earlier refunds took."""
    payment_intent = _id(charge.get("payment_intent"))
    if payment_intent is None:
        return
    top_up = await session.scalar(
        select(BillingEntryRecord).where(
            BillingEntryRecord.payment_intent == payment_intent,
            BillingEntryRecord.kind == billing.TOP_UP,
        )
    )
    if top_up is None:
        return  # A subscription bill's refund changes no credit.
    total, tax = (0, 0) if top_up.stripe_ref is None else await _top_up_tax(top_up.stripe_ref)
    refunded = _without_tax(int(charge.get("amount_refunded") or 0), total, tax)
    await billing.take_back_credit(
        session, payment_intent, refunded, kind=billing.REFUND, stripe_ref=event_id, in_all=True
    )


async def _disputed(session: AsyncSession, dispute: Any) -> None:
    """Charge a dispute to the account whose payment was disputed: the money the bank took
    back (out of a top-up's credit, or, for a subscription bill, owed like usage), and
    Stripe's dispute fee, which Stripe keeps whatever the outcome.

    An inquiry (a ``warning_`` status) is the bank asking a question, and a ``prevented``
    dispute never became one: no money was taken back and there is no fee, so nothing is
    charged unless the bank goes on to dispute the payment. A refund made to settle either
    takes its credit by its own event."""
    status = str(dispute.get("status"))
    if status.startswith("warning_") or status == "prevented":
        return
    payment_intent = _id(dispute.get("payment_intent"))
    dispute_id = str(dispute.get("id"))
    micros = int(dispute.get("amount") or 0) * billing.MICROS_PER_CENT
    account = None if payment_intent is None else await _account_of_payment(session, payment_intent)
    topped_up = account is not None
    if account is None:
        account = await _account_of_charge(session, _id(dispute.get("charge")))
    if account is None:
        logger.warning("Dispute %s names no PyQxel customer.", dispute_id)
        return
    # Read first: a dispute seen before rolls the session back, which expires the account.
    user_id = account.user_id
    if topped_up and payment_intent is not None:
        await billing.take_back_credit(
            session, payment_intent, micros, kind=billing.DISPUTE, stripe_ref=dispute_id
        )
    else:
        await billing.charge_usage(
            session, user_id, micros, None, kind=billing.DISPUTE, stripe_ref=dispute_id
        )
    await billing.charge_usage(
        session,
        user_id,
        DISPUTE_FEE_CENTS * billing.MICROS_PER_CENT,
        None,
        kind=billing.FEE,
        stripe_ref=f"dispute-fee-{dispute_id}",
    )
    logger.warning("User %s disputed a payment (%s).", user_id, dispute.get("reason"))


async def _dispute_closed(session: AsyncSession, dispute: Any) -> None:
    """Give back what a dispute took once it is won, since the bank returned the money;
    Stripe keeps its dispute fee either way, so that stays charged.

    The dispute is charged first if it was not yet: it may have begun as an inquiry, or its
    opening event may still be on its way, which would then take the credit for good."""
    if dispute.get("status") in ("won", "lost"):
        await _disputed(session, dispute)
    if dispute.get("status") == "won":
        await billing.reverse_dispute(session, str(dispute.get("id")))


async def _account_of_payment(
    session: AsyncSession, payment_intent: str
) -> BillingAccountRecord | None:
    """The account whose top-up was paid with ``payment_intent``, if one was."""
    top_up = await session.scalar(
        select(BillingEntryRecord).where(
            BillingEntryRecord.payment_intent == payment_intent,
            BillingEntryRecord.kind == billing.TOP_UP,
        )
    )
    return None if top_up is None else await billing.get_account(session, top_up.user_id)


async def _account_of_charge(
    session: AsyncSession, charge_id: str | None
) -> BillingAccountRecord | None:
    """The account of the Stripe customer a charge was made to."""
    if charge_id is None:
        return None
    try:
        charge = await client().v1.charges.retrieve_async(charge_id)
    except stripe.StripeError as exc:
        logger.warning("Charge %s could not be read: %s", charge_id, exc)
        return None
    customer = _id(charge.to_dict().get("customer"))
    return None if customer is None else await billing.account_for_customer(session, customer)


async def _fraud_warning(session: AsyncSession, warning: Any) -> None:
    """Refund a top-up that a card network warns was likely fraud, before it becomes a
    dispute and its fee; the refund's own event takes the credit back."""
    payment_intent = _id(warning.get("payment_intent"))
    if payment_intent is None or warning.get("actionable") is False:
        return
    top_up = await session.scalar(
        select(BillingEntryRecord).where(
            BillingEntryRecord.payment_intent == payment_intent,
            BillingEntryRecord.kind == billing.TOP_UP,
        )
    )
    if top_up is None:
        return
    try:
        await client().v1.refunds.create_async(
            {"payment_intent": payment_intent, "reason": "fraudulent"},
            {"idempotency_key": f"pyqxel-efw-{warning.get('id')}"},
        )
        logger.warning("Top-up %s was refunded on an early fraud warning.", payment_intent)
    except stripe.InvalidRequestError as exc:
        logger.info("Top-up %s was not refunded: %s", payment_intent, exc)
