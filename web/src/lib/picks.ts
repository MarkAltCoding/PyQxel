// What Claude's Picks are tailored to, as the form holds it, kept with the account so it
// need not be entered again; and the shared names of the picks' queries.

import type {
  PicksBenchmark,
  PicksCheck,
  PickSell,
  PicksHolding,
  PicksProfile,
  PicksReport,
  PicksResponse,
  PicksScope,
  PortfolioSummary,
} from '../api/types'
import { UNTAXED_SALES } from './accounts'
import { listed, shortDate } from './format'
import { readStored, writeStored } from './storage'

/** The query holding the account's newest picks, which the screener's filter also reads. */
export const LATEST_PICKS_KEY = ['picks', 'latest'] as const
/** The query holding the account's stored lists of picks. */
export const PICKS_LIST_KEY = ['picks', 'list'] as const

export type PicksRisk = NonNullable<PicksProfile['risk_tolerance']> | 'unset'
export type PicksKinds = '' | 'stock' | 'etf'
/** Whether the picks are sized for an amount of money or in percentages alone. */
export type PicksSizing = 'amount' | 'percent'
export type PicksWeights = NonNullable<PicksProfile['weights']>
/** Who sets the stocks' weights: the app by risk, Claude, or (`auto`) the API's default,
 * which is by risk for a recurring list and Claude's otherwise. */
export type PicksStockSizing = 'auto' | 'claude' | 'risk'

/** Who sets the stocks' weights for the form as it stands, `auto` resolved. */
export function stockSizingOf(form: PicksForm): 'claude' | 'risk' {
  if (form.stockSizing !== 'auto') return form.stockSizing
  return !form.sellAtEnd && form.recurring ? 'risk' : 'claude'
}

/** Whether the form can ask to skip small trades: sizing by risk makes them only when it
 * rebuilds a portfolio, and clean steps of 5% make none so small. */
export function canSkipSmallTrades(form: PicksForm): boolean {
  return (
    form.rebuild &&
    form.holdings.length > 0 &&
    stockSizingOf(form) === 'risk' &&
    form.weights !== 'clean'
  )
}

/** The form's fields, numbers as typed. */
export interface PicksForm {
  years: string
  months: string
  weeks: string
  risk: PicksRisk
  amount: string
  sizing: PicksSizing
  weights: PicksWeights
  /** Who sets the stocks' weights; `auto` until the person chooses. */
  stockSizing: PicksStockSizing
  /** Whether a rebuild leaves out the small trades that sizing by risk alone makes. */
  skipSmallTrades: boolean
  kinds: PicksKinds
  notes: string
  /** Saved portfolios whose holdings Claude is shown; none by default. */
  holdings: number[]
  /** Tickers weighed along with the screener's leaders, upper case. */
  added: string[]
  /** Whether the added tickers' data comes before that of Claude's 25 likeliest picks. */
  addedFirst: boolean
  /** Whether everything is sold by the end of the holding period. */
  sellAtEnd: boolean
  /** Whether new picks will be made each period; asked only when not selling at the end. */
  recurring: boolean
  /** Whether the portfolios in `holdings` are rebuilt into the picks, with sell orders. */
  rebuild: boolean
  /** Whether the rebuilt portfolios' saved holdings keep in step with the list made. */
  followPortfolio: boolean
  /** Cash in those accounts to trade with, besides money-market funds, in dollars as typed. */
  cash: string
  /** With two or more portfolios rebuilt: each one's cash to trade, by portfolio number. */
  cashBy: Record<string, string>
  /** With two or more portfolios and new money: each one's new money, by portfolio number. */
  amountBy: Record<string, string>
  /** Whether new money is entered for each account (`true`) or as one combined amount. */
  splitAmount: boolean
  /** Whether the picks are bought in an account whose sales owe no tax, such as a Roth IRA. */
  untaxed: boolean
  /** Portfolios whose sales count as untaxed for the next list alone, whatever their
   * account type says; cleared once that list is saved (`withoutListTicks`). */
  untaxedNow: number[]
  /** The background run (when it was asked for) whose list `untaxedNow` is for, so the
   * ticks end when that list is saved with no browser open; empty while there is none. */
  untaxedRun: string
  /** Whether orders are shown in dollars, where the money is known, or percentages. */
  units: PicksUnits
  /** Whether a first pass weighs every security in the screener, not only its leaders. */
  wholeScreener: boolean
  /** Securities that first pass names for the main pass. */
  shortlist: number
  /** Whether the list gets automatic checks each trading evening once it is made. */
  automaticChecks: boolean
}

