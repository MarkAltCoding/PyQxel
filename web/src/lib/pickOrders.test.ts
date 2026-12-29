import { describe, expect, it } from 'vitest'
import type { ClaudePick, PickSell, PicksContext, PicksHolding, PicksReport } from '../api/types'
import {
  accountOrders,
  orderSteps,
  plannedByAccount,
  sellSteps,
  sizingChange,
  type AccountOrders,
} from './pickOrders'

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

  it('words an order good for one session on its own', () => {
    const order = {
      ...PICK.order!,
      good_for_days: 3,
      move_after: 1,
      instead: { symbol: 'BETA', name: 'Beta', reason: 'Close.', switch_above: 103 },
      cancel_after: '2026-12-28',
    }
    const text = orderSteps({ ...PICK, order }, 10_000, 100, '2027-01-01T21:00:00Z').join('\n')

    expect(text).not.toMatch(/each morning/)
    expect(text).toMatch(/Time in force: Day, so it cancels itself at the close on Dec 28, 2026/)
    expect(text).toMatch(/this one too cancels itself at the close on Dec 28, 2026\./)
    expect(text).toMatch(/if it jumps: before the open, check its quote/)
  })

  it('names only what can still be open when the period ends', () => {
    const at = (order: object, held?: number, over: object = {}) =>
      orderSteps(
        { ...PICK, ...over, order: { ...PICK.order!, ...order } },
        10_000,
        100,
        '2026-12-31T21:00:00Z',
        held === undefined ? {} : { held },
      ).at(-1)
    const bare = { order_type: 'market' as const, stop_loss: null, take_profit: null }
    expect(at(bare)).toMatch(/sell what is left\.$/)
    expect(at({})).toMatch(/sell what is left and cancel any order still open\.$/)
    expect(at({ ...bare, stop_loss: 90 })).toMatch(/and cancel any order still open/)
    // Kept past the period: only a limit buy could still be waiting.
    const kept = { sell_at_end: false }
    expect(at({}, undefined, kept)).toMatch(/cancel any buy order still open/)
    expect(at(bare, undefined, kept)).toMatch(/“When to sell” says\.$/)
    expect(at({ stop_loss: null, take_profit: null }, 2_500, kept)).toMatch(/says\.$/)
  })

  it('places a market buy the sales pay for once they fill', () => {
    const order = { ...PICK.order!, order_type: 'market' as const, cancel_after: '2026-12-28' }
    const [after] = orderSteps({ ...PICK, order }, 10_000, 100, null, {
      held: 0,
      afterSales: true,
    })
    expect(after).toMatch(
      /a market order on Dec 28, 2026 once the market sales have filled, during/,
    )
    const [first] = orderSteps({ ...PICK, order }, 10_000, 100, null, { held: 0 })
    expect(first).toMatch(/a market order at the open on Dec 28, 2026, during/)
  })

  it('switches to the backup when the pick jumps or never fills', () => {
    const order = {
      ...PICK.order!,
      instead: { symbol: 'BETA', name: 'Beta', reason: 'Nearly as good.', switch_above: 103 },
    }
    const steps = orderSteps({ ...PICK, order }, 10_000, 100, null)

    const step = steps.find((s) => /BETA/.test(s)) ?? ''
    expect(step).toMatch(/at or above \$103\.00, cancel the orders and buy BETA/)
    expect(step).toMatch(/about \$2,500\) at market at the open instead/)
    expect(step).toMatch(/If it never fills, buy BETA/)
    expect(steps.some((s) => /keep the money in cash/.test(s))).toBe(false)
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

  it('places no buy order for a holding already at its weight', () => {
    const steps = orderSteps(PICK, 20_000, 100, null, { held: 5_000 })
    expect(steps[0]).toBe('Keep your ACME as it is: it is already at its weight, so no order.')
    const bare = { ...PICK, order: { ...PICK.order!, stop_loss: null, take_profit: null } }
    expect(orderSteps(bare, 20_000, 100, null, { held: 5_000 })).toHaveLength(1)
  })

  it('keeps the list’s exits on a holding already at its weight, and on what was held', () => {
    const guarded = { ...PICK, order: { ...PICK.order!, stop_loss: 90, take_profit: 120 } }
    const kept = orderSteps(guarded, 20_000, 100, null, { held: 5_000 })
    expect(kept[1]).toMatch(/^Keep a sell stop order \(a stop-loss\) at \$90\.00.*\$120\.00/)
    expect(kept[1]).toMatch(/on all your ACME shares, both good 'til canceled/)
    const topped = orderSteps(guarded, 20_000, 100, null, { held: 2_000 })
    expect(topped.find((step) => step.includes('OCO'))).toMatch(/those you already held too/)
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

describe('accountOrders', () => {
  // A $10,000 rebuild: a taxable account worth $6,000 that sells OLD, and an IRA worth
  // $4,000 that keeps $1,000 of ACME and buys $1,500 more.
  const market = {
    ...PICK,
    order: { ...PICK.order!, order_type: 'market' as const, limit_price: null },
  }
  const context = {
    profile: { horizon: { years: 1 } },
    rebuild: true,
    portfolio_value: 10_000,
    per_account: true,
    accounts: [
      {
        portfolio: 1,
        name: 'Taxable',
        account_type: 'taxable',
        cash: 1_000,
        value: 6_000,
        holdings: [{ symbol: 'OLD', shares: 50, value: 5_000 }],
      },
      {
        portfolio: 2,
        name: 'IRA',
        account_type: 'roth_ira',
        cash: 3_000,
        value: 4_000,
        holdings: [{ symbol: 'ACME', shares: 10, value: 1_000 }],
      },
    ],
  } as unknown as PicksContext
  const sell: PickSell = {
    symbol: 'OLD',
    name: 'Old',
    action: 'sell',
    target_weight: 0,
    reason: 'r',
    order_type: 'market',
    time_in_force: 'day',
    portfolio: 1,
  }
  const report = {
    picks: [
      {
        ...market,
        weight: 0.65,
        allocations: [
          { portfolio: 1, weight: 0.6 },
          { portfolio: 2, weight: 0.05 },
        ],
      },
      { ...market, symbol: 'BOND', weight: 0.2, allocations: [{ portfolio: 2, weight: 0.2 }] },
    ],
    sells: [sell, { ...sell, symbol: 'ACME', action: 'trim', target_weight: 0.05, portfolio: 2 }],
  } as unknown as PicksReport
  const prices = new Map([
    ['ACME', 100],
    ['BOND', 50],
  ])

  it('groups the sells and buys by account, sized from each account’s own money', () => {
    expect(plannedByAccount(report, context)).toBe(true)
    const [taxable, ira] = accountOrders(report, context, prices) as [AccountOrders, AccountOrders]

    expect(taxable.name).toBe('Taxable')
    expect(taxable.money).toBe(6_000)
    expect(taxable.sells.map((s) => s.sell.symbol)).toEqual(['OLD'])
    expect(taxable.sells[0]?.steps[0]).toMatch(/Sell all 50 shares of OLD/)
    // 60% of $10,000 is $6,000 of ACME, all of the taxable account.
    expect(taxable.buys.map((b) => b.pick.symbol)).toEqual(['ACME'])
    expect(taxable.buys[0]?.steps[0]).toMatch(/Buy 60 shares of ACME/)

    expect(ira.sells.map((s) => s.sell.symbol)).toEqual(['ACME'])
    // 5% of $10,000 is $500 of ACME in the IRA, which holds $1,000: a trim, no buy.
    expect(ira.buys[0]?.steps[0]).toMatch(/Keep the rest of your ACME/)
    // 20% of $10,000 is $2,000 of BOND: 40 shares at $50.
    expect(ira.buys[1]?.steps[0]).toMatch(/Buy 40 shares of BOND/)
  })

  it('shows percentages of each account’s money', () => {
    const [taxable, ira] = accountOrders(report, context, prices, 'percent') as [
      AccountOrders,
      AccountOrders,
    ]

    expect(taxable.buys[0]?.steps[0]).toMatch(/100\.0% of this account’s value in ACME/)
    expect(ira.buys[1]?.steps[0]).toMatch(/50\.0% of this account’s value in BOND/)
    expect(taxable.sells[0]?.steps[0]).toMatch(/Sell all of your OLD/)
  })

  it('is not used for a combined plan', () => {
    const combined = { ...report, picks: report.picks.map((p) => ({ ...p, allocations: [] })) }
    expect(plannedByAccount(combined, context)).toBe(false)
    expect(plannedByAccount(report, { ...context, per_account: false })).toBe(false)
  })
})

describe('sizingChange', () => {
  /** The December 28 list: THC and LNG kept by Claude at what is held, then sized by risk. */
  const kept = (symbol: string, claude: number, weight: number, places: [number, number][]) => ({
    ...PICK,
    symbol,
    weight,
    claude_weight: claude,
    allocations: places.map(([portfolio, share]) => ({ portfolio, weight: share })),
  })
  const report = (picks: ClaudePick[], sells: Partial<PickSell>[] = []) =>
    ({ picks, sells }) as unknown as PicksReport
  const context = {
    rebuild: true,
    per_account: true,
    portfolio_value: 6_000,
    profile: {},
    accounts: [
      {
        portfolio: 1,
        name: 'Roth IRA',
        value: 2_200,
        holdings: [{ symbol: 'LNG', shares: 1, value: 180 }],
      },
      {
        portfolio: 2,
        name: 'Weekly Readjusted',
        value: 3_800,
        holdings: [
          { symbol: 'THC', shares: 1.5, value: 300 },
          { symbol: 'LNG', shares: 1, value: 300 },
        ],
      },
    ],
  } as unknown as PicksContext

  it('says a kept holding is trimmed after all, and by how much', () => {
    const thc = kept('THC', 0.05, 0.0422, [[2, 0.0422]])
    const text = sizingChange(
      thc,
      report([thc], [{ symbol: 'THC', portfolio: 2, action: 'trim' }]),
      context,
    )
    expect(text).toBe(
      'Claude planned to keep about what you hold, but PyQxel’s sizing changed that: sell about ' +
        '$46.80 in Weekly Readjusted. Follow the orders where Claude’s text differs.',
    )
  })

  it('says a kept holding is added to, in each account, by dollars or by share', () => {
    const lng = kept('LNG', 0.08, 0.0891, [
      [1, 0.0332],
      [2, 0.0559],
    ])
    expect(sizingChange(lng, report([lng]), context)).toContain(
      'buy about $19.20 in Roth IRA and buy about $35.40 in Weekly Readjusted.',
    )
    expect(sizingChange(lng, report([lng]), context, 'percent')).toContain(
      'buy 0.3% of all the money in Roth IRA',
    )
  })

  it('says to buy none of a pick the limits left no money for, and places no order', () => {
    const none = {
      ...kept('NEW', 0.08, 0, []),
      allocations: [{ portfolio: 1, weight: 0, claude_weight: 0.08 }],
    }
    const thc = kept('THC', 0.05, 0.05, [[2, 0.05]])
    expect(sizingChange(none, report([none, thc]), context)).toContain(
      'Claude planned to buy this, but PyQxel’s sizing changed that: buy none of it.',
    )
    const groups = accountOrders(report([none, thc]), context, new Map([['NEW', 100]]))
    expect(groups.flatMap((g) => g.buys.map((b) => b.pick.symbol))).toEqual(['THC'])
  })

  it('corrects “the smallest position” once another pick is smaller', () => {
    const nue = {
      ...kept('NUE', 0.04, 0.06, [[2, 0.06]]),
      thesis: 'Volatile, so it is the smallest position.',
    }
    const thc = kept('THC', 0.05, 0.05, [[2, 0.05]])
    expect(sizingChange(nue, report([nue, thc]), context)).toBe(
      'After PyQxel’s sizing, THC is the smallest position, not this one. Follow the orders ' +
        'where Claude’s text differs.',
    )
  })

  it('says nothing when the orders are what Claude planned, or the weights are its own', () => {
    const thc = kept('THC', 0.05, 0.051, [[2, 0.051]])
    expect(sizingChange(thc, report([thc]), context)).toBeNull()
    const own = { ...thc, claude_weight: null, weight: 0.02 }
    expect(sizingChange(own, report([own]), context)).toBeNull()
    // A new list with nothing held only buys, as Claude's text says.
    const fresh = { rebuild: false, profile: { amount: 1_000 } } as unknown as PicksContext
    expect(sizingChange(kept('A', 0.05, 0.1, []), report([thc]), fresh)).toBeNull()
  })

  it('never points to a trim the plan does not hold', () => {
    // 0.3% of all the money is 0.8% of a small account: too little for the plan to sell.
    const thc = kept('THC', 0.047, 0.047, [[2, 0.047]])
    const [group] = accountOrders(
      report([thc]),
      { ...context, accounts: [{ ...context.accounts![1]!, value: 1_800 }] } as PicksContext,
      new Map([['THC', 200]]),
    )
    expect(group!.buys[0]!.steps[0]).toBe(
      'Keep your THC as it is: it is close enough to its weight, so no order.',
    )
  })
})
