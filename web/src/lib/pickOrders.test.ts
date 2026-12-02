import { describe, expect, it } from 'vitest'
import type { ClaudePick, PickSell, PicksHolding } from '../api/types'
import { orderSteps, sellSteps } from './pickOrders'

const PICK: ClaudePick = {
  symbol: 'ACME',
  name: 'Acme',
  kind: 'stock',
  conviction: 'high',
  weight: 0.25,
  thesis: 't',
  risk: 'r',
  entry: 'e',
  exit: 'x',
  order: {
    order_type: 'limit',
    limit_price: 98.5,
    time_in_force: 'gtc',
    good_for_days: 3,
    if_unfilled: 'skip',
    stop_loss: 90,
    take_profit: 120,
    cancel_after: '2026-11-25',
  },
}

describe('orderSteps', () => {
  it('writes a limit order, its contingency, and its exits as Fidelity steps', () => {
    const steps = orderSteps(PICK, 10_000, 100, '2026-12-31T21:00:00Z')

    // $2,500 at $98.50 is 25 whole shares and $37.50 over.
    expect(steps[0]).toMatch(/Buy 25 shares of ACME .* limit order at \$98\.50/)
    expect(steps[0]).toMatch(/Good 'til canceled .* Nov 25, 2026/)
    expect(steps[1]).toMatch(/\$37\.50 of ACME as a fractional share with a day limit order/)
    expect(steps[1]).toMatch(/enter it again each morning through Nov 25, 2026/)
    // Fidelity takes a fractional limit in dollars, filled only in regular hours.
    expect(steps[1]).toMatch(/day limit order in dollars at \$98\.50/)
    expect(steps[1]).toMatch(/9:30 a\.m\. to 4 p\.m\. Eastern/)
    expect(steps[2]).toMatch(/keep the money in cash/)
    expect(steps[3]).toMatch(/stop-loss\) at \$90\.00.*sell limit order at \$120\.00.*OCO/)
    expect(steps[4]).toMatch(/price alert .* \$90\.00 and below and at \$120\.00 and above/)
    expect(steps[5]).toMatch(/Dec 31, 2026/)
  })

  it('buys less than a share with daily limits alone, and guards it with alerts', () => {
    const steps = orderSteps({ ...PICK, weight: 0.005 }, 10_000, 100, null)

    expect(steps[0]).toMatch(/^Buy \$50\.00 of ACME as a fractional share/)
    expect(steps.some((step) => /OCO/.test(step))).toBe(false)
    expect(steps.some((step) => /price alert/.test(step))).toBe(true)
  })

  it('keeps a pick past the period when Claude says to', () => {
    const steps = orderSteps({ ...PICK, sell_at_end: false }, 10_000, 100, '2026-12-31T21:00:00Z')

    expect(steps.at(-1)).toMatch(/keep holding ACME as “When to sell” says/)
  })

  it('sizes by percentage without an amount, and gives nothing without an order', () => {
    expect(orderSteps(PICK, null, 100, null)[0]).toMatch(/25% of the money/)
    expect(orderSteps({ ...PICK, order: null }, 10_000, 100, null)).toEqual([])
  })
})

describe('rebuilding a portfolio', () => {
  const SELL: PickSell = {
    symbol: 'OLD',
    name: 'Old Co',
    action: 'trim',
    target_weight: 0.1,
    reason: 'Too much of the portfolio.',
    order_type: 'limit',
    limit_price: 49.5,
    time_in_force: 'gtc',
    good_for_days: 3,
    cancel_after: '2026-12-04',
  }
  const HELD: PicksHolding = {
    symbol: 'OLD',
    shares: 100,
    accounts: ['Main (100)'],
    value: 5_000,
    weight: 0.25,
    price: 50,
    money_market: false,
  }

  it('buys only what the pick lacks of its weight, from the portfolio’s value', () => {
    // A quarter of $20,000 is $5,000; $2,000 is held, so $3,000 is bought: 30 shares at $98.50.
    const steps = orderSteps(PICK, 20_000, 100, null, { held: 2_000 })
    expect(steps[0]).toMatch(/Buy 30 shares of ACME/)
  })

  it('places no order for a holding already at its weight', () => {
    const steps = orderSteps(PICK, 20_000, 100, null, { held: 5_000 })
    expect(steps).toEqual(['Keep your ACME as it is: it is already at its weight, so no order.'])
  })

  it('shows the buy as a share of the portfolio in percentages', () => {
    const steps = orderSteps(PICK, 20_000, 100, null, { held: 2_000, units: 'percent' })
    expect(steps[0]).toMatch(/Buy 15\.0% of the portfolio's value more in ACME/)
  })

  it('sells the shares a trim takes off, with the order Claude gave', () => {
    // From 25% to 10% of $20,000 is $3,000 to sell: 60 shares at $50.
    const [step] = sellSteps(SELL, HELD, 20_000)
    expect(step).toMatch(/Sell 60 shares of OLD \(about \$3,000\) with a limit order at \$49\.50/)
    expect(step).toMatch(/Good 'til canceled .* Dec 4, 2026/)
    expect(sellSteps({ ...SELL, action: 'sell', target_weight: 0 }, HELD, 20_000)[0]).toMatch(
      /Sell all 100 shares of OLD/,
    )
    expect(sellSteps(SELL, HELD, 20_000, 'percent')[0]).toMatch(
      /Sell OLD down to 10\.0% of the portfolio, from 25\.0%/,
    )
  })
})
