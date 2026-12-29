import { describe, expect, it } from 'vitest'
import type { PicksCheck, PicksHolding, PicksReport, PicksResponse } from '../api/types'
import {
  cashLeft,
  DEFAULT_PICKS_FORM,
  horizonLabel,
  horizonOf,
  horizonWeeks,
  oldPricesAdvice,
  horizonProblem,
  keptHoldings,
  sellsNote,
  profileOf,
  storedPicksForm,
  storePicksForm,
  storedNextOpen,
  storeNextOpen,
  type PicksForm,
} from './picks'

const form = (fields: Partial<PicksForm>): PicksForm => ({
  ...DEFAULT_PICKS_FORM,
  years: '',
  ...fields,
})

describe('the holding period', () => {
  it('is any mix of years, months, and weeks', () => {
    expect(horizonOf(form({ years: '1', months: '6', weeks: '2' }))).toEqual({
      years: 1,
      months: 6,
      weeks: 2,
    })
    expect(horizonLabel({ years: 1, months: 6, weeks: 2 })).toBe('1 year, 6 months, and 2 weeks')
    expect(horizonLabel({ years: 0, months: 0, weeks: 1 })).toBe('1 week')
    expect(horizonLabel({ years: 2, months: 0, weeks: 3 })).toBe('2 years and 3 weeks')
  })

  it('runs from one week to sixty years, in whole numbers', () => {
    expect(horizonProblem(form({ weeks: '1' }))).toBeNull()
    expect(horizonProblem(form({ years: '60' }))).toBeNull()
    expect(horizonProblem(form({}))).toBe('Hold for at least one week.')
    expect(horizonProblem(form({ weeks: '0' }))).toBe('Hold for at least one week.')
    expect(horizonProblem(form({ years: '60', weeks: '1' }))).toBe('Hold for at most 60 years.')
    expect(horizonProblem(form({ months: '1.5' }))).toMatch(/whole numbers/)
    expect(horizonProblem(form({ weeks: '-2' }))).toMatch(/whole numbers/)
  })
})

describe('the profile', () => {
  it('leaves out what was not entered', () => {
    expect(profileOf(form({ weeks: '2' }))).toEqual({
      horizon: { years: 0, months: 0, weeks: 2 },
      risk_tolerance: null,
      amount: null,
      weights: 'ideal',
      sizing: null,
      skip_small_trades: false,
      asset_types: [],
      notes: null,
      sell_at_end: true,
      recurring: false,
    })
    expect(
      profileOf(
        form({ years: '3', risk: 'aggressive', amount: '5000', kinds: 'etf', notes: ' AI ' }),
      ),
    ).toEqual({
      horizon: { years: 3, months: 0, weeks: 0 },
      risk_tolerance: 'aggressive',
      amount: 5000,
      weights: 'ideal',
      sizing: null,
      skip_small_trades: false,
      asset_types: ['etf'],
      notes: 'AI',
      sell_at_end: true,
      recurring: false,
    })
    // Percentages only leaves the amount out even when one was typed before.
    expect(
      profileOf(form({ years: '1', amount: '5000', sizing: 'percent', weights: 'clean' })),
    ).toMatchObject({ amount: null, weights: 'clean' })
  })

  it('skips small trades only where sizing by risk makes them', () => {
    const asked = form({
      weeks: '1',
      sellAtEnd: false,
      recurring: true,
      rebuild: true,
      holdings: [1],
      skipSmallTrades: true,
    })
    expect(profileOf(asked).skip_small_trades).toBe(true)
    for (const other of [
      { stockSizing: 'claude' as const },
      { weights: 'clean' as const },
      { rebuild: false },
      { holdings: [] },
      { recurring: false },
      { skipSmallTrades: false },
    ])
      expect(profileOf({ ...asked, ...other }).skip_small_trades).toBe(false)
    storePicksForm(asked)
    expect(storedPicksForm().skipSmallTrades).toBe(true)
  })

  it('is remembered, and an unreadable one falls back to a year', () => {
    expect(storedPicksForm()).toEqual(DEFAULT_PICKS_FORM)
    const kept = form({ months: '3', risk: 'conservative', notes: 'dividends' })

    storePicksForm(kept)

    expect(storedPicksForm()).toEqual(kept)
    window.localStorage.setItem('pyqxel.picksProfile', '{not json')
    expect(storedPicksForm()).toEqual(DEFAULT_PICKS_FORM)
  })
})

