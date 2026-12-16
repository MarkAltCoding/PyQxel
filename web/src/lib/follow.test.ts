import { describe, expect, it } from 'vitest'
import type { PicksResponse } from '../api/types'
import { followable } from './follow'

function list(context: Record<string, unknown>, allocations = true): PicksResponse {
  return {
    context: { rebuild: true, portfolio_value: 1000, portfolios: [1], ...context },
    report: {
      picks: [
        {
          symbol: 'BIG',
          weight: 0.5,
          allocations: allocations ? [{ portfolio: 1, weight: 0.5 }] : [],
        },
      ],
    },
  } as unknown as PicksResponse
}

describe('followable', () => {
  it('follows a rebuild of one portfolio, or of several planned for each account', () => {
    expect(followable(list({}))).toBe(true)
    expect(followable(list({ portfolios: [1, 2], per_account: true, accounts: [{}] }))).toBe(true)
  })

  it('does not follow what it cannot split or place', () => {
    expect(followable(list({ rebuild: false }))).toBe(false)
    expect(followable(list({ portfolios: [] }))).toBe(false)
    expect(followable(list({ portfolios: [1, 2] }))).toBe(false)
    expect(followable(list({ portfolios: [1, 2], per_account: true, accounts: [{}] }, false))).toBe(
      false,
    )
    expect(followable(null)).toBe(false)
  })
})
