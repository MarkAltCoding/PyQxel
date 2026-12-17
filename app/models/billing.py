"""Schemas for paying for the nightly refresh: prepaid credit, bought by hand or topped up
automatically on a saved card, and the usage subscriptions older accounts may still have."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

BillingInterval = Literal["week", "month", "year"]
"""How often a usage subscription bills what the refreshes cost since the last bill."""

EntryKind = Literal["top_up", "usage", "fee", "refund", "dispute"]

MIN_TOP_UP_CENTS: int = 500
"""The smallest top-up: at $5, Stripe's fee of 30 cents plus 2.9% takes about 9%."""
MAX_TOP_UP_CENTS: int = 50_000
"""The largest top-up, $500: years of a full refresh, and a limit on what a stolen card
could put in."""
DEFAULT_TOP_UP_CENTS: int = 2_000
"""The top-up offered first, by hand and automatically: $20 of credit, whose Stripe fee is
$0.91 (4.6% of the credit), against $0.61 (6.1%) for $10 and $0.46 (9.2%) for $5, and which
lasts months at most refresh choices, so the fee is paid rarely."""

CARD_FEE_CENTS: int = 30
"""Stripe's fixed fee on each US card payment."""
CARD_FEE_RATE: float = 0.029
"""Stripe's share of each US card payment."""
BILLING_FEE_RATE: float = 0.007
"""Stripe Billing's share of each subscription bill, on top of the card fee."""
INTERNATIONAL_FEE_RATE: float = 0.015
"""What Stripe adds on a card issued outside the US."""
TAX_FEE_RATE: float = 0.005
"""Stripe Tax's share of each payment made where PyQxel is registered to collect tax."""
DISPUTE_FEE_CENTS: int = 1500
"""What Stripe charges, and keeps, when a cardholder disputes a payment with their bank."""
CLOSED_COUNTRIES: frozenset[str] = frozenset(
    # The European Union's 27 members, then Monaco, in France's VAT area, and the United
    # Kingdom with the Isle of Man, in its VAT area.
    "AT BE BG CY CZ DE DK EE ES FI FR GR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK "
    "MC GB IM".split()
)
"""Where PyQxel does not take payments: the European Union and the United Kingdom tax a
digital service sold to someone living there from the first sale, with no threshold for a
seller based abroad, and PyQxel is not registered for their VAT."""
MIN_CHARGE_CENTS: int = 50
"""The least Stripe charges a card; a smaller bill waits for the next one."""
MIN_TOP_UP_BELOW_CENTS: int = 100
"""The lowest credit an automatic top-up may wait for: $1, about a month of nightly
refreshes of every US stock."""
MAX_TOP_UP_BELOW_CENTS: int = 10_000
"""The highest: $100."""
DEFAULT_TOP_UP_BELOW_CENTS: int = 200
AUTO_TOP_UP_GAP_HOURS: int = 20
"""The least time between automatic top-ups, so a fault can never charge a card again and
again: a day's refreshes cost far less than the smallest top-up."""


class BillingEntry(BaseModel):
    """One change to the user's billing."""

    kind: EntryKind = Field(
        description="top_up: credit bought, less Stripe's fee; usage: one nightly refresh's "
        "cost; fee: a Stripe fee the payment's price did not include (a card from abroad, "
        "or a dispute), charged like usage; refund: a top-up's money returned, taken back "
        "out of the credit; dispute: a disputed payment taken back, or returned when the "
        "dispute is won."
    )
    credit_usd: float = Field(description="The change to the credit, in dollars.")
    subscription_usd: float = Field(
        description="A refresh's cost that the subscription bills, in dollars, since credit "
        "did not cover it."
    )
    created_at: datetime = Field(description="When it happened.")


class Subscription(BaseModel):
    """The user's usage subscription."""

    interval: BillingInterval = Field(description="How often Stripe bills the usage.")
    status: str = Field(
        description="Stripe's status: active, past_due (a payment failed and is being "
        "retried), unpaid, canceled, ..."
    )
    renews_at: datetime | None = Field(description="When the current period ends and is billed.")
    cancels: bool = Field(description="Whether it ends at the end of the current period.")


class AutoTopUp(BaseModel):
    """Credit bought automatically on a saved card when it runs low."""

    enabled: bool = Field(description="Whether credit is bought automatically.")
    card: str | None = Field(
        description="The card saved for it, such as 'Visa ending in 4242'; null when none is."
    )
    below_usd: float = Field(description="The credit below which a top-up is made, in dollars.")
    amount_usd: float = Field(
        description="The credit each top-up buys, in dollars; Stripe's fee is added on top."
    )
    last_at: datetime | None = Field(description="When the last automatic top-up was tried.")
    error: str | None = Field(
        description="Why the last one failed, which turned automatic top-ups off; null when "
        "none has failed since."
    )


