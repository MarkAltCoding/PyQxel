import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router'
import { apiUrl } from '../api/client'
import {
  buyCredit,
  forgetCard,
  getBilling,
  openBillingPortal,
  requestRefund,
  setAutoTopUp,
} from '../api/endpoints'
import type { BillingEntry, BillingStatus } from '../api/types'
import {
  BILLING_QUERY_KEY,
  DEFAULT_TOP_UP_CENTS,
  INTERVAL_NAMES,
  TOP_UP_BELOW_PRESETS,
  TOP_UP_PRESETS,
  creditDays,
  creditShortfall,
  checkoutCents,
  paymentPlace,
} from '../lib/billing'
import { dateTime, money, percent } from '../lib/format'
import { InfoTip } from './InfoTip'
import { ContactLink } from './LegalSection'
import { ErrorNotice, Notice } from './Notice'
import { PresetOrCustom } from './PresetOrCustom'
import { ReadMore } from './ReadMore'
import { Stat } from './Stat'
import { Card } from '../components/Card'

/** How long Settings keeps checking for a payment Stripe has not reported yet. */
const AWAIT_PAYMENT_MS = 60_000

/** Money with tenths of a cent when it is under a dollar, since a night's refresh can
 * cost less than a cent. */
/** A country's English name from its ISO code, or the code if the browser has no name. */
function countryName(code: string): string {
  try {
    return new Intl.DisplayNames(['en-US'], { type: 'region' }).of(code) ?? code
  } catch {
    return code
  }
}

function smallMoney(dollars: number): string {
  return money(dollars, 'USD', Math.abs(dollars) > 0 && Math.abs(dollars) < 1 ? 3 : 2)
}

const ENTRY_NAMES: Record<BillingEntry['kind'], string> = {
  top_up: 'Credit added',
  usage: 'Nightly refresh',
  fee: 'Stripe fee',
  refund: 'Refund',
  dispute: 'Disputed payment',
}

/** Paying for the nightly refresh: prepaid credit, bought by hand or automatically on a
 * saved card, any usage subscription started before, and the history. Payments happen on Stripe's own pages; in the native app, on the website. */
export function BillingCard() {
  const [params, setParams] = useSearchParams()
  const returned = params.get('billing')
  const [awaiting, setAwaiting] = useState(returned !== null)
  const status = useQuery({
    queryKey: BILLING_QUERY_KEY,
    queryFn: getBilling,
    refetchInterval: awaiting ? 3000 : false,
  })

  useEffect(() => {
    if (!awaiting) return
    const timer = setTimeout(() => setAwaiting(false), AWAIT_PAYMENT_MS)
    return () => clearTimeout(timer)
  }, [awaiting])

  const data = status.data
  const place = paymentPlace()
  if (status.error) {
    return (
      <section id="billing" className="card stack" style={{ gap: 14 }}>
        <h2>Billing</h2>
        <ErrorNotice error={status.error} />
      </section>
    )
  }
  if (!data || !data.enabled) return null

  const clearReturn = () => {
    params.delete('billing')
    setParams(params, { replace: true })
  }

  return (
    <Card title="Billing" id="billing" className="card stack" style={{ gap: 14 }}>
      <div>
        <div className="heading-with-info">
          <h2>Billing</h2>
          <InfoTip topic="billing" />
        </div>
        <ReadMore
          more={
            <>
              <p>
                Pay from prepaid credit, bought by hand or automatically on a saved card when it
                runs low. Payments go through Stripe, whose fee you also pay, at cost; PyQxel never
                sees your card. Payments from the European Union and the United Kingdom are not
                accepted, since PyQxel is not registered to collect their VAT.
              </p>
              <p>
                Claude’s work is charged by Anthropic, not PyQxel: to your own Anthropic key, or to
                your Claude plan for a prompt you copy into Claude. Market data keys are billed by
                their providers, if you chose a paid plan.
              </p>
            </>
          }
        >
          PyQxel is free to use. Only the nightly screener refresh costs money: you pay its server,
          database, and cache use at cost, with nothing added.
        </ReadMore>
      </div>

      {data.closed_country && (
        <Notice tone="warning">
          Your payment from {countryName(data.closed_country)} was turned away: the hold on your
          card was released, so nothing was charged. PyQxel cannot take payments from the European
          Union or the United Kingdom, since it is not registered to collect their VAT. If you live
          elsewhere, email <ContactLink />.
        </Notice>
      )}
      {returned === 'paid' && !data.closed_country && (
        <Notice>
          Thank you. Your credit appears here within a few seconds of Stripe confirming the payment.{' '}
          <button type="button" className="link-button" onClick={clearReturn}>
            Dismiss
          </button>
        </Notice>
      )}
      {returned === 'subscribed' && (
        <Notice>
          Your subscription starts as soon as Stripe confirms it, usually within seconds.{' '}
          <button type="button" className="link-button" onClick={clearReturn}>
            Dismiss
          </button>
        </Notice>
      )}
      {data.exempt ? (
        <Notice>Your account’s refreshes are not billed.</Notice>
      ) : (
        creditShortfall(data, 'refresh') !== null && (
          <Notice tone="warning">{creditShortfall(data, 'refresh')}</Notice>
        )
      )}

      <BillingStats status={data} autoTopUpBelow={place === 'here' && !data.exempt} />

      {place === 'website' && (
        <Notice>
          Add credit or change automatic top-ups on the{' '}
          <a href={apiUrl('/settings/billing#billing')} target="_blank" rel="noopener noreferrer">
            PyQxel website
          </a>
          , signed in with the same account.
        </Notice>
      )}
      {/* An account that is never billed has nothing to pay. */}
      {place === 'here' && !data.closed_country && !data.exempt && (
        <>
          <TopUp status={data} />
          <AutoTopUpChoice status={data} />
          <p className="subtitle" style={{ color: 'var(--text-secondary)' }}>
            Paying means you agree to the <Link to="/terms">terms of service</Link>; unused credit
            is refundable, as the <Link to="/refunds">refund policy</Link> explains.
          </p>
        </>
      )}

      {data.refund_requests && !data.exempt && data.credit_usd >= 0.01 && (
        <RefundRequest credit={data.credit_usd} />
      )}
      <History entries={data.entries} />
    </Card>
  )
}

