"""Billing users at cost for their nightly refreshes: credit, subscriptions, Stripe's
events, usage reports, and which refreshes may run."""

import asyncio
import hashlib
import hmac
import json
import time
from collections.abc import Coroutine
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
import stripe
from sqlalchemy.exc import OperationalError
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.v1.endpoints import billing as billing_route
from app.billing import fees as stripe_fees
from app.billing import stripe_api
from app.core.config import get_settings
from app.db import billing
from app.db import nightly as nightly_storage
from app.db.session import get_sessionmaker
from app.db.tables import BillingAccountRecord, NightlyRefreshRecord
from app.db.users import User
from app.jobs import nightly as nightly_job
from app.main import app
from tests.conftest import make_user

client = TestClient(app)

WEBHOOK_SECRET = "whsec_test_secret"
CUSTOMER = "cus_test_1"
MICROS = billing.MICROS_PER_DOLLAR


class FakeStripe:
    """The Stripe calls billing makes on webhook events, recorded instead of sent."""

    def __init__(
        self,
        card_country: str | None,
        customer: str = CUSTOMER,
        sessions: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.items: list[dict[str, Any]] = []
        self.sessions = sessions or {}
        # Each subscription as Stripe holds it now, whatever an event says.
        self.subscriptions: dict[str, dict[str, Any]] = {}
        self.amount_refunded = 0
        # A top-up's card is held until billing captures or releases it.
        self.intent_status = "requires_capture"
        self.captured: list[str] = []
        self.released: list[str] = []
        self.ended: list[str] = []
        self.card_country = card_country
        self.customer = customer
        payment_method = None if card_country is None else {"card": {"country": card_country}}
        charge = {"customer": customer, "payment_method_details": payment_method}

        async def retrieve_subscription(subscription_id: str, params: Any = None) -> Any:
            held = self.subscriptions.get(subscription_id, {})
            found = {"default_payment_method": payment_method, **held}
            return SimpleNamespace(to_dict=lambda: found)

        async def create_item(params: dict[str, Any], options: dict[str, Any]) -> None:
            self.items.append(params)

        async def retrieve_intent(payment_intent: str, params: Any) -> Any:
            paid = {**charge, "amount_refunded": self.amount_refunded}
            intent = {"status": self.intent_status, "latest_charge": paid}
            return SimpleNamespace(to_dict=lambda: intent)

        async def capture_intent(payment_intent: str, options: Any = None) -> None:
            self.captured.append(payment_intent)
            self.intent_status = "succeeded"

        async def cancel_intent(payment_intent: str) -> None:
            self.released.append(payment_intent)
            self.intent_status = "canceled"

        async def cancel_subscription(subscription_id: str) -> None:
            self.ended.append(subscription_id)

        async def retrieve_charge(charge_id: str) -> Any:
            return SimpleNamespace(to_dict=lambda: charge)

        async def retrieve_session(session_id: str, params: Any = None) -> Any:
            found = self.sessions.get(session_id, {})
            return SimpleNamespace(to_dict=lambda: found)

        # Webhook signatures are checked as Stripe's own client checks them.
        self.construct_event = stripe.Webhook.construct_event
        self.v1 = SimpleNamespace(
            subscriptions=SimpleNamespace(
                retrieve_async=retrieve_subscription, cancel_async=cancel_subscription
            ),
            invoice_items=SimpleNamespace(create_async=create_item),
            payment_intents=SimpleNamespace(
                retrieve_async=retrieve_intent,
                capture_async=capture_intent,
                cancel_async=cancel_intent,
            ),
            charges=SimpleNamespace(retrieve_async=retrieve_charge),
            checkout=SimpleNamespace(sessions=SimpleNamespace(retrieve_async=retrieve_session)),
        )


@pytest.fixture
def billed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server that bills, whose Stripe calls reach a fake that says every card is from
    the US, unless a test makes its own."""
    monkeypatch.setattr(get_settings(), "stripe_secret_key", SecretStr("sk_test_unused"))
    monkeypatch.setattr(get_settings(), "stripe_webhook_secret", SecretStr(WEBHOOK_SECRET))
    stripe_api.client.cache_clear()
    us = FakeStripe("US")
    monkeypatch.setattr(stripe_api, "client", lambda: us)


def _run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


async def _account(user_id: str) -> BillingAccountRecord | None:
    async with get_sessionmaker()() as session:
        return await billing.get_account(session, user_id)


def _make_account(user: User, credit: int = 0, subscription: str | None = None) -> None:
    async def make() -> None:
        async with get_sessionmaker()() as session:
            account = await billing.create_account(session, user.id, CUSTOMER)
            account.credit_micros = credit
            if subscription:
                account.subscription_id = "sub_1"
                account.subscription_status = subscription
                account.subscription_interval = "month"
            await session.commit()

    _run(make())


def _charge(user: User, micros: int) -> billing.Charge | None:
    async def charge() -> billing.Charge | None:
        async with get_sessionmaker()() as session:
            return await billing.charge_usage(session, user.id, micros, "run-1")

    return _run(charge())


def _send(event_type: str, obj: dict[str, Any], event_id: str = "evt_1") -> int:
    """Post a webhook event signed as Stripe signs them; return the response's status."""
    payload = json.dumps(
        {
            "id": event_id,
            "object": "event",
            "type": event_type,
            "data": {"object": obj},
            "api_version": "2026-10-28.endive",
        }
    )
    stamp = int(time.time())
    signature = hmac.new(
        WEBHOOK_SECRET.encode(), f"{stamp}.{payload}".encode(), hashlib.sha256
    ).hexdigest()
    return client.post(
        "/webhooks/stripe",
        content=payload,
        headers={"Stripe-Signature": f"t={stamp},v1={signature}"},
    ).status_code


# --- Paying for a refresh ------------------------------------------------------------


def test_usage_is_paid_from_credit_first_then_the_subscription(user: User) -> None:
    _make_account(user, credit=30_000, subscription="active")

    charge = _charge(user, 100_000)

    assert charge == billing.Charge(from_credit=30_000, to_subscription=70_000)
    account = _run(_account(user.id))
    assert account is not None and account.credit_micros == 0


def test_without_a_subscription_usage_never_runs_the_credit_below_zero(user: User) -> None:
    _make_account(user, credit=30_000)

    assert _charge(user, 100_000) == billing.Charge(from_credit=30_000, to_subscription=0)
    account = _run(_account(user.id))
    assert account is not None and account.credit_micros == 0


def test_a_user_who_never_paid_is_charged_nothing(user: User) -> None:
    assert _charge(user, 100_000) is None


def test_credit_changes_start_from_the_balance_stored_not_one_read_earlier(user: User) -> None:
    """A top-up and a charge made at once, as a webhook and the nightly job can, both
    count: each change starts from the balance the database holds, not the one its
    session read before the other changed it."""
    _make_account(user, credit=5 * MICROS)

    async def at_once() -> None:
        sessionmaker = get_sessionmaker()
        async with sessionmaker() as paying, sessionmaker() as charging:
            account = await billing.get_account(paying, user.id)
            assert account is not None and account.credit_micros == 5 * MICROS
            stale = await billing.get_account(charging, user.id)
            assert stale is not None and stale.credit_micros == 5 * MICROS
            added = await billing.add_credit(
                paying, account, 2 * MICROS, stripe_ref="cs_race", payment_intent="pi_race"
            )
            assert added
            charge = await billing.charge_usage(charging, user.id, MICROS, "run-race")
            assert charge == billing.Charge(from_credit=MICROS, to_subscription=0)

    _run(at_once())
    account = _run(_account(user.id))
    assert account is not None and account.credit_micros == 6 * MICROS


def test_a_run_costs_its_share_of_the_jobs_time() -> None:
    # One vCPU and 1 GiB for an hour: 3,600 x ($0.000018 + $0.000002) = 7.2 cents.
    assert billing.run_cost_micros(3600) == 72_000


def test_cache_commands_cost_what_the_host_charges(monkeypatch: pytest.MonkeyPatch) -> None:
    # Free while the rate is 0, as on Upstash's free plan.
    assert billing.cache_cost_micros(1_000_000) == 0
    monkeypatch.setattr(get_settings(), "cache_100k_commands_usd", 0.2)
    # Pay as you go: 1,500 commands are 0.3 cents.
    assert billing.cache_cost_micros(1_500) == 3_000
    assert billing.cache_cost_micros(0) == 0


def test_the_job_clock_splits_each_moment_among_the_refreshes_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three refreshes start together; two finish after 10 seconds and the last after 70.
    The first 10 seconds are split three ways, and the last 60 are the last one's alone,
    so the job's whole 70 seconds are paid for."""
    now = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    clock = nightly_job.JobClock()
    short, other, long = clock.start(), clock.start(), clock.start()
    now[0] = 10.0
    first, second = clock.stop(short), clock.stop(other)
    now[0] = 70.0
    last = clock.stop(long)

    assert first == pytest.approx(10 / 3) and second == pytest.approx(10 / 3)
    assert last == pytest.approx(10 / 3 + 60)
    assert first + second + last == pytest.approx(70)


# --- Which refreshes may run ---------------------------------------------------------


def _paid_for(user: User) -> bool:
    async def check() -> bool:
        async with get_sessionmaker()() as session:
            return await billing.refresh_paid_for(session, user.id)

    return _run(check())


def test_without_billing_every_refresh_runs(user: User) -> None:
    assert _paid_for(user)


@pytest.mark.usefixtures("billed")
def test_with_billing_a_refresh_needs_credit_or_a_subscription(user: User) -> None:
    assert not _paid_for(user)
    _make_account(user, credit=0)
    assert not _paid_for(user)

    async def set_credit(micros: int, status: str | None) -> None:
        async with get_sessionmaker()() as session:
            account = await billing.get_account(session, user.id)
            assert account is not None
            account.credit_micros = micros
            account.subscription_id = "sub_1" if status else None
            account.subscription_status = status
            await session.commit()

    # Credit left that does not cover a refresh (a first one is expected to take half an
    # hour of the job, 3.6 cents) is not enough.
    _run(set_credit(1, None))
    assert not _paid_for(user)
    _run(set_credit(36_000, None))
    assert _paid_for(user)
    _run(set_credit(-5, "active"))
    assert _paid_for(user)
    # A failed payment stops refreshes until it is paid.
    _run(set_credit(-5, "past_due"))
    assert not _paid_for(user)


def test_the_nightly_job_knows_refreshes_are_billed_without_a_stripe_key(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "nightly_billed", True)

    assert not _paid_for(user)
    _make_account(user, credit=1_000_000)
    assert _paid_for(user)


def test_the_next_refresh_is_expected_to_cost_the_most_a_recent_one_did(user: User) -> None:
    from app.db.tables import UserScreenerRunRecord

    async def expected(costs: list[int]) -> int:
        async with get_sessionmaker()() as session:
            for index, cost in enumerate(costs):
                session.add(
                    UserScreenerRunRecord(
                        id=f"run-{index}",
                        user_id=user.id,
                        started_at=datetime.now(timezone.utc) - timedelta(days=index),
                        status="succeeded",
                        cost_micros=cost,
                    )
                )
            await session.commit()
            return await billing.expected_run_micros(session, user.id)

    assert _run(expected([])) == billing.run_cost_micros(billing.FIRST_RUN_SECONDS)
    assert _run(expected([20_000, 50_000, 10_000])) == 50_000


def test_a_refresh_is_stopped_when_its_cost_reaches_the_credit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nightly_job, "STOP_CHECK_SECONDS", 0.01)

    async def stop_reason(*_: object) -> None:
        return None

    monkeypatch.setattr(nightly_job, "stop_reason", stop_reason)
    spent = [0]

    async def long_refresh() -> str:
        for _ in range(100):
            spent[0] += 10
            await asyncio.sleep(0.01)
        return "finished"

    due = nightly_storage.DueRefresh(user_id="u", keys=SimpleNamespace())  # type: ignore[arg-type]
    with pytest.raises(nightly_job.RefreshStopped, match="reached your credit"):
        _run(nightly_job._unless_stopped(long_refresh(), due, lambda: spent[0], 50))
    assert spent[0] < 1000


