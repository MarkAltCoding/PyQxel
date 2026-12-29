// The orders behind a pick of Claude's, written as the steps to follow at a broker: which
// order ticket to fill in, at what prices, how long to leave it open, what to do if it
// never fills or runs away (another candidate to buy instead), and the orders that guard the shares once they are bought.
//
// The account is assumed to be at Fidelity, the steps follow its rules, and the page says
// so. Whole shares take every order type: market, limit, stop-limit, stop-loss, good 'til
// canceled (up to 180 days), and conditional orders (OCO, one-cancels-the-other, and
// OTOCO, one-triggers-a-one-cancels-the-other). Fractional shares, entered in dollars (from
// $1), take a market order or a day limit order, filled only in the regular session (9:30
// a.m. to 4 p.m. Eastern), and no stop or conditional orders. The extended sessions Fidelity
// publishes, pre-market and after-hours, take limit orders on whole shares only (it
// publishes no overnight one), so every step is for the regular session. The picks keep their ideal sizes: the whole shares take Claude's order as
// given, and the fraction left over is bought with an order of the same kind in dollars:
// at market, or with a day limit at the same price, entered again each morning until the
// order's last day, which is what a good-'til-canceled order would do.

import type { ClaudePick, PickSell, PicksContext, PicksHolding, PicksReport } from '../api/types'
import { listed, money, percent, shortDate } from './format'

type Order = NonNullable<ClaudePick['order']>

/** The smallest fractional order Fidelity takes, in dollars. */
const FIDELITY_MIN_FRACTION = 1

/** Least change in a holding's weight worth an order, as the server settles a rebuild. */
const REBUILD_TOLERANCE = 0.005

/** How a pick is sized when the portfolio it goes into is rebuilt, and how to show it. */
export interface OrderSizing {
  /** What the person already holds of the pick, in dollars; 0 for a new one. Given only
   * when the portfolio is rebuilt, so the buy is the difference from its target. */
  held?: number
  /** `percent` shows each order as a share of the money, even when dollars are known. */
  units?: 'dollars' | 'percent'
  /** Whether the plan trims it: a holding a little over its weight is too close for an order. */
  trimmed?: boolean
  /** Whether market sales pay for the buys, which then wait for them to fill. */
  afterSales?: boolean
  /** What a percentage is of, such as "this account’s value", when not the whole. */
  of?: string
}

/** How a pick's money splits into whole shares and a fraction, at the order's price or
 * the last price; `null` without an amount or a price, when it is sized in percentages. */
function split(
  dollars: number | null,
  order: Order,
  price: number | null | undefined,
): { shares: number; per: number; fraction: number } | null {
  const per = order.limit_price ?? price
  if (dollars === null || !per) return null
  const shares = Math.floor(dollars / per)
  const fraction = dollars - shares * per
  return { shares, per, fraction: fraction >= FIDELITY_MIN_FRACTION ? fraction : 0 }
}

function plural(count: number): string {
  return `${count.toLocaleString('en-US')} share${count === 1 ? '' : 's'}`
}

/** Whether a pick calls for a buy order: always for new money, and when rebuilding only
 * when what is `held` of it (in dollars) is short of its weight. */
export function needsBuy(
  weight: number,
  amount: number | null | undefined,
  held: number | undefined,
): boolean {
  return held === undefined || !amount || weight * amount - held > REBUILD_TOLERANCE * amount
}

/** Whether an order is good for one session alone, so there is no next morning to it. */
function oneSession(order: Order): boolean {
  const sessions = Math.min(order.good_for_days ?? Infinity, order.move_after ?? Infinity)
  return order.time_in_force === 'day' || sessions === 1
}