/** The shortlist sizes offered, as the API allows (50 to 400); 300 by default. */
export const SHORTLIST_CHOICES = [150, 300, 400] as const
export const DEFAULT_SHORTLIST = 300

/** How the orders' sizes are shown. */
export type PicksUnits = 'dollars' | 'percent'

export const DEFAULT_PICKS_FORM: PicksForm = {
  years: '1',
  months: '',
  weeks: '',
  risk: 'unset',
  amount: '',
  sizing: 'amount',
  weights: 'ideal',
  stockSizing: 'auto',
  skipSmallTrades: false,
  kinds: '',
  notes: '',
  holdings: [],
  added: [],
  addedFirst: true,
  sellAtEnd: true,
  recurring: false,
  rebuild: false,
  followPortfolio: false,
  cash: '',
  cashBy: {},
  amountBy: {},
  splitAmount: true,
  untaxed: false,
  untaxedNow: [],
  untaxedRun: '',
  units: 'dollars',
  wholeScreener: false,
  shortlist: 300,
  automaticChecks: false,
}

const KEY = 'pyqxel.picksProfile'

/** The longest holding period, in years, as the API allows. */
export const MAX_HORIZON_YEARS = 60

/** Most tickers that may be added to one list's candidates, as the API allows. */
export const MAX_ADDED_SYMBOLS = 25

/** A ticker as the API takes one. */
const TICKER = /^[A-Z0-9][A-Z0-9.-]{0,15}$/

const RISKS: PicksRisk[] = ['unset', 'conservative', 'moderate', 'aggressive']

export function storedPicksForm(): PicksForm {
  try {
    const kept = JSON.parse(readStored(KEY) ?? 'null') as Partial<PicksForm> | null
    if (!kept || typeof kept !== 'object') return DEFAULT_PICKS_FORM
    const text = (value: unknown, fallback: string) =>
      typeof value === 'string' ? value : fallback
    return {
      years: text(kept.years, ''),
      months: text(kept.months, ''),
      weeks: text(kept.weeks, ''),
      risk: RISKS.includes(kept.risk as PicksRisk) ? (kept.risk as PicksRisk) : 'unset',
      amount: text(kept.amount, ''),
      sizing: kept.sizing === 'percent' ? 'percent' : 'amount',
      weights: kept.weights === 'clean' ? 'clean' : 'ideal',
      stockSizing:
        kept.stockSizing === 'claude' || kept.stockSizing === 'risk' ? kept.stockSizing : 'auto',
      skipSmallTrades: kept.skipSmallTrades === true,
      kinds: kept.kinds === 'stock' || kept.kinds === 'etf' ? kept.kinds : '',
      notes: text(kept.notes, ''),
      holdings: portfolioNumbers(kept.holdings),
      added: Array.isArray(kept.added)
        ? [
            ...new Set(
              kept.added
                .filter((s): s is string => typeof s === 'string' && TICKER.test(s.toUpperCase()))
                .map((s) => s.toUpperCase()),
            ),
          ].slice(0, MAX_ADDED_SYMBOLS)
        : [],
      addedFirst: kept.addedFirst !== false,
      sellAtEnd: kept.sellAtEnd !== false,
      recurring: kept.recurring === true,
      rebuild: kept.rebuild === true,
      followPortfolio: kept.followPortfolio === true,
      cash: text(kept.cash, ''),
      cashBy: typedByPortfolio(kept.cashBy),
      amountBy: typedByPortfolio(kept.amountBy),
      splitAmount: kept.splitAmount !== false,
      untaxed: kept.untaxed === true,
      untaxedNow: portfolioNumbers(kept.untaxedNow),
      untaxedRun: text(kept.untaxedRun, ''),
      units: kept.units === 'percent' ? 'percent' : 'dollars',
      wholeScreener: kept.wholeScreener === true,
      shortlist: SHORTLIST_CHOICES.includes(kept.shortlist as (typeof SHORTLIST_CHOICES)[number])
        ? (kept.shortlist as number)
        : DEFAULT_SHORTLIST,
      automaticChecks: kept.automaticChecks === true,
    }
  } catch {
    return DEFAULT_PICKS_FORM
  }
}

/** `form` with the choices meant for one list alone cleared, once that list is saved. */
export const withoutListTicks = (form: PicksForm): PicksForm => ({
  ...form,
  untaxedNow: [],
  untaxedRun: '',
})

/** Portfolio numbers as stored: only whole numbers from 1 to 5 are kept. */
function portfolioNumbers(value: unknown): number[] {
  return Array.isArray(value)
    ? value.filter((n): n is number => Number.isInteger(n) && n >= 1 && n <= 5)
    : []
}

