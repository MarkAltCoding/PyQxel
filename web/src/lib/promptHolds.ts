// What a prompt built in the background was asked for, in a few lines: its accounts, their
// cash, and which count as untaxed, the notes, and the additional context; and where the
// form now differs. Hours can pass between building a prompt and using it, on another
// device too, and a wrong tax or cash setting would change real orders without a sign.

import type { PicksRequest, PortfolioSummary } from '../api/types'
import { listed, money } from './format'
import { horizonLabel, PICKS_KINDS, PICKS_RISKS } from './picks'

type NameOf = (portfolio: number) => string

/** The names of saved portfolios, for `promptHolds` and `promptDifferences`. */
export const portfolioNames =
  (portfolios: readonly PortfolioSummary[]): NameOf =>
  (portfolio) =>
    portfolios.find((p) => p.portfolio === portfolio)?.name ?? `Portfolio ${portfolio}`

const NOTE_CHARS = 140

const dollars = (value: number) => money(value, 'USD', Number.isInteger(value) ? 0 : 2)

const splitMoney = (asked: PicksRequest) => Object.keys(asked.amount_by_portfolio ?? {}).length > 0

const shown = (asked: PicksRequest) => asked.holdings_portfolios ?? []

const untaxed = (asked: PicksRequest, portfolio: number) =>
  Boolean(asked.untaxed_account) || (asked.untaxed_portfolios ?? []).includes(portfolio)

/** An account's own cash (a rebuild) or new money, or null when it is not split among the
 * accounts. */
function accountDollars(asked: PicksRequest, portfolio: number): number | null {
  const by = asked.rebuild ? asked.cash_by_portfolio : asked.amount_by_portfolio
  if (by && Object.keys(by).length > 0) return Number(by[String(portfolio)] ?? 0)
  return asked.rebuild && shown(asked).length === 1 ? (asked.cash_available ?? 0) : null
}

/** What `asked` holds, a line for each account and part, for someone checking it. */
export function promptHolds(
  asked: PicksRequest,
  nameOf: NameOf,
): { label: string; value: string }[] {
  const kind = asked.rebuild ? 'cash to trade' : 'new money'
  const lines = shown(asked).map((portfolio) => {
    const amount = accountDollars(asked, portfolio)
    return {
      label: nameOf(portfolio),
      value: listed([
        untaxed(asked, portfolio) ? 'sales tax-free' : 'sales taxed',
        ...(amount !== null ? [`${dollars(amount)} ${kind}`] : []),
      ]),
    }
  })
  const amount = asked.profile?.amount ?? 0
  if (!asked.rebuild && !splitMoney(asked))
    lines.push({
      label: 'New money',
      value:
        (amount > 0 ? dollars(amount) : 'no amount, percentages only') +
        (shown(asked).length === 0 && asked.untaxed_account ? ', sales tax-free' : ''),
    })
  const notes = asked.profile?.notes?.trim()
  lines.push({
    label: 'Your notes',
    value: notes
      ? `“${notes.length > NOTE_CHARS ? `${notes.slice(0, NOTE_CHARS).trimEnd()}…` : notes}”`
      : 'none',
  })
  lines.push({
    label: 'Additional context',
    value: asked.extra_context?.trim() ? 'included' : 'none',
  })
  return lines
}

const same = (a: readonly unknown[], b: readonly unknown[]) =>
  a.length === b.length && a.every((item) => b.includes(item))

/** Where the form as it is `now` differs from what a prompt was `asked` with, each as a
 * short phrase; empty when nothing that changes the picks does. */
export function promptDifferences(
  asked: PicksRequest,
  now: PicksRequest,
  nameOf: NameOf,
): string[] {
  const found: string[] = []
  const differ = (name: string, before: string, after: string) => {
    if (before !== after) found.push(`${name} (${after} now)`)
  }
  const profile = asked.profile ?? {}
  const next = now.profile ?? {}
  const period = (horizon: typeof profile.horizon) =>
    horizonLabel({
      years: horizon?.years ?? 0,
      months: horizon?.months ?? 0,
      weeks: horizon?.weeks ?? 0,
    })
  differ('the holding period', period(profile.horizon), period(next.horizon))
  const risk = (value: typeof profile.risk_tolerance) =>
    (PICKS_RISKS.find((r) => r.value === (value ?? 'unset'))?.label ?? 'Not set').toLowerCase()
  differ('the risk', risk(profile.risk_tolerance), risk(next.risk_tolerance))
  const kinds = (value: typeof profile.asset_types) =>
    (PICKS_KINDS.find((k) => k.value === (value?.[0] ?? ''))?.label ?? 'Stocks and ETFs').replace(
      /^Stocks/,
      'stocks',
    )
  differ('the kinds of security', kinds(profile.asset_types), kinds(next.asset_types))
  if (!same(shown(asked), shown(now)))
    found.push(`the accounts shown (${listed(shown(now).map(nameOf)) || 'none'} now)`)
  if (Boolean(asked.rebuild) !== Boolean(now.rebuild))
    found.push(`rebuilding (${now.rebuild ? 'on' : 'off'} now)`)
  const taxes = (on: boolean) => (on ? 'tax-free' : 'taxed')
  for (const portfolio of shown(asked).filter((n) => shown(now).includes(n))) {
    const name = nameOf(portfolio)
    differ(`sales in ${name}`, taxes(untaxed(asked, portfolio)), taxes(untaxed(now, portfolio)))
    if (Boolean(asked.rebuild) !== Boolean(now.rebuild)) continue
    const before = accountDollars(asked, portfolio)
    const after = accountDollars(now, portfolio)
    if (before !== null && after !== null)
      differ(`${asked.rebuild ? 'cash' : 'new money'} in ${name}`, dollars(before), dollars(after))
  }
  if (shown(asked).length === 0 && shown(now).length === 0)
    differ(
      'sales of the new money',
      taxes(Boolean(asked.untaxed_account)),
      taxes(Boolean(now.untaxed_account)),
    )
  if (!asked.rebuild && !now.rebuild && !(splitMoney(asked) && splitMoney(now)))
    differ('the amount', dollars(profile.amount ?? 0), dollars(next.amount ?? 0))
  if ((profile.notes?.trim() ?? '') !== (next.notes?.trim() ?? '')) found.push('your notes')
  if ((asked.extra_context?.trim() ?? '') !== (now.extra_context?.trim() ?? ''))
    found.push('the additional context')
  if (!same(asked.added_symbols ?? [], now.added_symbols ?? [])) found.push('the added tickers')
  if (Boolean(asked.whole_screener) !== Boolean(now.whole_screener))
    found.push(`the whole screener (${now.whole_screener ? 'on' : 'off'} now)`)
  const rest: [string, keyof typeof profile][] = [
    ['selling at the end', 'sell_at_end'],
    ['new picks each period', 'recurring'],
    ['how weights are chosen', 'weights'],
    ['who sizes the stocks', 'sizing'],
    ['skipping small trades', 'skip_small_trades'],
  ]
  const defaults: Record<string, unknown> = {
    sell_at_end: true,
    recurring: false,
    weights: 'ideal',
    skip_small_trades: false,
  }
  for (const [name, key] of rest)
    if ((profile[key] ?? defaults[key] ?? null) !== (next[key] ?? defaults[key] ?? null))
      found.push(name)
  if (Boolean(asked.web_search) !== Boolean(now.web_search))
    found.push(`web search (${now.web_search ? 'on' : 'off'} now)`)
  return found
}