/** The steps to place and look after a pick's orders, in order. */
export function orderSteps(
  pick: ClaudePick,
  amount: number | null | undefined,
  price: number | null | undefined,
  holdingUntil: string | null | undefined,
  sizing: OrderSizing = {},
): string[] {
  const order = pick.order
  if (!order) return []
  const rebuilding = sizing.held !== undefined
  const held = sizing.held ?? 0
  const inDollars = sizing.units !== 'percent' && Boolean(amount)
  // What to buy: the pick's share of the money, less what is held of it when rebuilding.
  const wanted = amount ? pick.weight * amount - held : null
  const buying = needsBuy(pick.weight, amount, sizing.held)
  const end = endStep(pick, holdingUntil, buying)
  if (!buying && amount && wanted !== null) {
    const guards = exitOrders(order, pick.symbol)
    // The list's exits guard what is kept, as the record counts them.
    const guard =
      guards.length === 1
        ? `Keep ${guards[0]} on all your ${pick.symbol} shares, good 'til canceled: place it, or move one you already have to this price.`
        : guards.length === 2
          ? `Keep ${guards[0]}, and ${guards[1]}, on all your ${pick.symbol} shares, both good 'til canceled, as a one-cancels-the-other (OCO) order: place them, or move ones you already have to these prices.`
          : null
    return [
      held > 0 && (sizing.trimmed ?? wanted < -REBUILD_TOLERANCE * amount)
        ? `Keep the rest of your ${pick.symbol} once the trim above is done: no buy order.`
        : `Keep your ${pick.symbol} as it is: it is ${wanted < -REBUILD_TOLERANCE * amount ? 'close enough to' : 'already at'} its weight, so no order.`,
      ...(guard ? [guard] : []),
      ...(end ? [end] : []),
    ]
  }
  const sizes = inDollars ? split(wanted, order, price) : null
  const until = order.cancel_after ? shortDate(order.cancel_after) : null
  const share = rebuilding && amount && wanted !== null ? wanted / amount : pick.weight
  const what = sizes
    ? sizes.shares > 0
      ? `${plural(sizes.shares)} of ${pick.symbol} (about ${money(sizes.shares * sizes.per, 'USD', 0)})`
      : null
    : rebuilding
      ? `${percent(share, 1)} of ${sizing.of ?? "the portfolio's value"}${held > 0 ? ' more' : ''} in ${pick.symbol}`
      : `${Math.round(pick.weight * 100)}% of ${sizing.of ?? 'the money for the picks'} in ${pick.symbol}`
  const steps: string[] = []
  const once = oneSession(order)
  const lasts = once
    ? `Time in force: Day, so it cancels itself at the close${until ? ` on ${until}` : ''}.`
    : `Time in force: Good 'til canceled (GTC). If it has not filled by the close${until ? ` on ${until}` : ''}, cancel it.`

  // A buy the sales pay for is placed once they fill, not with them at the open.
  const when = sizing.afterSales
    ? `${until ? ` on ${until}` : ''} once the market sales have filled`
    : until
      ? ` at the open on ${until}`
      : ''

  if (what) {
    if (order.order_type === 'market') {
      steps.push(
        `Buy ${what} with a market order${when}, during regular hours (9:30 a.m. to 4 p.m. Eastern). Time in force: Day. A market order fills at the next price available, which can differ from the last close.`,
      )
    } else if (order.order_type === 'limit' && order.limit_price) {
      steps.push(
        `Buy ${what} with a limit order at ${money(order.limit_price)}: it fills only at that price or lower. ${lasts}`,
      )
    } else if (order.order_type === 'stop_limit' && order.limit_price && order.stop_price) {
      steps.push(
        `Buy ${what} with a stop-limit order: stop ${money(order.stop_price)}, limit ${money(order.limit_price)}. It waits until ${pick.symbol} trades at ${money(order.stop_price)}, then buys at ${money(order.limit_price)} or lower. ${lasts}`,
      )
    }
  }

  if (sizes && sizes.fraction > 0) {
    const dollars = money(sizes.fraction)
    const lead = what ? 'For the rest, buy' : 'Buy'
    if (order.order_type === 'market') {
      steps.push(
        `${lead} ${dollars} of ${pick.symbol} as a fractional share, with a market order in dollars${what ? '' : when}, during regular hours (9:30 a.m. to 4 p.m. Eastern).`,
      )
    } else {
      const limit = order.limit_price ?? price ?? 0
      const trigger =
        order.order_type === 'stop_limit' && order.stop_price
          ? ` once ${pick.symbol} has traded at ${money(order.stop_price)}`
          : ''
      steps.push(
        `${lead} ${dollars} of ${pick.symbol} as a fractional share with a day limit order in dollars at ${money(limit)}${trigger}. Fidelity takes fractional orders only at market or as day limits, filled 9:30 a.m. to 4 p.m. Eastern${
          once
            ? `, so this one too cancels itself at the close${until ? ` on ${until}` : ''}.`
            : `, so if it does not fill, enter it again each morning${until ? ` through ${until}` : ''}, as a GTC order would stay open.`
        }`,
      )
    }
  }

  const instead = order.order_type !== 'market' ? order.instead : null
  if (instead) {
    const same =
      inDollars && wanted !== null && wanted > 0
        ? `the same money (about ${money(wanted, 'USD', 0)})`
        : 'the same money'
    // An alternative of kind add_to_pick is another pick: the money buys more of it.
    const buy =
      instead.kind === 'add_to_pick'
        ? `buy more ${instead.symbol}, one of the other picks, with ${same} at market`
        : `buy ${instead.symbol} with ${same} at market`
    steps.push(
      instead.switch_above
        ? `Do not chase ${pick.symbol} if it jumps: ${once ? 'before the open' : 'each morning before the open while the order waits'}, check its quote. If it is at or above ${money(instead.switch_above)}, cancel the order${sizes && sizes.fraction > 0 ? 's' : ''} and ${buy} at the open instead. If it never fills, ${buy} at the next session’s open. ${instead.reason}`
        : `If it never fills, ${buy} at the next session’s open instead. ${instead.reason}`,
    )
  } else if (order.order_type !== 'market') {
    steps.push(
      order.if_unfilled === 'buy_at_market'
        ? `If it never fills, buy at market at the next session’s open instead: owning ${pick.symbol} matters more here than the price.`
        : `If it never fills, do not chase the price: keep the money in cash.`,
    )
  }

  const exits = exitOrders(order, pick.symbol)
  const whole = !sizes || sizes.shares > 0
  const shares = sizes && sizes.fraction > 0 ? 'the whole shares' : 'the shares'
  // Shares already held are guarded by the same exits as those bought.
  const alsoHeld =
    rebuilding && held > 0
      ? ` Cover all your ${pick.symbol} shares, those you already held too, moving any exit already on them.`
      : ''
  if (whole && exits.length === 1) {
    steps.push(`Once ${shares} are bought, place ${exits[0]}, good 'til canceled.${alsoHeld}`)
  } else if (whole && exits.length === 2) {
    steps.push(
      `Once ${shares} are bought, place ${exits[0]}, and ${exits[1]}, both good 'til canceled, as a one-cancels-the-other (OCO) order, so when one fills Fidelity cancels the other. (Entered with the buy, the three together are an OTOCO order.)${alsoHeld}`,
    )
  }
  if (exits.length > 0 && sizes && sizes.fraction > 0) {
    const levels = [
      order.stop_loss ? `${money(order.stop_loss)} and below` : null,
      order.take_profit ? `${money(order.take_profit)} and above` : null,
    ].filter(Boolean)
    steps.push(
      `Fidelity takes no stop or conditional orders on a fractional share, so set a price alert for ${pick.symbol} at ${levels.join(' and at ')}, and sell the fraction by hand when it fires.`,
    )
  }

  if (end) steps.push(end)
  return steps
}