function BillingStats({
  status,
  autoTopUpBelow,
}: {
  status: BillingStatus
  /** Whether the automatic top-ups section is shown below, so no tile repeats it. */
  autoTopUpBelow: boolean
}) {
  const days = creditDays(status)
  const subscription = status.subscription
  return (
    <div className="stats">
      <Stat
        info="billingCredit"
        label="Credit"
        value={smallMoney(status.credit_usd)}
        detail={
          status.credit_usd < 0
            ? 'Owed; your next top-up repays it'
            : days !== null
              ? `About ${Math.floor(days).toLocaleString()} days at your recent pace`
              : undefined
        }
      />
      <Stat
        info="billingLast30Days"
        label="Last 30 days"
        value={smallMoney(status.last_30_days_usd)}
        detail={`${status.last_30_days_runs.toLocaleString()} ${status.last_30_days_runs === 1 ? 'refresh' : 'refreshes'}${status.exempt ? ', not billed' : ''}`}
      />
      {!subscription && !autoTopUpBelow && !status.exempt && (
        <Stat
          info="billingAutoTopUp"
          label="Automatic top-ups"
          value={status.auto_top_up?.enabled ? 'On' : 'Off'}
          detail={
            status.auto_top_up?.enabled
              ? `${smallMoney(status.auto_top_up.amount_usd)} when below ${smallMoney(status.auto_top_up.below_usd)}`
              : undefined
          }
        />
      )}
      {subscription && (
        <Stat
          info="billingSubscription"
          label="Subscription"
          value={subscription ? `Billed each ${INTERVAL_NAMES[subscription.interval]}` : 'None'}
          detail={
            subscription
              ? subscription.status === 'past_due'
                ? 'A payment failed; Stripe is retrying it'
                : subscription.cancels
                  ? `Ends ${dateTime(subscription.renews_at)}`
                  : subscription.renews_at
                    ? `Next bill ${dateTime(subscription.renews_at)}`
                    : undefined
              : undefined
          }
        />
      )}
    </div>
  )
}