/** Dollars typed for each portfolio, as stored: only portfolio numbers and text are kept. */
function typedByPortfolio(value: unknown): Record<string, string> {
  if (!value || typeof value !== 'object') return {}
  return Object.fromEntries(
    Object.entries(value as Record<string, unknown>).filter(
      ([key, typed]) => /^[1-5]$/.test(key) && typeof typed === 'string',
    ),
  ) as Record<string, string>
}

/** Typed dollars as a number, 0 when blank, negative, or not a number. */
export function typedDollars(text: string | undefined): number {
  const value = Number(text ?? '')
  return Number.isFinite(value) && value > 0 ? value : 0
}

export function storePicksForm(form: PicksForm): void {
  writeStored(KEY, JSON.stringify(form))
}

/** A typed count as a whole number, zero when blank; NaN when it is not one. */
const count = (text: string): number => (text.trim() === '' ? 0 : Number(text))

/** The holding period typed, in whole years, months, and weeks. */
export function horizonOf(form: PicksForm): { years: number; months: number; weeks: number } {
  return { years: count(form.years), months: count(form.months), weeks: count(form.weeks) }
}

/** A holding period in weeks, a month taken as 52/12 of them. */
export function horizonWeeks(horizon: { years: number; months: number; weeks: number }): number {
  return horizon.years * 52 + (horizon.months * 52) / 12 + horizon.weeks
}

/** Holding periods up to a quarter, for which a screener a few sessions old is worth
 * refreshing before picks are made, as the server's `SHORT_HORIZON_WEEKS` says. */
const SHORT_HORIZON_WEEKS = 13
/** Sessions behind before a short holding period is told to refresh more often. */
const REFRESH_SOONER_SHORT = 3
/** Sessions behind, about two weeks, before any holding period is. */
const REFRESH_SOONER_ANY = 10

/** What the form says when the screener's prices are older than the last close, and
 * whether to suggest refreshing it more often for this holding period; null when they are
 * the latest closes. */
export function oldPricesAdvice(
  asOf: string | null | undefined,
  behind: number | null | undefined,
  weeks: number,
): { text: string; refresh: boolean } | null {
  if (!asOf || !behind || behind <= 0) return null
  const short = weeks > 0 && weeks <= SHORT_HORIZON_WEEKS
  const refresh = (short && behind >= REFRESH_SOONER_SHORT) || behind >= REFRESH_SOONER_ANY
  const days = behind === 1 ? 'trading day' : 'trading days'
  let text = `Your screener’s prices are from ${shortDate(asOf)}, ${behind} ${days} before the last close. Claude would weigh its figures as of then; each pick’s order is moved to its latest price.`
  if (refresh)
    text += short
      ? ' For a holding period this short, refresh your screener more often, ideally the evening before you make picks.'
      : ' Refresh your screener more often, so picks weigh recent figures.'
  return { text, refresh }
}

/** Why the holding period typed cannot be used, or null when it can: it is any mix of
 * whole years, months, and weeks, from one week to sixty years. */
export function horizonProblem(form: PicksForm): string | null {
  const { years, months, weeks } = horizonOf(form)
  const parts = [years, months, weeks]
  if (parts.some((part) => !Number.isInteger(part) || part < 0)) {
    return 'Enter whole numbers of years, months, and weeks.'
  }
  const total = years * 52.18 + months * (52.18 / 12) + weeks
  if (total < 1) return 'Hold for at least one week.'
  if (total > MAX_HORIZON_YEARS * 52.18) return `Hold for at most ${MAX_HORIZON_YEARS} years.`
  return null
}

/** The holding period in words, as the API writes it: "1 year, 6 months, and 2 weeks". */
export function horizonLabel(horizon: { years: number; months: number; weeks: number }): string {
  const part = (amount: number, unit: string) =>
    amount ? [`${amount} ${unit}${amount === 1 ? '' : 's'}`] : []
  return listed([
    ...part(horizon.years, 'year'),
    ...part(horizon.months, 'month'),
    ...part(horizon.weeks, 'week'),
  ])
}

/** The profile the API takes for the form's fields. */
export function profileOf(form: PicksForm): PicksProfile {
  return {
    horizon: horizonOf(form),
    risk_tolerance: form.risk === 'unset' ? null : form.risk,
    amount:
      form.sizing === 'amount' && form.amount.trim() && Number(form.amount) > 0
        ? Number(form.amount)
        : null,
    weights: form.weights,
    sizing: form.stockSizing === 'auto' ? null : form.stockSizing,
    skip_small_trades: canSkipSmallTrades(form) && form.skipSmallTrades,
    asset_types: form.kinds ? [form.kinds] : [],
    notes: form.notes.trim() || null,
    sell_at_end: form.sellAtEnd,
    recurring: !form.sellAtEnd && form.recurring,
  }
}

