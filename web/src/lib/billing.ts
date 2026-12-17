// Paying for the nightly refresh: the top-ups Settings offers, automatic ones on a saved
// card, and what Stripe's fees take from each.

import type { BillingInterval, BillingStatus } from '../api/types'
import { isNativeApp } from './native'

export const BILLING_QUERY_KEY = ['billing'] as const

/** The usual top-ups, in cents; any amount from the server's minimum to its maximum works. */
export const TOP_UP_PRESETS: readonly { value: number; label: string }[] = [
  { value: 500, label: '$5' },
  { value: 1000, label: '$10' },
  { value: 2000, label: '$20' },
  { value: 5000, label: '$50' },
]

/** $20 of credit: Stripe's fee is $0.91 (4.6%), against $0.61 (6.1%) on $10 and $0.46 (9.2%) on $5. */
export const DEFAULT_TOP_UP_CENTS = 2000

export const INTERVAL_NAMES: Record<BillingInterval, string> = {
  week: 'week',
  month: 'month',
  year: 'year',
}

/** The credit below which an automatic top-up may be made, in cents. */
export const TOP_UP_BELOW_PRESETS: readonly { value: number; label: string }[] = [
  { value: 200, label: '$2' },
  { value: 500, label: '$5' },
  { value: 1000, label: '$10' },
]

/** Stripe's fee on one card payment of `cents`, in cents. */
export function cardFee(cents: number, status: BillingStatus): number {
  return status.card_fee_cents + cents * status.card_fee_rate
}

/** The share of a payment of `cents` that Stripe's fee takes: 0.09 for 9%. */
export function feeShare(cents: number, status: BillingStatus): number {
  return cents > 0 ? cardFee(cents, status) / cents : 0
}

/** What buying `creditCents` of credit charges: the credit plus Stripe's fee on the whole
 * payment, which the user pays so it costs PyQxel nothing. Matches the server's
 * `app/billing/fees.py: checkout_cents`. */
export function checkoutCents(creditCents: number, status: BillingStatus): number {
  return Math.ceil((creditCents + status.card_fee_cents) / (1 - status.card_fee_rate))
}

/** Days the credit lasts at the last 30 days' pace, or null when nothing has been spent. */
export function creditDays(status: BillingStatus): number | null {
  const perDay = status.last_30_days_usd / 30
  if (perDay <= 0 || status.credit_usd <= 0) return null
  return status.credit_usd / perDay
}

/** Why a run the user is about to start or schedule would go past their credit, or `null`
 * when it is covered: a subscription bills it, the account is not billed, or the credit
 * covers what such a run is expected to cost. The server will not start a run the credit
 * does not cover, and stops one that reaches the credit, so this warns before it happens. */
export function creditShortfall(
  status: BillingStatus | undefined,
  run: 'refresh' | 'picks',
): string | null {
  if (!status || !status.enabled || status.exempt) return null
  const covered = run === 'refresh' ? status.can_refresh : status.can_make_scheduled_picks
  if (covered) return null
  const expected = (run === 'refresh' ? status.next_refresh_usd : status.scheduled_picks_usd) ?? 0
  const credit = Math.max(status.credit_usd ?? 0, 0)
  const what = run === 'refresh' ? 'Your next screener refresh' : 'A run of scheduled picks'
  return `${what} is expected to cost up to ${dollars(expected)} of PyQxel’s server time, more than your ${dollars(credit)} of credit, so it will not run until you add credit or turn on automatic top-ups under Billing. PyQxel never runs past your credit: a run that reaches it is stopped there.`
}

/** Dollars as a person reads a small bill: "4¢" under a dollar, else "$1.25". */
function dollars(value: number): string {
  return value > 0 && value < 0.995 ? `${Math.ceil(value * 100)}¢` : `$${value.toFixed(2)}`
}

/** Where this build lets the user pay: on Stripe's pages from a browser, through a link
 * to the website from the native app, and nowhere from an App Store build, whose rules
 * forbid pointing to purchases outside the store (the build sets VITE_APP_UPDATES=off). */
export function paymentPlace(): 'here' | 'website' | 'none' {
  if (!isNativeApp()) return 'here'
  return import.meta.env.VITE_APP_UPDATES === 'off' ? 'none' : 'website'
}