@pytest.mark.usefixtures("billed")
def test_the_owners_refresh_is_never_billed(user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "admin_email", user.email)

    assert _paid_for(user)


@pytest.mark.usefixtures("billed")
def test_an_unpaid_refresh_is_not_due(user: User) -> None:
    async def due() -> tuple[bool, int]:
        now = datetime.now(timezone.utc)
        async with get_sessionmaker()() as session:
            session.add(
                NightlyRefreshRecord(
                    user_id=user.id,
                    refresh_time="00:00",
                    time_zone="UTC",
                    credentials="unread here",
                    providers=["finnhub"],
                    created_at=now,
                    keys_updated_at=now,
                )
            )
            await session.commit()
            return (
                await nightly_storage.any_due(session, now),
                len(await nightly_storage.due_refreshes(session, now)),
            )

    assert _run(due()) == (False, 0)


# --- Stripe's events -----------------------------------------------------------------


def _top_up_session(cents: int = 1000, session_id: str = "cs_1") -> dict[str, Any]:
    return {
        "id": session_id,
        "object": "checkout.session",
        "mode": "payment",
        "payment_status": "paid",
        "customer": CUSTOMER,
        "amount_subtotal": cents,
        "amount_total": cents,
        "payment_intent": "pi_1",
    }


@pytest.mark.usefixtures("billed")
def test_an_unsigned_event_is_refused(user: User) -> None:
    response = client.post(
        "/webhooks/stripe",
        content=json.dumps({"type": "checkout.session.completed"}),
        headers={"Stripe-Signature": "t=1,v1=forged"},
    )
    assert response.status_code == 400