/** The benchmark lists of picks are compared with, remembered for this account. */
export const PICKS_BENCHMARKS: { value: PicksBenchmark; label: string }[] = [
  { value: 'SPY', label: 'S&P 500' },
  { value: 'QQQ', label: 'Nasdaq-100' },
  { value: 'DIA', label: 'Dow' },
  { value: 'IWM', label: 'Small caps' },
  { value: 'VTI', label: 'Total market' },
]

const BENCHMARK_KEY = 'pyqxel.picksBenchmark'

export function storedPicksBenchmark(): PicksBenchmark {
  const stored = readStored(BENCHMARK_KEY)
  return PICKS_BENCHMARKS.find((option) => option.value === stored)?.value ?? 'SPY'
}

export function storePicksBenchmark(benchmark: PicksBenchmark): void {
  writeStored(BENCHMARK_KEY, benchmark === 'SPY' ? null : benchmark)
}

/** What a rebuild's performance counts, as the choice shows it. */
export const PICKS_SCOPES: { value: PicksScope; label: string }[] = [
  { value: 'portfolio', label: 'Whole portfolio' },
  { value: 'picks', label: 'Claude’s picks only' },
]

const SCOPE_KEY = 'pyqxel.picksScope'

export function storedPicksScope(): PicksScope {
  return readStored(SCOPE_KEY) === 'picks' ? 'picks' : 'portfolio'
}

export function storePicksScope(scope: PicksScope): void {
  writeStored(SCOPE_KEY, scope === 'portfolio' ? null : scope)
}

const SCOPE_OTHERS_KEY = 'pyqxel.picksScopeOthers'

/** The lists chosen apart, measured in the other scope than the one for all. */
export function storedScopeOthers(): string[] {
  try {
    const stored: unknown = JSON.parse(readStored(SCOPE_OTHERS_KEY) ?? '[]')
    return Array.isArray(stored) ? stored.filter((id) => typeof id === 'string') : []
  } catch {
    return []
  }
}

export function storeScopeOthers(ids: string[]): void {
  writeStored(SCOPE_OTHERS_KEY, ids.length ? JSON.stringify(ids) : null)
}

/** The scope one list is measured in: the one for all, or the other when it is chosen
 * apart. */
export function scopeOf(id: string, scope: PicksScope, others: readonly string[]): PicksScope {
  if (!others.includes(id)) return scope
  return scope === 'portfolio' ? 'picks' : 'portfolio'
}

/** `others` after one list is set to `next`: chosen apart only when it differs from the
 * scope for all. */
export function withListScope(
  others: readonly string[],
  id: string,
  next: PicksScope,
  scope: PicksScope,
): string[] {
  const rest = others.filter((other) => other !== id)
  return next === scope ? rest : [...rest, id]
}

const NEXT_OPEN_KEY = 'pyqxel.picksNextOpen'

/** The lists whose performance counts the move to the open after their period, each
 * chosen on its own performance card. */
export function storedNextOpen(): string[] {
  try {
    const stored: unknown = JSON.parse(readStored(NEXT_OPEN_KEY) ?? '[]')
    return Array.isArray(stored) ? stored.filter((id) => typeof id === 'string') : []
  } catch {
    return []
  }
}

/** `ids` with one list's choice set to `on`, stored. */
export function storeNextOpen(ids: readonly string[], id: string, on: boolean): string[] {
  const next = [...ids.filter((other) => other !== id), ...(on ? [id] : [])]
  writeStored(NEXT_OPEN_KEY, next.length ? JSON.stringify(next) : null)
  return next
}

/** The holdings a rebuild neither sells nor buys more of, so the list names them: those
 * that could not be priced, and (in lists made before every left-out holding was sold)
 * those too small a part of the portfolio for an order. Money-market funds are the cash
 * and are never listed. */
export function keptHoldings(
  report: Pick<PicksReport, 'picks' | 'sells'>,
  holdings: readonly PicksHolding[],
): { unpriced: string[]; small: string[] } {
  const named = new Set([
    ...report.picks.map((pick) => pick.symbol),
    ...(report.sells ?? []).map((sell) => sell.symbol),
  ])
  const left = holdings.filter((holding) => !holding.money_market && !named.has(holding.symbol))
  return {
    unpriced: left.filter((holding) => holding.value == null).map((holding) => holding.symbol),
    small: left.filter((holding) => holding.value != null).map((holding) => holding.symbol),
  }
}