function TopUp({ status }: { status: BillingStatus }) {
  const [cents, setCents] = useState(DEFAULT_TOP_UP_CENTS)
  const saved = Boolean(status.auto_top_up?.card)
  const [saveCard, setSaveCard] = useState(false)
  const charged = checkoutCents(cents, status)
  const fee = charged - cents
  const buy = useMutation({
    mutationFn: () => buyCredit(cents, saveCard && !saved),
    onSuccess: ({ url }) => window.location.assign(url),
  })
  return (
    <div className="stack" style={{ gap: 8 }}>
      <div className="heading-with-info">
        <h3>Add credit</h3>
        <InfoTip topic="billingTopUp" />
      </div>
      <PresetOrCustom
        label="Credit to add"
        presets={TOP_UP_PRESETS}
        value={cents}
        onChange={setCents}
        min={status.min_top_up_cents / 100}
        max={status.max_top_up_cents / 100}
        step={1}
        unit="dollars"
        scale={100}
      />
      <ReadMore
        more={
          <>
            A card issued outside the US costs Stripe {percent(status.international_fee_rate)} more,
            taken from the credit. Sales tax or VAT is added where PyQxel collects it, for the
            billing address you give Stripe.
          </>
        }
      >
        Any amount from {money(status.min_top_up_cents / 100, 'USD', 0)} to{' '}
        {money(status.max_top_up_cents / 100, 'USD', 0)}, plus Stripe’s fee: {money(fee / 100)} here
        ({percent(fee / charged)}), less on a larger top-up.
      </ReadMore>
      {!saved && (
        <span className="heading-with-info">
          <label className="checkbox">
            <input
              type="checkbox"
              checked={saveCard}
              onChange={(event) => setSaveCard(event.target.checked)}
            />
            Top up automatically: save my card and buy this again when my credit runs low
          </label>
          <InfoTip topic="billingAutoTopUp" />
        </span>
      )}
      <div>
        <button
          type="button"
          className="button primary"
          onClick={() => buy.mutate()}
          disabled={buy.isPending}
        >
          {buy.isPending
            ? 'Opening Stripe…'
            : `Pay ${money(charged / 100)} for ${money(cents / 100)} of credit`}
        </button>
      </div>
      {buy.error && <ErrorNotice error={buy.error} />}
    </div>
  )
}

/** Automatic top-ups on the card a top-up saved: when the credit falls below a chosen
 * amount, the same credit is bought again. Without a saved card, says how to save one. */
function AutoTopUpChoice({ status }: { status: BillingStatus }) {
  const queryClient = useQueryClient()
  const auto = status.auto_top_up
  const [below, setBelow] = useState(Math.round((auto?.below_usd ?? 2) * 100))
  const [amount, setAmount] = useState(
    auto?.amount_usd ? Math.round(auto.amount_usd * 100) : DEFAULT_TOP_UP_CENTS,
  )
  const charged = checkoutCents(amount, status)
  const refresh = () => queryClient.invalidateQueries({ queryKey: BILLING_QUERY_KEY })
  const change = useMutation({
    mutationFn: (enabled: boolean) => setAutoTopUp(enabled, below, amount),
    onSuccess: refresh,
  })
  const forget = useMutation({ mutationFn: forgetCard, onSuccess: refresh })
  const portal = useMutation({
    mutationFn: openBillingPortal,
    onSuccess: ({ url }) => window.location.assign(url),
  })
  const subscribed = status.subscription !== null && status.subscription !== undefined
  const paidBefore = status.entries.length > 0 || subscribed

  return (
    <div className="stack" style={{ gap: 8 }}>
      <div className="heading-with-info">
        <h3>Automatic top-ups</h3>
        <InfoTip topic="billingAutoTopUp" />
      </div>
      {auto?.error && <Notice tone="warning">{auto.error}</Notice>}
      {!auto?.card ? (
        <p className="subtitle" style={{ color: 'var(--text-secondary)' }}>
          Off. To turn them on, add credit above with “Top up automatically” checked: your card is
          saved, and refreshes never pause for lack of credit.
        </p>
      ) : (
        <>
          <p className="subtitle" style={{ color: 'var(--text-secondary)' }}>
            {auto.enabled ? 'On' : 'Off'}, with your {auto.card}. Each top-up adds Stripe’s fee on
            top, as a top-up by hand does.
            {auto.last_at ? ` Last tried ${dateTime(auto.last_at)}.` : ''}
          </p>
          <div className="filter-row" style={{ alignItems: 'flex-end', flexWrap: 'wrap' }}>
            <div className="field">
              <span>When credit falls below</span>
              <PresetOrCustom
                label="When credit falls below"
                presets={TOP_UP_BELOW_PRESETS}
                value={below}
                onChange={setBelow}
                min={1}
                max={100}
                step={1}
                unit="dollars"
                scale={100}
              />
            </div>
            <div className="field">
              <span>Add</span>
              <PresetOrCustom
                label="Credit each automatic top-up adds"
                presets={TOP_UP_PRESETS}
                value={amount}
                onChange={setAmount}
                min={status.min_top_up_cents / 100}
                max={status.max_top_up_cents / 100}
                step={1}
                unit="dollars"
                scale={100}
              />
            </div>
          </div>
          <p className="subtitle" style={{ color: 'var(--text-secondary)' }}>
            Each costs {money(charged / 100)}, of which Stripe’s fee is{' '}
            {money((charged - amount) / 100)} ({percent((charged - amount) / charged)}); a larger
            amount pays less in fees.
          </p>
          <div className="filter-row" style={{ flexWrap: 'wrap' }}>
            <button
              type="button"
              className="button"
              onClick={() => change.mutate(true)}
              disabled={change.isPending}
            >
              {auto.enabled ? 'Save changes' : 'Turn on'}
            </button>
            {auto.enabled && (
              <button
                type="button"
                className="button ghost"
                onClick={() => change.mutate(false)}
                disabled={change.isPending}
              >
                Turn off
              </button>
            )}
            <button
              type="button"
              className="button ghost"
              onClick={() => forget.mutate()}
              disabled={forget.isPending}
            >
              Forget my card
            </button>
          </div>
        </>
      )}
      {paidBefore && (
        <div>
          <button
            type="button"
            className="button ghost"
            onClick={() => portal.mutate()}
            disabled={portal.isPending}
          >
            {portal.isPending
              ? 'Opening Stripe…'
              : subscribed
                ? 'Manage billing and your subscription'
                : 'Receipts and invoices'}
          </button>
        </div>
      )}
      {change.error && <ErrorNotice error={change.error} />}
      {forget.error && <ErrorNotice error={forget.error} />}
      {portal.error && <ErrorNotice error={portal.error} />}
    </div>
  )
}