/** The sell orders that guard a pick once owned, described: its stop-loss and profit target. */
function exitOrders(order: NonNullable<ClaudePick['order']>, symbol: string): string[] {
  const exits: string[] = []
  if (order.stop_loss)
    exits.push(
      `a sell stop order (a stop-loss) at ${money(order.stop_loss)}, which sells at the next price available if ${symbol} falls that far (in a fast drop, possibly lower)`,
    )
  if (order.take_profit)
    exits.push(`a sell limit order at ${money(order.take_profit)}, to take the gain`)
  return exits
}

/** What to do when the holding period ends. Only a limit buy (`buying`) or an exit order can
 * still be open by then, so a pick with neither is not told to cancel one. */
function endStep(
  pick: ClaudePick,
  holdingUntil: string | null | undefined,
  buying: boolean,
): string | null {
  const waits = buying && pick.order != null && pick.order.order_type !== 'market'
  if (holdingUntil && pick.sell_at_end === false) {
    // Name only the exit orders this pick actually has.
    const guards = [
      pick.order?.stop_loss ? 'stop-loss' : null,
      pick.order?.take_profit ? 'target' : null,
    ].filter((guard): guard is string => guard !== null)
    const leaving = guards.length ? `, leaving its ${guards.join(' and ')} in place` : ''
    return `At the end of the holding period, on ${shortDate(holdingUntil)}, keep holding ${pick.symbol} as “When to sell” says${leaving}${waits ? ', and cancel any buy order still open' : ''}.`
  }
  if (holdingUntil)
    return `At the end of the holding period, by the close on ${shortDate(holdingUntil)}, sell what is left${waits || pick.order?.stop_loss || pick.order?.take_profit ? ' and cancel any order still open' : ''}.`
  return null
}