describe('oldPricesAdvice', () => {
  it('says nothing while the screener has the latest closes', () => {
    expect(oldPricesAdvice('2026-12-04', 0, 1)).toBeNull()
  })

  it('names old prices, and tells a short hold to refresh more often', () => {
    const short = oldPricesAdvice('2026-12-04', 4, horizonWeeks({ years: 0, months: 1, weeks: 0 }))
    expect(short?.text).toMatch(/4 trading days before the last close/)
    expect(short?.refresh).toBe(true)
    const long = oldPricesAdvice('2026-12-04', 4, horizonWeeks({ years: 1, months: 0, weeks: 0 }))
    expect(long?.refresh).toBe(false)
    expect(oldPricesAdvice('2026-12-04', 10, 52)?.refresh).toBe(true)
  })
})

describe('keptHoldings', () => {
  it('names the holdings a rebuild neither sells nor picks, apart from the cash', () => {
    const holding = (symbol: string, value: number | null, money_market = false) =>
      ({ symbol, shares: 1, accounts: [], value, money_market }) as PicksHolding
    const report = {
      picks: [{ symbol: 'KEEP' }],
      sells: [{ symbol: 'GONE' }],
    } as unknown as Pick<PicksReport, 'picks' | 'sells'>
    const kept = keptHoldings(report, [
      holding('KEEP', 500),
      holding('GONE', 400),
      holding('URA', null),
      holding('ZTS', 20),
      holding('SPAXX', 100, true),
    ])
    expect(kept).toEqual({ unpriced: ['URA'], small: ['ZTS'] })
  })
})

describe('cashLeft', () => {
  const list = (weights: Record<string, number>, over: object = {}, profile: object = {}) =>
    ({
      report: {
        picks: Object.entries(weights).map(([symbol, weight]) => ({ symbol, weight })),
      },
      context: { rebuild: true, profile: { recurring: true, ...profile }, ...over },
    }) as unknown as PicksResponse
  const check = (day: number, over: object) =>
    ({ created_at: `2026-12-${day}T21:00:00Z`, ...over }) as unknown as PicksCheck
  const full = { ALL: 0.068, BIG: 0.5, ACME: 0.432 }

  it('counts what the list left and what its checks sold, trimmed, and bought', () => {
    expect(cashLeft(list(full))).toBeNull()
    expect(cashLeft(list({ BIG: 0.9 }))).toBeCloseTo(0.1)
    const sold = check(16, { advice: [{ symbol: 'ALL', action: 'sell' }] })
    expect(cashLeft(list(full), [sold])).toBeCloseTo(0.068)
    const trimmed = check(17, { advice: [{ symbol: 'BIG', action: 'trim', target_weight: 0.4 }] })
    expect(cashLeft(list(full), [trimmed, sold])).toBeCloseTo(0.168)
    const bought = check(18, { buys: [{ symbol: 'NEW', weight: 0.16 }] })
    expect(cashLeft(list(full), [bought, trimmed, sold])).toBeNull()
  })

  it('says nothing of a list that is no guide to the cash held now', () => {
    expect(cashLeft(null)).toBeNull()
    expect(cashLeft(list({ BIG: 0.5 }, { rebuild: false }))).toBeNull()
    expect(cashLeft(list({ BIG: 0.5 }, {}, { sell_at_end: true }))).toBeNull()
  })
})

describe('sellsNote', () => {
  it('sells at market before the buys, and lets a limit sale no buy needs wait', () => {
    expect(sellsNote([{ order_type: 'market' }])).toMatch(/^Place the market sales first/)
    expect(sellsNote([{ order_type: 'market' }, { order_type: 'limit' }])).toMatch(
      /limit sales’ money is not needed for the buys/,
    )
    expect(sellsNote([{ order_type: 'limit' }])).toMatch(/^The cash on hand pays for the buys/)
  })
})

describe('the move to the next open', () => {
  it('is remembered for each list on its own', () => {
    expect(storedNextOpen()).toEqual([])
    const one = storeNextOpen([], 'a', true)
    const two = storeNextOpen(one, 'b', true)
    expect(storedNextOpen()).toEqual(['a', 'b'])
    expect(storeNextOpen(two, 'a', false)).toEqual(['b'])
    expect(storedNextOpen()).toEqual(['b'])
  })
})
