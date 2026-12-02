"""Set up Stripe for billing, and report usage, from the command line::

    python -m app.jobs.billing setup
    python -m app.jobs.billing setup --webhook-url https://example.com/webhooks/stripe
    python -m app.jobs.billing report
    python -m app.jobs.billing refund someone@example.com          # what it would do
    python -m app.jobs.billing refund someone@example.com --yes    # do it

``setup`` makes whatever of PyQxel's catalog the Stripe account under ``STRIPE_SECRET_KEY``
lacks (see :func:`app.billing.stripe_api.setup_catalog`), and is safe to run again. Run it
once in test mode and once in live mode. With ``--webhook-url`` it also makes the webhook
endpoint, or brings an existing one's events up to date, and prints a new endpoint's
signing secret once: store it as ``STRIPE_WEBHOOK_SECRET``. For development, ``stripe
listen --forward-to localhost:8000/webhooks/stripe`` prints a secret to use instead.

``report`` sends Stripe the usage that subscriptions bill and it has not been told of,
which the service also does every hour.

``refund`` returns an account's unused credit to the cards that paid for it, as the refund
policy promises when someone asks: the credit and any tax on it, never Stripe's fee, which
Stripe keeps on every payment. Refunding a whole charge in Stripe's Dashboard instead
returns the fee too, out of the owner's balance. It turns the account's automatic top-ups
off, takes each refund out of the credit as it is made, and only prints what it would do
unless given ``--yes``.
"""

import argparse
import asyncio
from typing import Any

from app.billing.stripe_api import (
    EVENTS,
    billing_enabled,
    client,
    refund_credit,
    report_usage,
    setup_catalog,
)
from app.core.config import get_settings
from app.db import billing
from app.db.session import close_database, get_sessionmaker, init_db
from app.db.users import find_user_by_email


async def _webhook(url: str) -> None:
    """Make the webhook endpoint at ``url``, or update the events of the one there."""
    events: Any = list(EVENTS)
    endpoints = await client().v1.webhook_endpoints.list_async({"limit": 100})
    for endpoint in endpoints.data:
        if endpoint.url == url:
            await client().v1.webhook_endpoints.update_async(
                endpoint.id, {"enabled_events": events}
            )
            print(
                f"Webhook endpoint {endpoint.id} at {url} is up to date; its secret is unchanged."
            )
            return
    made = await client().v1.webhook_endpoints.create_async(
        {
            "url": url,
            "enabled_events": events,
            "description": "PyQxel: payments, subscriptions, refunds, and disputes",
        }
    )
    print(f"Made webhook endpoint {made.id} at {url}.")
    print(f"Its signing secret, shown only now; store it as STRIPE_WEBHOOK_SECRET: {made.secret}")


async def _setup(webhook_url: str | None) -> None:
    """Make the catalog, and the webhook endpoint if asked."""
    held = await setup_catalog(get_settings().public_url)
    for name, value in held.items():
        print(f"{name}: {value}")
    if webhook_url:
        await _webhook(webhook_url)


async def _report() -> None:
    """Report subscriptions' unreported usage."""
    await init_db()
    try:
        async with get_sessionmaker()() as session:
            print(f"Reported {await report_usage(session)} usage entries to Stripe.")
    finally:
        await close_database()


async def _refund(email: str, apply: bool) -> None:
    """Refund ``email``'s unused credit, or print what would be refunded."""
    if not billing_enabled():
        raise SystemExit("STRIPE_SECRET_KEY is unset: this server does not bill.")
    await init_db()
    try:
        async with get_sessionmaker()() as session:
            user = await find_user_by_email(session, email)
            if user is None:
                raise SystemExit("No account has that email.")
            account = await billing.get_account(session, user.id)
            if account is None:
                raise SystemExit("That account has never paid, so there is nothing to refund.")
            print(f"Credit left: ${account.credit_micros / billing.MICROS_PER_DOLLAR:,.2f}")
            made = await refund_credit(session, account, apply)
            left = account.credit_micros
    finally:
        await close_database()
    if not made:
        print("Nothing to refund: no whole cent of credit is left on a refundable payment.")
        return
    for refund in made:
        state = (
            "refunded"
            if refund.refunded
            else ("FAILED: " + refund.error if refund.error else "would refund")
        )
        print(
            f"{refund.payment_intent}: {state} ${refund.amount_cents / 100:,.2f} "
            f"(${refund.credit_cents / 100:,.2f} of credit)"
        )
    if apply:
        print(f"Credit now ${left / billing.MICROS_PER_DOLLAR:,.2f}; automatic top-ups are off.")
    else:
        print("Nothing changed; add --yes to refund it and turn automatic top-ups off.")


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description="Set up and run PyQxel's Stripe billing.")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup", help="Make the Stripe catalog billing needs.")
    setup.add_argument("--webhook-url", help="Also make the webhook endpoint at this URL.")
    commands.add_parser("report", help="Report subscriptions' usage to Stripe.")
    refund = commands.add_parser("refund", help="Refund an account's unused credit.")
    refund.add_argument("email", help="The account's email address.")
    refund.add_argument("--yes", action="store_true", help="Refund it, not only show it.")
    args = parser.parse_args()
    if args.command == "setup":
        asyncio.run(_setup(args.webhook_url))
    elif args.command == "refund":
        asyncio.run(_refund(args.email, args.yes))
    else:
        asyncio.run(_report())


if __name__ == "__main__":
    main()