/** Shares as Fidelity takes them in a sell order: whole, or to three decimals. */
function shareCount(shares: number): string {
  const whole = Math.abs(shares - Math.round(shares)) < 0.0005
  return whole
    ? plural(Math.round(shares))
    : `${shares.toLocaleString('en-US', { maximumFractionDigits: 3 })} shares`
}

/** The steps to sell all or part of a holding when the portfolio is rebuilt, before any
 * buy: how many shares, the order ticket, and how long it stays open. `total` is the
 * portfolio's value the weights divide. */
export function sellSteps(
  sell: PickSell,
  holding: PicksHolding | undefined,
  total: number | null | undefined,
  units: 'dollars' | 'percent' = 'dollars',
  whole = 'the portfolio',
): string[] {
  const price = holding?.price
  const all = sell.action === 'sell'
  const until = sell.cancel_after ? shortDate(sell.cancel_after) : null
  let what: string
  if (units === 'dollars' && holding && price && total) {
    const shares = all ? holding.shares : (holding.weight! - sell.target_weight) * (total / price)
    const kept = Math.min(holding.shares, Math.max(0, shares))
    what = `${all ? 'all ' : ''}${shareCount(kept)} of ${sell.symbol} (about ${money(kept * price, 'USD', 0)})`
  } else if (all) {
    what = `all of your ${sell.symbol}`
  } else {
    what = `${sell.symbol} down to ${percent(sell.target_weight, 1)} of ${whole}${
      holding?.weight != null ? `, from ${percent(holding.weight, 1)}` : ''
    }`
  }
  const lasts =
    sell.time_in_force === 'day'
      ? `Time in force: Day, so it cancels itself at the close${until ? ` on ${until}` : ''}.`
      : `Time in force: Good 'til canceled (GTC). If it has not filled by the close${until ? ` on ${until}` : ''}, cancel it and sell at market.`
  const steps = [
    sell.order_type === 'limit' && sell.limit_price
      ? `Sell ${what} with a limit order at ${money(sell.limit_price)}: it fills only at that price or higher. ${lasts}`
      : `Sell ${what} with a market order, during regular hours (9:30 a.m. to 4 p.m. Eastern). Time in force: Day.`,
  ]
  return steps
}

/** Said once above a list of sales that sells a fraction of a share, rather than under
 * each one. */
export const FRACTIONAL_SALE_NOTE =
  'Fidelity sells a fractional share with a market or day limit order, in the regular session only, so a fraction may need its own order.'

/** Whether any of `sells` sells a holding of a fractional number of shares outright. */
export function sellsFractions(
  sells: PickSell[],
  holdings: Map<string, PicksHolding> | ((symbol: string) => PicksHolding | undefined),
): boolean {
  const find = typeof holdings === 'function' ? holdings : (symbol: string) => holdings.get(symbol)
  return sells.some((sell) => {
    const holding = find(sell.symbol)
    return sell.action === 'sell' && holding !== undefined && !Number.isInteger(holding.shares)
  })
}

/** What PyQxel's sizing changed about a pick after Claude wrote its text, in words, or
 * null when the text still says what the orders do. Claude keeps, buys, and sells at the
 * weight it chose (`claude_weight`); the orders are at the weight PyQxel then sized it to.
 * Each is compared with what is held, in each account when the plan is made for each. */