/** When to place a rebuild's sales and buys: the market sales at the open, then the buys
 * their money pays for once they fill; a limit sale left is one whose money no buy needs
 * (the server makes every other a market sale), so it may wait for its price. */
export function sellsNote(sells: readonly Pick<PickSell, 'order_type'>[]): string {
  const limits = sells.some((sell) => sell.order_type === 'limit')
  const markets = sells.some((sell) => sell.order_type !== 'limit')
  const first = markets
    ? 'Place the market sales first, at the open; once they fill, place the buys, which their money pays for.'
    : 'The cash on hand pays for the buys, so they need not wait for the sales.'
  return limits && markets
    ? `${first} The limit sales’ money is not needed for the buys, so they can wait for their price.`
    : limits
      ? `${first} The limit sales can wait for their price.`
      : first
}

/** What the form's money and accounts choices come to, given the saved portfolios that
 * hold something (`withHoldings`): shared by the form's cards and the request they make. */
export function picksMoney(form: PicksForm, withHoldings: PortfolioSummary[]) {
  const shownHoldings = form.holdings.filter((n) => withHoldings.some((p) => p.portfolio === n))
  // Rebuilding needs a portfolio to rebuild; the amount is then the portfolio's value.
  const rebuilding = form.rebuild && shownHoldings.length > 0
  // Each shown portfolio's sales count as untaxed when its saved account type says so,
  // or when it is ticked here for this list alone.
  const savedUntaxed = (n: number) => {
    const type = withHoldings.find((p) => p.portfolio === n)?.account_type
    return type != null && UNTAXED_SALES.has(type)
  }
  const untaxedPortfolios = shownHoldings.filter(
    (n) => savedUntaxed(n) || form.untaxedNow.includes(n),
  )
  // Two or more portfolios are planned for each account apart: rebuilt with each one's
  // cash, or given each one's new money unless one combined amount is chosen.
  const several = shownHoldings.length >= 2
  const cashByAccount = rebuilding && several
  const moneyByAccount = !rebuilding && several && form.sizing === 'amount' && form.splitAmount
  const newMoney = shownHoldings.reduce((sum, n) => sum + typedDollars(form.amountBy[n]), 0)
  return {
    shownHoldings,
    rebuilding,
    savedUntaxed,
    untaxedPortfolios,
    several,
    cashByAccount,
    moneyByAccount,
    newMoney,
  }
}

/** Least share of the money in cash worth a word: less is what whole shares leave over. */
const CASH_WORTH_SAYING = 0.02

/**
 * The share of the money the last list, `picks`, left in cash, with what its `checks`
 * advised after it; null for less than {@link CASH_WORTH_SAYING}, and for a list whose
 * cash says nothing of what is held now: one that did not rebuild a portfolio, or that
 * sells everything at its end.
 */
export function cashLeft(
  picks: PicksResponse | null | undefined,
  checks: readonly PicksCheck[] = [],
): number | null {
  if (!picks?.context.rebuild || picks.context.profile.sell_at_end) return null
  const held = new Map(picks.report.picks.map((pick) => [pick.symbol, pick.weight]))
  const oldestFirst = [...checks].sort((a, b) => a.created_at.localeCompare(b.created_at))
  for (const check of oldestFirst) {
    for (const advice of check.advice ?? []) {
      const had = held.get(advice.symbol)
      if (had === undefined) continue
      if (advice.action === 'sell') held.set(advice.symbol, 0)
      else if (advice.action === 'trim' && advice.target_weight != null)
        held.set(advice.symbol, Math.min(had, advice.target_weight))
    }
    for (const buy of check.buys ?? [])
      held.set(buy.symbol, (held.get(buy.symbol) ?? 0) + buy.weight)
  }
  const cash = 1 - [...held.values()].reduce((sum, weight) => sum + weight, 0)
  return cash >= CASH_WORTH_SAYING ? cash : null
}

/** The result of {@link picksMoney}. */
export type PicksMoney = ReturnType<typeof picksMoney>

/** The risk tolerances offered. */
export const PICKS_RISKS: { value: PicksRisk; label: string }[] = [
  { value: 'unset', label: 'Not set' },
  { value: 'conservative', label: 'Conservative' },
  { value: 'moderate', label: 'Moderate' },
  { value: 'aggressive', label: 'Aggressive' },
]

/** The kinds of security the picks may be chosen from. */
export const PICKS_KINDS: { value: PicksKinds; label: string }[] = [
  { value: '', label: 'Stocks and ETFs' },
  { value: 'stock', label: 'Stocks only' },
  { value: 'etf', label: 'ETFs only' },
]
