import { describe, expect, it } from 'vitest'
import type { PicksCheck } from '../api/types'
import { checkBuyOrder, deleteNote, firstCheckNote, laterClaudeChecks } from './checks'

describe('checkBuyOrder', () => {
  it('says a check buy’s order in a line', () => {
    expect(checkBuyOrder(null)).toBe('Market buy at the next open')
    expect(
      checkBuyOrder({
        order_type: 'limit',
        limit_price: 50,
        time_in_force: 'gtc',
        if_unfilled: 'skip',
        cancel_after: '2026-12-14',
        stop_loss: 45,
        take_profit: 60,
      }),
    ).toBe('Limit $50.00 through Dec 14, 2026 · else cash · stop $45.00 · target $60.00')
  })
})

describe('deleting a check', () => {
  const check = (id: string, kind: PicksCheck['kind'], created_at: string) =>
    ({ id, kind, created_at, picks_id: 'p', market_day: created_at.slice(0, 10) }) as PicksCheck
  const checks = [
    check('d', 'claude', '2026-12-04T22:00:00Z'),
    check('c', 'automatic', '2026-12-03T22:00:00Z'),
    check('b', 'claude', '2026-12-02T22:00:00Z'),
    check('a', 'claude', '2026-12-01T22:00:00Z'),
  ]

  it('takes the later Claude checks with a Claude check, never automatic ones', () => {
    expect(laterClaudeChecks(checks[3]!, checks).map((c) => c.id)).toEqual(['d', 'b'])
    expect(laterClaudeChecks(checks[0]!, checks)).toEqual([])
    expect(laterClaudeChecks(checks[1]!, checks)).toEqual([])
  })

  it('names what else goes in the confirmation', () => {
    expect(deleteNote(2)).toBe(
      'This also deletes the 2 checks made after it, since they assumed its advice was followed.',
    )
    expect(deleteNote(1)).toBe(
      'This also deletes the check made after it, since it assumed its advice was followed.',
    )
  })
})

describe('firstCheckNote', () => {
  it('says this evening on a weekday and the next trading day on a weekend', () => {
    // Tuesday, Dec 8, 2026, noon ET.
    expect(firstCheckNote(new Date('2026-12-08T17:00:00Z'))).toBe(
      'First check this evening, after 6 p.m. ET',
    )
    // Saturday, Dec 12, 2026, noon ET.
    expect(firstCheckNote(new Date('2026-12-12T17:00:00Z'))).toBe(
      'First check after 6 p.m. ET on the next trading day',
    )
    // Friday 11 p.m. ET is still Friday in New York, though Saturday in UTC.
    expect(firstCheckNote(new Date('2026-12-12T04:00:00Z'))).toBe(
      'First check this evening, after 6 p.m. ET',
    )
  })
})
