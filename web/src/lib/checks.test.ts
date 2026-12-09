import { describe, expect, it } from 'vitest'
import { checkBuyOrder } from './checks'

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
