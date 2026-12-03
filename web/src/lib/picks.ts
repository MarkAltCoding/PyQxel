// What Claude's Picks are tailored to, as the form holds it, kept with the account so it
// need not be entered again; and the shared names of the picks' queries.

import type { PicksBenchmark, PicksProfile } from '../api/types'
import { listed } from './format'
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

/** The form's fields, numbers as typed. */
export interface PicksForm {
  years: string
  months: string
  weeks: string
  risk: PicksRisk
  amount: string
  sizing: PicksSizing
  weights: PicksWeights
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
  /** Cash in those accounts to trade with, besides money-market funds, in dollars as typed. */
  cash: string
  /** Whether the picks are bought in an account whose sales owe no tax, such as a Roth IRA. */
  untaxed: boolean
  /** Whether orders are shown in dollars, where the money is known, or percentages. */
  units: PicksUnits
  /** Whether a first pass weighs every security in the screener, not only its leaders. */
  wholeScreener: boolean
  /** Securities that first pass names for the main pass. */
  shortlist: number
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
  kinds: '',
  notes: '',
  holdings: [],
  added: [],
  addedFirst: true,
  sellAtEnd: true,
  recurring: false,
  rebuild: false,
  cash: '',
  untaxed: false,
  units: 'dollars',
  wholeScreener: false,
  shortlist: 300,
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
      kinds: kept.kinds === 'stock' || kept.kinds === 'etf' ? kept.kinds : '',
      notes: text(kept.notes, ''),
      holdings: Array.isArray(kept.holdings)
        ? kept.holdings.filter((n): n is number => Number.isInteger(n) && n >= 1 && n <= 5)
        : [],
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
      cash: text(kept.cash, ''),
      untaxed: kept.untaxed === true,
      units: kept.units === 'percent' ? 'percent' : 'dollars',
      wholeScreener: kept.wholeScreener === true,
      shortlist: SHORTLIST_CHOICES.includes(kept.shortlist as (typeof SHORTLIST_CHOICES)[number])
        ? (kept.shortlist as number)
        : DEFAULT_SHORTLIST,
    }
  } catch {
    return DEFAULT_PICKS_FORM
  }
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