class BillingStatus(BaseModel):
    """What the user pays for their nightly refresh, and how."""

    enabled: bool = Field(
        description="Whether this server bills for the nightly refresh; without billing it "
        "is free."
    )
    exempt: bool = Field(description="Whether this account's refreshes are never billed.")
    credit_usd: float = Field(
        description="Prepaid credit left, in dollars; below zero only when a disputed payment "
        "or a fee took more than was left, which the next top-up repays."
    )
    subscription: Subscription | None = Field(description="The usage subscription, if any.")
    can_refresh: bool = Field(
        description="Whether the next nightly refresh may run: the account is exempt, has a "
        "subscription Stripe is billing, or has credit that covers next_refresh_usd. Without "
        "a subscription, a refresh that still reaches the credit is stopped there."
    )
    next_refresh_usd: float = Field(
        description="What the next refresh is expected to cost: the most any of the last "
        "five cost, or half an hour of the job before one has run."
    )
    can_make_scheduled_picks: bool = Field(
        description="Whether scheduled picks may run: as can_refresh, for scheduled_picks_usd."
    )
    scheduled_picks_usd: float = Field(
        description="The most one run of scheduled picks is expected to cost the job, before "
        "what Anthropic charges the Anthropic key for Claude's work."
    )
    last_30_days_usd: float = Field(description="What refreshes cost in the last 30 days.")
    last_30_days_runs: int = Field(
        description="Refreshes in the last 30 days: those billed, or for an account that is "
        "never billed, those that finished."
    )
    entries: list[BillingEntry] = Field(description="The latest changes, newest first.")
    min_top_up_cents: int = Field(description="The smallest top-up, in cents.")
    max_top_up_cents: int = Field(description="The largest top-up, in cents.")
    card_fee_cents: int = Field(description="Stripe's fixed fee on each card payment, in cents.")
    card_fee_rate: float = Field(description="Stripe's share of each card payment (0.029 = 2.9%).")
    billing_fee_rate: float = Field(
        description="Stripe Billing's share of each subscription bill (0.007 = 0.7%), on top "
        "of the card fee."
    )
    international_fee_rate: float = Field(
        description="What Stripe adds on a card issued outside the US (0.015 = 1.5%), which "
        "only those cards pay."
    )
    dispute_fee_cents: int = Field(
        description="Stripe's fee when a payment is disputed with the bank, in cents, which "
        "the account that disputed it pays."
    )
    min_charge_cents: int = Field(
        description="The least Stripe charges a card, in cents; a smaller bill carries over."
    )
    auto_top_up: AutoTopUp | None = Field(
        default=None,
        description="Automatic top-ups: credit bought on a saved card when it runs low. "
        "Null on a server that does not bill.",
    )
    refund_requests: bool = Field(
        default=False,
        description="Whether a refund of the unused credit can be asked for from Settings "
        "(``POST /me/billing/refund-request``), which emails the server's owner.",
    )
    subscriptions_offered: bool = Field(
        default=False,
        description="Whether a new usage subscription may be started. False: automatic "
        "top-ups replaced them; an existing subscription still works until canceled.",
    )
    closed_country: str | None = Field(
        default=None,
        description="The country (ISO code, in the European Union or the United Kingdom) "
        "whose payment was turned away, since PyQxel does not collect VAT there; this "
        "account cannot buy credit or subscribe while it is set.",
    )


class TopUpRequest(BaseModel):
    """Credit to buy."""

    amount_cents: int = Field(
        ge=MIN_TOP_UP_CENTS,
        le=MAX_TOP_UP_CENTS,
        description="How much credit, in cents; the payment adds Stripe's fee to it.",
    )
    save_card: bool = Field(
        default=False,
        description="Save the card for automatic top-ups, and turn them on: this amount is "
        "bought again whenever the credit falls below $2, until changed or turned off.",
    )


class AutoTopUpRequest(BaseModel):
    """Automatic top-ups to turn on or off."""

    enabled: bool = Field(description="Whether to buy credit automatically on the saved card.")
    below_cents: int = Field(
        default=DEFAULT_TOP_UP_BELOW_CENTS,
        ge=MIN_TOP_UP_BELOW_CENTS,
        le=MAX_TOP_UP_BELOW_CENTS,
        description="The credit below which a top-up is made, in cents.",
    )
    amount_cents: int = Field(
        default=DEFAULT_TOP_UP_CENTS,
        ge=MIN_TOP_UP_CENTS,
        le=MAX_TOP_UP_CENTS,
        description="How much credit each top-up buys, in cents; Stripe's fee is added on top.",
    )


class SubscriptionRequest(BaseModel):
    """A usage subscription to start."""

    interval: BillingInterval = Field(description="How often Stripe bills the usage.")


class RefundRequestSent(BaseModel):
    """A refund request that reached the server's owner."""

    credit_usd: float = Field(description="The credit left that was asked for, in dollars.")


class CheckoutLink(BaseModel):
    """Where to send the browser to pay or manage billing on Stripe's own pages."""

    url: str = Field(description="A Stripe page; it returns to Settings when done.")