def test_without_billing_the_webhook_is_not_found() -> None:
    assert client.post("/webhooks/stripe", content="{}").status_code == 404


@pytest.mark.usefixtures("billed")
def test_a_paid_top_up_adds_credit_once(user: User) -> None:
    _make_account(user)

    assert _send("checkout.session.completed", _top_up_session(1000)) == 204
    # Stripe sends an event again when unsure it arrived.
    assert _send("checkout.session.completed", _top_up_session(1000), "evt_2") == 204

    # $10 paid, less Stripe's fee of 30 cents plus 2.9%.
    account = _run(_account(user.id))
    assert account is not None and account.credit_micros == 9_410_000


@pytest.mark.usefixtures("billed")
def test_a_top_up_still_unpaid_adds_nothing_until_it_is_paid(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeStripe("US")
    fake.intent_status = "processing"
    monkeypatch.setattr(stripe_api, "client", lambda: fake)
    _make_account(user)
    unpaid = {**_top_up_session(), "payment_status": "unpaid"}

    _send("checkout.session.completed", unpaid)
    assert (account := _run(_account(user.id))) is not None and account.credit_micros == 0

    fake.intent_status = "succeeded"
    _send("checkout.session.async_payment_succeeded", _top_up_session(), "evt_2")
    assert (account := _run(_account(user.id))) is not None and account.credit_micros == 9_410_000


@pytest.mark.usefixtures("billed")
def test_refunds_and_disputes_take_a_top_up_back_out_of_the_credit(user: User) -> None:
    _make_account(user)
    _send("checkout.session.completed", _top_up_session(2000))

    # Two partial refunds: Stripe reports the total refunded on each.
    refund = {"id": "ch_1", "object": "charge", "payment_intent": "pi_1"}
    _send("charge.refunded", {**refund, "amount_refunded": 500}, "evt_r1")
    _send("charge.refunded", {**refund, "amount_refunded": 800}, "evt_r2")
    _send("charge.refunded", {**refund, "amount_refunded": 800}, "evt_r2")
    # $20 paid bought $19.12 of credit after Stripe's fee; $8 of it was refunded.
    assert (account := _run(_account(user.id))) is not None and account.credit_micros == 11_120_000

    # The dispute takes back only what is left of the top-up: Stripe's fee was never credit.
    dispute = {"id": "dp_1", "object": "dispute", "payment_intent": "pi_1", "amount": 1200}
    _send("charge.dispute.created", dispute, "evt_d1")
    # And Stripe's $15 dispute fee is the user's to pay.
    assert (account := _run(_account(user.id))) is not None
    assert account.credit_micros == -15_000_000


@pytest.mark.usefixtures("billed")
def test_a_refund_reported_before_its_payment_still_takes_the_credit(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stripe sends events in any order, so a refund can arrive before the checkout whose
    credit it returns; the credit is not kept along with the money."""
    fake = FakeStripe("US")
    monkeypatch.setattr(stripe_api, "client", lambda: fake)
    _make_account(user)
    refund = {"id": "ch_1", "object": "charge", "payment_intent": "pi_1", "amount_refunded": 2000}
    _send("charge.refunded", refund, "evt_refund")
    fake.intent_status, fake.amount_refunded = "succeeded", 2000

    _send("checkout.session.completed", _top_up_session(2000), "evt_paid")

    account = _run(_account(user.id))
    assert account is not None and account.credit_micros == 0


@pytest.mark.usefixtures("billed")
@pytest.mark.parametrize("won_first", [True, False])
def test_a_won_dispute_gives_the_credit_back_whichever_event_comes_first(
    user: User, won_first: bool
) -> None:
    _make_account(user)
    _send("checkout.session.completed", _top_up_session(2000))
    dispute = {"id": "dp_1", "object": "dispute", "payment_intent": "pi_1", "amount": 2000}
    events = [
        ("charge.dispute.created", {**dispute, "status": "needs_response"}, "evt_d1"),
        ("charge.dispute.closed", {**dispute, "status": "won"}, "evt_d2"),
    ]

    for event in reversed(events) if won_first else events:
        assert _send(*event) == 204

    # $20 paid bought $19.12 of credit; only Stripe's $15 dispute fee is gone.
    account = _run(_account(user.id))
    assert account is not None and account.credit_micros == 4_120_000


@pytest.mark.usefixtures("billed")
def test_a_banks_inquiry_costs_nothing_unless_it_becomes_a_dispute(user: User) -> None:
    """Stripe reports a bank's question about a payment as a dispute with a ``warning_``
    status, but takes no money and no fee for it."""
    _make_account(user)
    _send("checkout.session.completed", _top_up_session(2000))
    inquiry = {"id": "dp_1", "object": "dispute", "payment_intent": "pi_1", "amount": 2000}

    _send("charge.dispute.created", {**inquiry, "status": "warning_needs_response"}, "evt_d1")
    _send("charge.dispute.created", {**inquiry, "id": "dp_2", "status": "prevented"}, "evt_d0")
    _send("charge.dispute.closed", {**inquiry, "status": "warning_closed"}, "evt_d2")
    account = _run(_account(user.id))
    assert account is not None and account.credit_micros == 19_120_000

    # One that became a dispute, and was lost, is charged when it closes.
    _send("charge.dispute.closed", {**inquiry, "status": "lost"}, "evt_d3")
    account = _run(_account(user.id))
    assert account is not None and account.credit_micros == -15_000_000


@pytest.mark.usefixtures("billed")
def test_a_late_update_does_not_bring_back_an_ended_subscription(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeStripe("US")
    monkeypatch.setattr(stripe_api, "client", lambda: fake)
    _make_account(user, subscription="active")
    subscription = {"id": "sub_1", "object": "subscription", "customer": CUSTOMER}
    fake.subscriptions["sub_1"] = {**subscription, "status": "canceled"}
    _send("customer.subscription.deleted", {**subscription, "status": "canceled"}, "evt_1")

    _send("customer.subscription.updated", {**subscription, "status": "active"}, "evt_0")

    account = _run(_account(user.id))
    assert account is not None and not billing.has_subscription(account)
    assert account.subscription_id is None


@pytest.mark.usefixtures("billed")
def test_a_subscription_is_recorded_and_ended(user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeStripe("US")
    monkeypatch.setattr(stripe_api, "client", lambda: fake)
    _make_account(user)
    period_end = int(datetime(2026, 12, 10, tzinfo=timezone.utc).timestamp())
    subscription = {
        "id": "sub_9",
        "object": "subscription",
        "customer": CUSTOMER,
        "status": "active",
        "cancel_at_period_end": False,
        "items": {
            "object": "list",
            "data": [
                {
                    "id": "si_1",
                    "object": "subscription_item",
                    "current_period_end": period_end,
                    "price": {
                        "id": "price_w",
                        "object": "price",
                        "recurring": {"interval": "week"},
                    },
                }
            ],
        },
    }

    fake.subscriptions["sub_9"] = subscription
    _send("customer.subscription.created", subscription)
    account = _run(_account(user.id))
    assert account is not None
    assert (account.subscription_id, account.subscription_status) == ("sub_9", "active")
    assert account.subscription_interval == "week"
    assert account.subscription_renews_at is not None

    _send("customer.subscription.deleted", {**subscription, "status": "canceled"}, "evt_2")
    account = _run(_account(user.id))
    assert account is not None and account.subscription_id is None


def _draft(due: int) -> dict[str, Any]:
    return {
        "id": "in_1",
        "object": "invoice",
        "status": "draft",
        "customer": CUSTOMER,
        "amount_due": due,
        "parent": {"subscription_details": {"subscription": "sub_1"}},
        "lines": {"object": "list", "data": []},
    }


@pytest.mark.usefixtures("billed")
@pytest.mark.parametrize(
    ("country", "fee"),
    # $10.00 billed: a US card pays 30 cents plus 3.6% (the card's 2.9% and Billing's 0.7%)
    # on the bill with the fee included; a card from abroad, or one not known, 1.5% more.
    [("US", 69), ("GB", 86), (None, 86)],
)
def test_a_subscription_bill_carries_its_own_fees(
    user: User, monkeypatch: pytest.MonkeyPatch, country: str | None, fee: int
) -> None:
    fake = FakeStripe(country)
    monkeypatch.setattr(stripe_api, "client", lambda: fake)

    _send("invoice.created", _draft(1000))
    # Too small for Stripe to charge: it waits for the next bill, with no fee.
    _send("invoice.created", {**_draft(40), "id": "in_2"}, "evt_2")
    # Already final: nothing can be added.
    _send("invoice.created", {**_draft(1000), "id": "in_3", "status": "open"}, "evt_3")

    assert [(item["invoice"], item["amount"]) for item in fake.items] == [("in_1", fee)]
    paid = 1000 + fee
    rate = 0.036 if country == "US" else 0.051
    assert fee >= 30 + paid * rate > fee - 1


@pytest.mark.usefixtures("billed")
@pytest.mark.parametrize(("country", "taken"), [("US", 0), ("CA", 150_000), (None, 150_000)])
def test_a_card_from_abroad_pays_stripes_extra_out_of_its_credit(
    user: User, monkeypatch: pytest.MonkeyPatch, country: str | None, taken: int
) -> None:
    monkeypatch.setattr(stripe_api, "client", lambda: FakeStripe(country))
    _make_account(user)

    _send("checkout.session.completed", _top_up_session(1000))

    account = _run(_account(user.id))
    # $10 paid, less 59 cents of US fees, less 1.5% for a card from abroad.
    assert account is not None and account.credit_micros == 9_410_000 - taken


@pytest.mark.usefixtures("billed")
def test_a_fee_left_out_by_a_failure_is_charged_when_stripe_sends_the_event_again(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The credit is added, then the database fails before the fee for a card from abroad
    is taken; Stripe sends the event again, and the fee is taken then, and only once."""
    monkeypatch.setattr(stripe_api, "client", lambda: FakeStripe("CA"))
    _make_account(user)
    real_charge = billing.charge_usage

    async def failing(*args: Any, **kwargs: Any) -> billing.Charge | None:
        raise OperationalError("UPDATE", {}, Exception("the database went away"))

    monkeypatch.setattr(billing, "charge_usage", failing)
    assert _send("checkout.session.completed", _top_up_session(1000)) == 503
    assert (account := _run(_account(user.id))) is not None
    assert account.credit_micros == 9_410_000, "the credit was added, the fee not yet"

    monkeypatch.setattr(billing, "charge_usage", real_charge)
    assert _send("checkout.session.completed", _top_up_session(1000)) == 204
    assert _send("checkout.session.completed", _top_up_session(1000)) == 204
    assert (account := _run(_account(user.id))) is not None
    assert account.credit_micros == 9_410_000 - 150_000


@pytest.mark.usefixtures("billed")
def test_a_disputed_subscription_bill_is_owed_with_stripes_dispute_fee(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stripe_api, "client", lambda: FakeStripe("US"))
    _make_account(user, credit=1_000_000)
    dispute = {"id": "dp_9", "object": "dispute", "charge": "ch_9", "payment_intent": "pi_9"}

    _send("charge.dispute.created", {**dispute, "amount": 500})
    _send("charge.dispute.created", {**dispute, "amount": 500}, "evt_2")
    # $1 of credit, less the $5 bill the bank took back and Stripe's $15 fee.
    assert (account := _run(_account(user.id))) is not None and account.credit_micros == -19_000_000

    # Won: the $5 comes back; Stripe keeps its fee, so the user still owes it.
    _send("charge.dispute.closed", {**dispute, "amount": 500, "status": "won"}, "evt_3")
    _send("charge.dispute.closed", {**dispute, "amount": 500, "status": "won"}, "evt_4")
    assert (account := _run(_account(user.id))) is not None and account.credit_micros == -14_000_000


def test_a_top_up_charges_its_fee_on_top_so_the_credit_is_what_was_asked() -> None:
    for cents in (500, 1000, 2345, 50_000):
        paid = stripe_fees.checkout_cents(cents)
        assert stripe_fees.credit_micros(paid) >= cents * 10_000
        assert stripe_fees.credit_micros(paid - 1) < cents * 10_000
    assert stripe_fees.checkout_cents(1000) == 1061


# --- Usage reports -------------------------------------------------------------------


@pytest.mark.usefixtures("billed")
def test_subscription_usage_is_reported_to_stripes_meter_once(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_account(user, credit=10_000, subscription="active")
    _charge(user, 50_000)
    sent: list[dict[str, Any]] = []

    async def create_async(params: dict[str, Any]) -> None:
        sent.append(params)

    fake = SimpleNamespace(
        v1=SimpleNamespace(
            billing=SimpleNamespace(meter_events=SimpleNamespace(create_async=create_async))
        )
    )
    monkeypatch.setattr(stripe_api, "client", lambda: fake)

    async def report() -> int:
        async with get_sessionmaker()() as session:
            return await stripe_api.report_usage(session)

    assert _run(report()) == 1
    assert _run(report()) == 0
    assert len(sent) == 1
    assert sent[0]["event_name"] == stripe_api.METER_EVENT
    assert sent[0]["payload"] == {"stripe_customer_id": CUSTOMER, "value": "40000"}


# --- The routes ----------------------------------------------------------------------


def test_billing_reads_as_off_without_stripe(user: User) -> None:
    status = client.get("/api/v1/me/billing").json()

    assert status["enabled"] is False and status["can_refresh"] is True
    assert client.post("/api/v1/me/billing/top-up", json={"amount_cents": 1000}).status_code == 404


@pytest.mark.usefixtures("billed")
def test_billing_shows_credit_usage_and_history(user: User) -> None:
    _make_account(user, credit=3 * MICROS)
    _charge(user, 250_000)

    status = client.get("/api/v1/me/billing").json()

    assert status["enabled"] is True and status["can_refresh"] is True
    assert status["credit_usd"] == pytest.approx(2.75)
    assert status["last_30_days_usd"] == pytest.approx(0.25)
    assert status["last_30_days_runs"] == 1
    assert status["entries"][0]["kind"] == "usage"


@pytest.mark.usefixtures("billed")
def test_buying_credit_returns_a_checkout_page(user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[int, str]] = []

    async def account_of(session: Any, user_id: str, email: str) -> BillingAccountRecord:
        return await billing.create_account(session, user_id, CUSTOMER)

    async def top_up_link(
        account: BillingAccountRecord, cents: int, return_url: str, save_card: bool = False
    ) -> str:
        asked.append((cents, return_url))
        return "https://checkout.stripe.com/c/pay/cs_test"

    monkeypatch.setattr(stripe_api, "account_of", account_of)
    monkeypatch.setattr(stripe_api, "top_up_link", top_up_link)

    response = client.post(
        "/api/v1/me/billing/top-up",
        json={"amount_cents": 1500},
        headers={"Origin": "http://localhost:5173"},
    )

    assert response.status_code == 200
    assert response.json() == {"url": "https://checkout.stripe.com/c/pay/cs_test"}
    assert asked == [(1500, "http://localhost:5173/settings")]
    # Below $5 or above $500 is refused before Stripe is asked.
    assert client.post("/api/v1/me/billing/top-up", json={"amount_cents": 499}).status_code == 422
    assert (
        client.post("/api/v1/me/billing/top-up", json={"amount_cents": 50_001}).status_code == 422
    )


@pytest.mark.usefixtures("billed")
def test_a_new_subscription_is_refused_for_automatic_top_ups(user: User) -> None:
    """Automatic top-ups replaced subscriptions; the route stays for released apps."""
    response = client.post("/api/v1/me/billing/subscription", json={"interval": "year"})
    assert response.status_code == 409
    assert "Top up automatically" in response.json()["detail"]

    _make_account(user, subscription="active")
    assert (
        client.post("/api/v1/me/billing/subscription", json={"interval": "year"}).status_code == 409
    )
    assert client.get("/api/v1/me/billing").json()["subscriptions_offered"] is False


def test_an_unknown_site_returns_to_the_public_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "public_url", "https://pyqxel.example")

    assert billing_route._return_url("https://evil.example") == "https://pyqxel.example/settings"
    assert billing_route._return_url(None) == "https://pyqxel.example/settings"


@pytest.mark.usefixtures("billed")
def test_deleting_the_account_ends_billing_and_refunds_credit(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_account(user, subscription="active")
    _send("checkout.session.completed", _top_up_session(1000))
    _charge(user, 2_345_678)  # $9.41 of credit, less $2.35 of usage, leaves $7.06.
    canceled: list[str] = []
    refunds: list[dict[str, Any]] = []

    async def update_async(subscription_id: str, params: dict[str, Any]) -> None:
        if params == {"cancel_at_period_end": True}:
            canceled.append(subscription_id)

    async def report_async(params: dict[str, Any]) -> None:
        pass

    async def refund_async(params: dict[str, Any], options: dict[str, Any]) -> None:
        refunds.append(params)

    fake = SimpleNamespace(
        v1=SimpleNamespace(
            subscriptions=SimpleNamespace(update_async=update_async),
            refunds=SimpleNamespace(create_async=refund_async),
            billing=SimpleNamespace(meter_events=SimpleNamespace(create_async=report_async)),
            checkout=FakeStripe("US").v1.checkout,
        )
    )
    monkeypatch.setattr(stripe_api, "client", lambda: fake)

    assert client.delete("/api/v1/me").status_code == 204

    assert canceled == ["sub_1"]
    assert refunds == [{"payment_intent": "pi_1", "amount": 706, "reason": "requested_by_customer"}]
    assert _run(_account(user.id)) is None


def test_recent_usage_counts_only_the_last_30_days(user: User) -> None:
    _make_account(user, credit=MICROS)
    _charge(user, 1000)

    async def since(days: int) -> tuple[int, int]:
        async with get_sessionmaker()() as session:
            return await billing.usage_since(
                session, user.id, datetime.now(timezone.utc) + timedelta(days=days)
            )

    assert _run(since(-30)) == (1000, 1)
    assert _run(since(1)) == (0, 0)


# --- Sales tax -----------------------------------------------------------------------


def _taxed_session(cents: int, tax: int, reason: str = "standard_rated") -> dict[str, Any]:
    """A paid top-up of ``cents`` with ``tax`` added on top by Stripe Tax."""
    return {
        **_top_up_session(cents + tax),
        "amount_subtotal": cents,
        "automatic_tax": {"enabled": True, "status": "complete"},
        "total_details": {"amount_tax": tax},
        "line_items": {"data": [{"taxes": [{"amount": tax, "taxability_reason": reason}]}]},
    }


@pytest.mark.usefixtures("billed")
@pytest.mark.parametrize(
    ("reason", "credit"),
    # $10.00 plus 80 cents of tax: the card fee is 30 cents plus 2.9% of $10.80 (61 cents),
    # the tax is not credit, and Stripe Tax keeps 0.5% of $10.80 where PyQxel collects.
    [("standard_rated", 10_800_000 - 613_200 - 800_000 - 54_000), ("not_collecting", None)],
)
def test_tax_and_stripe_taxs_fee_are_never_credit(
    user: User, monkeypatch: pytest.MonkeyPatch, reason: str, credit: int | None
) -> None:
    tax = 80 if reason != "not_collecting" else 0
    checkout = _taxed_session(1000, tax, reason)
    monkeypatch.setattr(stripe_api, "client", lambda: FakeStripe("US", sessions={"cs_1": checkout}))
    _make_account(user)

    _send("checkout.session.completed", checkout)

    account = _run(_account(user.id))
    # Not registered there: no tax and no Stripe Tax fee, as before tax was on.
    assert account is not None and account.credit_micros == (credit or 9_410_000)


@pytest.mark.usefixtures("billed")
def test_a_refund_takes_back_only_the_credit_not_the_tax(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = _taxed_session(2000, 200)
    monkeypatch.setattr(stripe_api, "client", lambda: FakeStripe("US", sessions={"cs_1": checkout}))
    _make_account(user)
    _send("checkout.session.completed", checkout)
    before = _run(_account(user.id))
    assert before is not None

    # $11 of the $22 refunded: a tenth of it, $1.00, was tax.
    refund = {"id": "ch_1", "object": "charge", "payment_intent": "pi_1", "amount_refunded": 1100}
    _send("charge.refunded", refund, "evt_r1")

    after = _run(_account(user.id))
    assert after is not None and before.credit_micros - after.credit_micros == 10_000_000


def test_a_taxed_bill_carries_fees_on_its_tax_and_stripe_taxs_share() -> None:
    # $10.00 of usage with 8% tax: the bill grows by the fee line and its own tax.
    fee = stripe_fees.invoice_fee_cents(1080, True, tax_rate=0.08, taxed=True)
    paid = 1080 + fee * 1.08
    assert fee >= 30 + paid * 0.041 > fee - 1.1
    assert stripe_fees.invoice_fee_cents(1000, True) < fee


@pytest.mark.usefixtures("billed")
def test_checkout_collects_tax_only_once_stripe_tax_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    status = {"value": "pending"}
    made: list[dict[str, Any]] = []

    async def settings() -> Any:
        return SimpleNamespace(status=status["value"])

    async def create(params: dict[str, Any]) -> Any:
        made.append(params)
        return SimpleNamespace(url="https://checkout.stripe.com/c/pay/cs")

    fake = SimpleNamespace(
        v1=SimpleNamespace(
            tax=SimpleNamespace(settings=SimpleNamespace(retrieve_async=settings)),
            checkout=SimpleNamespace(sessions=SimpleNamespace(create_async=create)),
        )
    )
    monkeypatch.setattr(stripe_api, "client", lambda: fake)
    account = BillingAccountRecord(user_id="u", stripe_customer_id=CUSTOMER, credit_micros=0)

    stripe_api._tax_checked().clear()
    _run(stripe_api.top_up_link(account, 1000, "https://example.invalid/settings"))
    status["value"] = "active"
    stripe_api._tax_checked().clear()
    _run(stripe_api.top_up_link(account, 1000, "https://example.invalid/settings"))
    stripe_api._tax_checked().clear()

    assert "automatic_tax" not in made[0]
    assert made[1]["automatic_tax"] == {"enabled": True}
    assert made[1]["customer_update"] == {"address": "auto"}
    assert made[1]["payment_intent_data"] == {"capture_method": "manual"}
    assert made[1]["line_items"][0]["price_data"]["tax_behavior"] == "exclusive"


# --- Where PyQxel sells ---------------------------------------------------------------


@pytest.mark.usefixtures("billed")
@pytest.mark.parametrize(
    ("address", "card", "closed"),
    [("US", "US", None), ("DE", "US", "DE"), ("US", "GB", "GB"), (None, "FR", "FR")],
)
def test_a_top_up_from_the_eu_or_uk_is_released_not_charged(
    user: User,
    monkeypatch: pytest.MonkeyPatch,
    address: str | None,
    card: str,
    closed: str | None,
) -> None:
    fake = FakeStripe(card)
    monkeypatch.setattr(stripe_api, "client", lambda: fake)
    _make_account(user)
    checkout = {**_top_up_session(1000), "customer_details": {"address": {"country": address}}}

    _send("checkout.session.completed", checkout)
    # Stripe sends it again: the released payment stays released, and adds nothing.
    _send("checkout.session.completed", checkout, "evt_2")

    account = _run(_account(user.id))
    assert account is not None and account.closed_country == closed
    if closed is None:
        assert fake.captured == ["pi_1"] and fake.released == []
        assert account.credit_micros == 9_410_000
    else:
        assert fake.captured == [] and fake.released == ["pi_1"]
        assert account.credit_micros == 0
        assert (
            client.post("/api/v1/me/billing/top-up", json={"amount_cents": 1000}).status_code == 403
        )
        assert client.get("/api/v1/me/billing").json()["closed_country"] == closed


@pytest.mark.usefixtures("billed")
@pytest.mark.parametrize(("card", "ended"), [("US", []), ("IE", ["sub_1"])])
def test_a_subscription_from_the_eu_or_uk_ends_before_it_bills(
    user: User, monkeypatch: pytest.MonkeyPatch, card: str, ended: list[str]
) -> None:
    fake = FakeStripe(card)
    monkeypatch.setattr(stripe_api, "client", lambda: fake)
    _make_account(user)
    checkout = {
        "id": "cs_9",
        "object": "checkout.session",
        "mode": "subscription",
        "status": "complete",
        "customer": CUSTOMER,
        "subscription": "sub_1",
        "customer_details": {"address": {"country": "US"}},
    }

    _send("checkout.session.completed", checkout)

    assert fake.ended == ended
    account = _run(_account(user.id))
    assert account is not None and account.closed_country == ("IE" if ended else None)


# --- Automatic top-ups -----------------------------------------------------------------


class FakeAutoStripe:
    """Stripe's calls for automatic top-ups: each PaymentIntent made is recorded and
    answered with ``outcome`` (a status, or a card error's code)."""

    def __init__(self, outcome: str = "succeeded", country: str = "US") -> None:
        self.outcome = outcome
        self.made: list[tuple[dict[str, Any], dict[str, Any]]] = []
        self.detached: list[str] = []
        charge = {"payment_method_details": {"card": {"country": country}}}

        async def create_intent(params: dict[str, Any], options: dict[str, Any]) -> Any:
            self.made.append((params, options))
            if self.outcome in ("card_declined", "authentication_required"):
                error = stripe.CardError  # The SDK's constructor is untyped.
                raise error("declined", None, code=self.outcome)  # type: ignore[no-untyped-call]
            intent = {
                "id": f"pi_auto_{len(self.made)}",
                "status": self.outcome,
                "amount": params["amount"],
                "metadata": params["metadata"],
                "latest_charge": charge,
            }
            return SimpleNamespace(to_dict=lambda: intent)

        async def retrieve_intent(payment_intent: str, params: Any = None) -> Any:
            intent = {
                "id": payment_intent,
                "status": "succeeded",
                "amount": self.made[-1][0]["amount"],
                "metadata": self.made[-1][0]["metadata"],
                "latest_charge": charge,
            }
            return SimpleNamespace(to_dict=lambda: intent)

        async def cancel_intent(payment_intent: str) -> None:
            pass

        async def detach(payment_method: str) -> None:
            self.detached.append(payment_method)

        async def tax_settings() -> Any:
            return SimpleNamespace(status="inactive")

        self.v1 = SimpleNamespace(
            payment_intents=SimpleNamespace(
                create_async=create_intent,
                retrieve_async=retrieve_intent,
                cancel_async=cancel_intent,
            ),
            payment_methods=SimpleNamespace(detach_async=detach),
            tax=SimpleNamespace(settings=SimpleNamespace(retrieve_async=tax_settings)),
        )


def _with_card(user: User, credit: int, below_cents: int = 200, cents: int = 1000) -> None:
    async def save() -> None:
        async with get_sessionmaker()() as session:
            account = await billing.get_account(session, user.id)
            assert account is not None
            account.credit_micros = credit
            await session.commit()
            await billing.save_card(session, account, "pm_1", "Visa ending in 4242", cents)
            await billing.set_auto_top_up(
                session, account, enabled=True, below_cents=below_cents, amount_cents=cents
            )

    _make_account(user)
    _run(save())


def _top_up_now() -> int:
    async def run() -> int:
        async with get_sessionmaker()() as session:
            return await stripe_api.run_auto_top_ups(session)

    return _run(run())


@pytest.fixture
def auto_stripe(monkeypatch: pytest.MonkeyPatch) -> FakeAutoStripe:
    monkeypatch.setattr(get_settings(), "stripe_secret_key", SecretStr("sk_test_unused"))
    stripe_api._tax_checked().clear()
    fake = FakeAutoStripe()
    monkeypatch.setattr(stripe_api, "client", lambda: fake)
    return fake


def test_credit_below_the_threshold_is_topped_up_once_with_the_fee_on_top(
    user: User, auto_stripe: FakeAutoStripe
) -> None:
    _with_card(user, credit=MICROS)  # $1, below $2.

    assert _top_up_now() == 1
    params, options = auto_stripe.made[0]
    assert params["amount"] == stripe_fees.checkout_cents(1000)
    assert params["off_session"] is True and params["payment_method"] == "pm_1"
    assert options["idempotency_key"].startswith(f"pyqxel-auto-{user.id}-")
    account = _run(_account(user.id))
    assert account is not None and account.credit_micros == MICROS + stripe_fees.credit_micros(
        stripe_fees.checkout_cents(1000)
    )
    # Topped up already: not again within the day, even if the credit fell.
    assert _top_up_now() == 0 and len(auto_stripe.made) == 1


def test_credit_above_the_threshold_and_the_next_run_is_left_alone(
    user: User, auto_stripe: FakeAutoStripe
) -> None:
    _with_card(user, credit=5 * MICROS)

    assert _top_up_now() == 0 and auto_stripe.made == []


def test_a_change_made_while_others_are_topped_up_is_honored(
    user: User, auto_stripe: FakeAutoStripe
) -> None:
    """Accounts due are charged one after another; one whose owner turned automatic top-ups
    off in the meantime is not charged."""
    other = _run(make_user("other@example.invalid"))
    _with_card(user, credit=MICROS)

    async def add_other() -> None:
        async with get_sessionmaker()() as session:
            account = await billing.create_account(session, other.id, "cus_test_2")
            await billing.save_card(session, account, "pm_2", "Visa 4242", 1000)

    _run(add_other())
    make = auto_stripe.v1.payment_intents.create_async

    async def create_and_turn_off(params: dict[str, Any], options: dict[str, Any]) -> Any:
        async with get_sessionmaker()() as session:
            for account_id in (user.id, other.id):
                account = await billing.get_account(session, account_id)
                assert account is not None
                if account.stripe_customer_id != params["customer"]:
                    account.auto_top_up = False
            await session.commit()
        return await make(params, options)

    auto_stripe.v1.payment_intents.create_async = create_and_turn_off

    assert _top_up_now() == 1
    assert len(auto_stripe.made) == 1, "the second account was charged after turning them off"


def test_a_declined_card_turns_automatic_top_ups_off_with_the_reason(
    user: User, auto_stripe: FakeAutoStripe
) -> None:
    auto_stripe.outcome = "authentication_required"
    _with_card(user, credit=0)

    assert _top_up_now() == 0
    status = client.get("/api/v1/me/billing").json()["auto_top_up"]
    assert status["enabled"] is False and "confirm" in status["error"]
    assert _top_up_now() == 0 and len(auto_stripe.made) == 1, "never retried by itself"


def test_a_processing_top_up_is_credited_once_it_succeeds(
    user: User, auto_stripe: FakeAutoStripe
) -> None:
    auto_stripe.outcome = "processing"
    _with_card(user, credit=0)

    assert _top_up_now() == 0
    assert (account := _run(_account(user.id))) is not None and account.credit_micros == 0
    assert _top_up_now() == 1, "credited when Stripe says it succeeded"
    assert len(auto_stripe.made) == 1


def test_an_automatic_top_up_refunded_before_it_settled_adds_no_credit(
    user: User, auto_stripe: FakeAutoStripe
) -> None:
    _with_card(user, credit=MICROS)
    auto_stripe.outcome = "processing"
    assert _top_up_now() == 0
    read = auto_stripe.v1.payment_intents.retrieve_async

    async def refunded(payment_intent: str, params: Any = None) -> Any:
        intent = (await read(payment_intent, params)).to_dict()
        charge = {**intent["latest_charge"], "amount_refunded": intent["amount"]}
        return SimpleNamespace(to_dict=lambda: {**intent, "latest_charge": charge})

    auto_stripe.v1.payment_intents.retrieve_async = refunded
    _top_up_now()

    account = _run(_account(user.id))
    assert account is not None and account.credit_micros == MICROS


def test_the_owners_credit_is_never_topped_up(
    user: User, auto_stripe: FakeAutoStripe, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "admin_email", user.email)
    _with_card(user, credit=0)

    assert _top_up_now() == 0 and auto_stripe.made == []


def test_automatic_top_ups_need_a_saved_card_and_can_be_changed_or_forgotten(
    user: User, auto_stripe: FakeAutoStripe
) -> None:
    body = {"enabled": True, "below_cents": 500, "amount_cents": 2000}
    assert client.put("/api/v1/me/billing/auto-top-up", json=body).status_code == 409
    assert client.delete("/api/v1/me/billing/card").status_code == 404

    _with_card(user, credit=10 * MICROS)
    changed = client.put("/api/v1/me/billing/auto-top-up", json=body).json()
    assert changed == {
        "enabled": True,
        "card": "Visa ending in 4242",
        "below_usd": 5.0,
        "amount_usd": 20.0,
        "last_at": None,
        "error": None,
    }
    too_low = {**body, "below_cents": 50}
    assert client.put("/api/v1/me/billing/auto-top-up", json=too_low).status_code == 422

    assert client.delete("/api/v1/me/billing/card").status_code == 204
    assert auto_stripe.detached == ["pm_1"]
    status = client.get("/api/v1/me/billing").json()["auto_top_up"]
    assert status["enabled"] is False and status["card"] is None


@pytest.mark.usefixtures("billed")
def test_a_top_up_that_saves_its_card_turns_automatic_top_ups_on(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeStripe("US")
    original = fake.v1.payment_intents.retrieve_async

    async def with_method(payment_intent: str, params: Any) -> Any:
        intent = (await original(payment_intent, params)).to_dict()
        intent["payment_method"] = "pm_saved"
        intent["latest_charge"]["payment_method_details"]["card"].update(
            {"brand": "visa", "last4": "4242"}
        )
        return SimpleNamespace(to_dict=lambda: intent)

    fake.v1.payment_intents.retrieve_async = with_method
    monkeypatch.setattr(stripe_api, "client", lambda: fake)
    _make_account(user)
    paid = {
        **_top_up_session(stripe_fees.checkout_cents(1500)),
        "metadata": {"pyqxel_save_card": "1"},
    }

    assert _send("checkout.session.completed", paid) == 204

    account = _run(_account(user.id))
    assert account is not None and account.payment_method_id == "pm_saved"
    assert account.auto_top_up and account.auto_top_up_cents == 1500
    assert account.card_label == "Visa ending in 4242"


# --- Refunding unused credit by hand --------------------------------------------------


def test_a_credit_refund_returns_the_credit_not_stripes_fee_and_takes_it_once(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's refund command returns what the refund policy promises (the credit left,
    never Stripe's fee), takes it out of the credit as it is made, and turns automatic
    top-ups off; Stripe's refund event afterwards takes nothing more."""
    monkeypatch.setattr(get_settings(), "stripe_secret_key", SecretStr("sk_test_unused"))
    monkeypatch.setattr(get_settings(), "stripe_webhook_secret", SecretStr(WEBHOOK_SECRET))
    fake = FakeStripe("US")
    refunds: list[dict[str, Any]] = []

    async def refund_async(params: dict[str, Any], options: dict[str, Any]) -> Any:
        refunds.append(params)
        return SimpleNamespace(id=f"re_{len(refunds)}")

    fake.v1.refunds = SimpleNamespace(create_async=refund_async)
    monkeypatch.setattr(stripe_api, "client", lambda: fake)
    _make_account(user)
    paid = stripe_fees.checkout_cents(500)  # $5 of credit costs $5.46.
    assert _send("checkout.session.completed", _top_up_session(paid)) == 204
    _charge(user, 1_000_000)  # A dollar of refreshes leaves $4.00.

    async def refund(apply: bool) -> list[stripe_api.CreditRefund]:
        async with get_sessionmaker()() as session:
            account = await billing.get_account(session, user.id)
            assert account is not None
            account.auto_top_up = True
            await session.commit()
            return await stripe_api.refund_credit(session, account, apply)

    planned = _run(refund(apply=False))
    assert [(r.credit_cents, r.amount_cents, r.refunded) for r in planned] == [(400, 400, False)]
    assert refunds == [], "a dry run asks Stripe for nothing"

    made = _run(refund(apply=True))
    assert refunds == [{"payment_intent": "pi_1", "amount": 400, "reason": "requested_by_customer"}]
    assert made[0].refunded
    account = _run(_account(user.id))
    assert account is not None and account.credit_micros < 10_000, "only a fraction of a cent"
    assert account.auto_top_up is False

    # Stripe then reports the refund; the credit is not taken twice.
    charge = {"id": "ch_1", "payment_intent": "pi_1", "amount_refunded": 400}
    assert _send("charge.refunded", charge, "evt_refund") == 204
    after = _run(_account(user.id))
    assert after is not None and after.credit_micros == account.credit_micros
    assert _run(refund(apply=True)) == [], "nothing left to refund"


def test_a_refund_whose_event_comes_before_the_command_records_it_is_taken_once(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stripe's event for a refund can be applied while the command that made the refund is
    still waiting for Stripe's answer; the credit is taken once between them."""
    monkeypatch.setattr(get_settings(), "stripe_secret_key", SecretStr("sk_test_unused"))
    monkeypatch.setattr(get_settings(), "stripe_webhook_secret", SecretStr(WEBHOOK_SECRET))
    fake = FakeStripe("US")

    async def refund_async(params: dict[str, Any], options: dict[str, Any]) -> Any:
        charge = {"id": "ch_1", "payment_intent": "pi_1", "amount_refunded": params["amount"]}
        async with get_sessionmaker()() as other:
            await stripe_api._refunded(other, charge, "evt_refund")
        return SimpleNamespace(id="re_1")

    fake.v1.refunds = SimpleNamespace(create_async=refund_async)
    monkeypatch.setattr(stripe_api, "client", lambda: fake)
    _make_account(user)
    _send("checkout.session.completed", _top_up_session(stripe_fees.checkout_cents(2000)))
    _charge(user, 15_000_000)  # $5 is left of $20, so a second taking would have room.

    async def refund() -> None:
        async with get_sessionmaker()() as session:
            account = await billing.get_account(session, user.id)
            assert account is not None
            await stripe_api.refund_credit(session, account, apply=True)

    _run(refund())

    account = _run(_account(user.id))
    assert account is not None and 0 <= account.credit_micros < 10_000


# --- Asking for a refund from Settings --------------------------------------------------


class FakeSender:
    """Records the emails the server sends."""

    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send(self, email: Any) -> None:
        self.sent.append(email)


@pytest.mark.usefixtures("billed")
def test_a_refund_request_emails_the_support_inbox_with_nothing_typed(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    sender = FakeSender()
    monkeypatch.setattr(billing_route, "email_sender", lambda settings: sender)
    monkeypatch.setattr(get_settings(), "refund_request_email", "owner@example.invalid")
    from app.core import rate_limit

    rate_limit._local.clear()
    rate_limit._ends.clear()

    # Nothing to refund yet.
    assert client.post("/api/v1/me/billing/refund-request").status_code == 409
    _make_account(user, credit=4_500_000)
    assert client.get("/api/v1/me/billing").json()["refund_requests"] is True

    answer = client.post("/api/v1/me/billing/refund-request")

    assert answer.status_code == 200 and answer.json() == {"credit_usd": 4.5}
    assert "owner@example.invalid" not in answer.text
    [email] = sender.sent
    assert email.to == "owner@example.invalid"
    assert user.email in email.subject and "$4.50" in email.text
    assert "app.jobs.billing refund" in email.text and "--yes" in email.text
    # Once a day, so the owner's inbox is not flooded.
    assert client.post("/api/v1/me/billing/refund-request").status_code == 429
    assert len(sender.sent) == 1


@pytest.mark.usefixtures("billed")
def test_refund_requests_are_not_offered_without_an_inbox(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(billing_route, "email_sender", lambda settings: FakeSender())
    monkeypatch.setattr(get_settings(), "refund_request_email", None)
    _make_account(user, credit=MICROS)

    assert client.get("/api/v1/me/billing").json()["refund_requests"] is False
    assert client.post("/api/v1/me/billing/refund-request").status_code == 404


def test_a_refund_requests_command_is_safe_to_paste() -> None:
    """An address may hold characters a shell runs; the emailed command quotes it."""
    email = billing_route._refund_email("o@example.invalid", "a$(rm -rf ~)@x.io", "u1", 1.0)
    assert "refund 'a$(rm -rf ~)@x.io'" in email.text
    assert "\n" not in billing_route._refund_email("o@x.io", "a@b.c\nBcc: x@y.z", "u", 1).subject