export function sizingChange(
  pick: ClaudePick,
  report: PicksReport,
  context: PicksContext,
  units: 'dollars' | 'percent' = 'dollars',
): string | null {
  if (pick.claude_weight == null) return null
  const notes: string[] = []
  const total = (context.rebuild ? context.portfolio_value : context.profile.amount) ?? null
  if (context.rebuild && total) {
    const sells = (report.sells ?? []).filter((sell) => sell.symbol === pick.symbol)
    const places = plannedByAccount(report, context)
      ? (context.accounts ?? []).map((account) => {
          const placed = (pick.allocations ?? []).find((a) => a.portfolio === account.portfolio)
          const now =
            (account.holdings ?? []).find((h) => h.symbol === pick.symbol && !h.money_market)
              ?.value ?? 0
          const weight = placed?.weight ?? 0
          return {
            name: account.name,
            now: now / total,
            weight,
            // Lists made before each account kept Claude's own share scale it with the pick.
            chosen:
              placed?.claude_weight ??
              (pick.weight > 0 ? (weight * pick.claude_weight!) / pick.weight : 0),
            sold: sells.some((s) => s.portfolio === account.portfolio),
            // A buy is worth an order from half a percent of its own account.
            least: REBUILD_TOLERANCE * ((account.value ?? total) / total),
          }
        })
      : [
          {
            name: null,
            now:
              ((context.holdings ?? []).find((h) => h.symbol === pick.symbol && !h.money_market)
                ?.value ?? 0) / total,
            weight: pick.weight,
            chosen: pick.claude_weight,
            sold: sells.length > 0,
            least: REBUILD_TOLERANCE,
          },
        ]
    const act = (change: number, least: number) =>
      change > least ? 'buy' : change < -REBUILD_TOLERANCE ? 'sell' : 'keep'
    const size = (change: number) =>
      units === 'dollars'
        ? `about ${money(Math.abs(change) * total, 'USD', Math.abs(change) * total < 100 ? 2 : 0)}`
        : `${percent(Math.abs(change), 1)} of all the money`
    const orders = places.map((place) => ({
      ...place,
      claude: act(place.chosen - place.now, place.least),
      order: place.sold ? 'sell' : act(place.weight - place.now, place.least),
    }))
    const changed = orders.filter((place) => place.claude !== place.order)
    if (changed.length > 0) {
      const meant = new Set(orders.filter((p) => p.now > 0 || p.chosen > 0).map((p) => p.claude))
      const plan =
        meant.size !== 1
          ? 'other orders for this'
          : meant.has('keep')
            ? 'to keep about what you hold'
            : meant.has('buy')
              ? orders.some((p) => p.now > 0)
                ? 'to buy more'
                : 'to buy this'
              : 'to sell part'
      const steps = orders
        .filter((place) => place.order !== 'keep')
        .map(
          (place) =>
            `${place.order} ${size(place.weight - place.now)}${place.name ? ` in ${place.name}` : ''}`,
        )
      notes.push(
        `Claude planned ${plan}, but PyQxel’s sizing changed that: ${
          steps.length > 0
            ? listed(steps)
            : orders.some((place) => place.now > 0)
              ? 'keep what you hold, with no buy or sell'
              : 'buy none of it'
        }.`,
      )
    }
  }
  // "The smallest position" and the like, once another pick is.
  const words = [pick.thesis, pick.risk, pick.entry, pick.exit].join(' ')
  const others = report.picks.filter((other) => other.symbol !== pick.symbol)
  const ranks = [
    { said: /\b(smallest|lightest|lowest[- ]weight)\b/i, name: 'smallest', sign: 1 },
    { said: /\b(largest|biggest|heaviest|highest[- ]weight)\b/i, name: 'largest', sign: -1 },
  ]
  for (const { said, name, sign } of ranks) {
    if (!said.test(words) || others.length === 0) continue
    const was = others.every(
      (o) => sign * ((o.claude_weight ?? o.weight) - pick.claude_weight!) >= -1e-6,
    )
    const first = others.reduce((a, b) => (sign * (b.weight - a.weight) < 0 ? b : a))
    if (was && sign * (first.weight - pick.weight) < -1e-4)
      notes.push(`After PyQxel’s sizing, ${first.symbol} is the ${name} position, not this one.`)
  }
  if (notes.length === 0) return null
  return `${notes.join(' ')} Follow the orders where Claude’s text differs.`
}

/** One account's orders, when the picks were planned for each account apart. */
export interface AccountOrders {
  portfolio: number
  name: string
  accountType: string | null
  /** What the account's orders are sized from: its whole value when it is rebuilt, its
   * new money otherwise; null when unknown. */
  money: number | null
  /** When rebuilt: its cash, money-market funds included. */
  cash: number | null
  /** Each sale and its steps; `fraction` when it sells a fractional share outright. */
  sells: { sell: PickSell; steps: string[]; fraction: boolean }[]
  /** Each pick planned for the account, and whether it calls for a buy order there. */
  buys: { pick: ClaudePick; steps: string[]; buys: boolean }[]
}