/** Asks PyQxel's owner, by an email the server sends, to refund the unused credit. Nothing
 * is typed, and where the email goes is never shown. */
function RefundRequest({ credit }: { credit: number }) {
  const [asking, setAsking] = useState(false)
  const send = useMutation({ mutationFn: requestRefund })
  return (
    <div className="stack" style={{ gap: 8 }}>
      <div className="heading-with-info">
        <h3>Refund</h3>
        <InfoTip topic="billingRefund" />
      </div>
      {send.isSuccess ? (
        <Notice>
          Your request to refund {smallMoney(send.data.credit_usd)} was sent. It is refunded to the
          card that paid within a few days, and automatic top-ups turn off then.
        </Notice>
      ) : asking ? (
        <div className="filter-row" style={{ alignItems: 'center', flexWrap: 'wrap' }}>
          <span>
            Ask for your {smallMoney(credit)} of unused credit back? Stripe’s fee is not refunded.
          </span>
          <button
            type="button"
            className="button primary"
            onClick={() => send.mutate()}
            disabled={send.isPending}
          >
            {send.isPending ? 'Sending…' : 'Send the request'}
          </button>
          <button type="button" className="button ghost" onClick={() => setAsking(false)}>
            Cancel
          </button>
        </div>
      ) : (
        <div>
          <button type="button" className="button ghost" onClick={() => setAsking(true)}>
            Request a refund of my unused credit
          </button>
        </div>
      )}
      {send.error && <ErrorNotice error={send.error} />}
    </div>
  )
}

const HISTORY_SHOWN = 10

function History({ entries }: { entries: BillingEntry[] }) {
  if (entries.length === 0) return null
  return (
    <div className="stack" style={{ gap: 6 }}>
      <div className="heading-with-info">
        <h3>History</h3>
        <InfoTip topic="billingHistory" />
      </div>
      <ul className="billing-history">
        {entries.slice(0, HISTORY_SHOWN).map((entry, index) => (
          <li key={`${entry.created_at}-${index}`}>
            <span>
              {ENTRY_NAMES[entry.kind]}
              <span style={{ color: 'var(--text-secondary)' }}>
                {' '}
                · {dateTime(entry.created_at)}
              </span>
            </span>
            <span>
              {entry.credit_usd !== 0 &&
                `${entry.credit_usd > 0 ? '+' : ''}${smallMoney(entry.credit_usd)} credit`}
              {entry.credit_usd !== 0 && entry.subscription_usd !== 0 && ', '}
              {entry.subscription_usd !== 0 && `${smallMoney(entry.subscription_usd)} billed`}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}
