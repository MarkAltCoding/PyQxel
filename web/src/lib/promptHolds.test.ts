import { describe, expect, it } from 'vitest'
import type { PicksRequest } from '../api/types'
import { promptDifferences, promptHolds } from './promptHolds'

const nameOf = (portfolio: number) => ['', 'Weekly', 'Roth'][portfolio] ?? `Portfolio ${portfolio}`

const REBUILD = {
  profile: { horizon: { years: 0, months: 0, weeks: 1 }, notes: 'Favor quality.' },
  holdings_portfolios: [1, 2],
  rebuild: true,
  untaxed_portfolios: [2],
  cash_by_portfolio: { 1: 0, 2: 120.5 },
  extra_context: 'A handoff.',
  web_search: true,
} as unknown as PicksRequest

describe('what a built prompt holds', () => {
  it('names each account’s tax and cash, the notes, and the context', () => {
    expect(promptHolds(REBUILD, nameOf)).toEqual([
      { label: 'Weekly', value: 'sales taxed and $0 cash to trade' },
      { label: 'Roth', value: 'sales tax-free and $120.50 cash to trade' },
      { label: 'Your notes', value: '“Favor quality.”' },
      { label: 'Additional context', value: 'included' },
    ])
  })

  it('says new money, and one account’s cash', () => {
    const one = { holdings_portfolios: [1], rebuild: true, cash_available: 40 } as PicksRequest
    expect(promptHolds(one, nameOf)[0]?.value).toBe('sales taxed and $40 cash to trade')
    const fresh = { untaxed_account: true, profile: { amount: 5000 } } as unknown as PicksRequest
    expect(promptHolds(fresh, nameOf)[0]).toEqual({
      label: 'New money',
      value: '$5,000, sales tax-free',
    })
    const split = {
      holdings_portfolios: [1, 2],
      amount_by_portfolio: { 1: 100, 2: 200 },
      profile: { amount: 300 },
    } as unknown as PicksRequest
    expect(promptHolds(split, nameOf).map((line) => line.value)).toEqual([
      'sales taxed and $100 new money',
      'sales taxed and $200 new money',
      'none',
      'none',
    ])
  })
})

describe('how the form now differs from it', () => {
  it('finds nothing for the same request, defaults left out or not', () => {
    const filled = {
      ...REBUILD,
      profile: { ...REBUILD.profile, sell_at_end: true, weights: 'ideal', recurring: false },
      whole_screener: false,
      added_symbols: [],
      untaxed_account: false,
    } as unknown as PicksRequest
    expect(promptDifferences(filled, REBUILD, nameOf)).toEqual([])
  })

  it('names a lost tax tick, changed cash, a note, and the context', () => {
    const now = {
      ...REBUILD,
      untaxed_portfolios: [],
      cash_by_portfolio: { 1: 68, 2: 120.5 },
      profile: { ...REBUILD.profile, notes: '' },
      extra_context: null,
    } as unknown as PicksRequest
    expect(promptDifferences(REBUILD, now, nameOf)).toEqual([
      'cash in Weekly ($68 now)',
      'sales in Roth (taxed now)',
      'your notes',
      'the additional context',
    ])
  })

  it('says when small trades are skipped now and were not then', () => {
    const now = {
      ...REBUILD,
      profile: { ...REBUILD.profile, skip_small_trades: true },
    } as PicksRequest
    expect(promptDifferences(REBUILD, now, nameOf)).toEqual(['skipping small trades'])
    const off = { ...REBUILD, profile: { ...REBUILD.profile, skip_small_trades: false } }
    expect(promptDifferences(REBUILD, off as PicksRequest, nameOf)).toEqual([])
  })
})