/** Whether a list's orders are shown for each account: it was planned for each, and
 * Claude's split could be used (otherwise the server sent one combined plan). */
export function plannedByAccount(report: PicksReport, context: PicksContext): boolean {
  return (
    context.per_account === true &&
    (context.accounts ?? []).length > 0 &&
    report.picks.some((pick) => (pick.allocations ?? []).length > 0)
  )
}

/** Each account's orders, sells first, then buys, sized in dollars from that account's
 * value (rebuilt) or new money, and shown as percentages of it. `prices` gives each
 * pick's price, for whole shares. */
export function accountOrders(
  report: PicksReport,
  context: PicksContext,
  prices: Map<string, number | null | undefined>,
  units: 'dollars' | 'percent' = 'dollars',
): AccountOrders[] {
  const rebuilt = context.rebuild === true
  const total = (rebuilt ? context.portfolio_value : context.profile.amount) ?? null
  return (context.accounts ?? []).map((account) => {
    const funds = (rebuilt ? account.value : account.new_money) ?? null
    // A share of all the money, as the plan gives it, as a share of this account's.
    const within = (weight: number) => (total && funds ? (weight * total) / funds : weight)
    const held = (symbol: string) =>
      (account.holdings ?? []).find((h) => h.symbol === symbol && !h.money_market)
    const sells = (report.sells ?? [])
      .filter((sell) => sell.portfolio === account.portfolio)
      .map((sell) => {
        const own = held(sell.symbol)
        const holding: PicksHolding | undefined =
          own && own.value != null
            ? {
                symbol: own.symbol,
                shares: own.shares,
                accounts: [account.name],
                value: own.value,
                price: own.value / own.shares,
                weight: funds ? own.value / funds : null,
              }
            : undefined
        const inAccount = { ...sell, target_weight: within(sell.target_weight) }
        return {
          sell,
          steps: sellSteps(inAccount, holding, funds, units, 'the account'),
          fraction: sellsFractions([sell], () => holding),
        }
      })
    const buys = report.picks.flatMap((pick) => {
      const placed = (pick.allocations ?? []).find((a) => a.portfolio === account.portfolio)
      // A pick the limits left no money for has no order here but its sale, if it is held.
      if (!placed || placed.weight <= 0) return []
      const own = held(pick.symbol)
      const buys = needsBuy(within(placed.weight), funds, rebuilt ? (own?.value ?? 0) : undefined)
      const steps = orderSteps(
        { ...pick, weight: within(placed.weight) },
        funds,
        pick.quoted_price ?? prices.get(pick.symbol),
        context.holding_until,
        {
          held: rebuilt ? (own?.value ?? 0) : undefined,
          trimmed: sells.some(({ sell }) => sell.symbol === pick.symbol),
          units,
          afterSales: sells.some(({ sell }) => sell.order_type !== 'limit'),
          of: rebuilt ? 'this account’s value' : 'this account’s new money',
        },
      )
      if (steps.length === 0) {
        // A list made before orders were given: say how much, and leave any order to
        // its card.
        const share = within(placed.weight)
        const size =
          units === 'dollars' && funds
            ? `about ${money(share * funds, 'USD', 0)}`
            : `${percent(share, 1)} of this account’s money`
        steps.push(
          buys
            ? `Bring ${pick.symbol} to ${size}, ordered as its card says.`
            : `Keep ${size} in ${pick.symbol}.`,
        )
      }
      return [{ pick, steps, buys }]
    })
    return {
      portfolio: account.portfolio,
      name: account.name,
      accountType: account.account_type ?? null,
      money: funds,
      cash: rebuilt ? (account.cash ?? null) : null,
      sells,
      buys,
    }
  })
}

/** Whether an order's `limit_check` already gives each return the app would write before
 * it, as Claude's often does: the same figures twice say nothing more. */
export function saysReturns(order: Order): boolean {
  const said = [...(order.limit_check ?? '').matchAll(/(\d{1,4}(?:\.(\d{1,4}))?)\s?%/g)].map(
    (found) => ({
      value: Number(found[1]),
      digits: found[2]?.length ?? 0,
    }),
  )
  return [order.return_at_limit, order.upside_at_limit, order.downside_at_limit].every(
    (share) =>
      share == null ||
      said.some(({ value, digits }) => Number(Math.abs(share * 100).toFixed(digits)) === value),
  )
}
