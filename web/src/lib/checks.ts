// Checks on a list of Claude's Picks: the queries they share, and how their parts are
// named. A check reviews a list partway through its holding period; PyQxel only advises.

import { useQuery } from '@tanstack/react-query'
import { getPicksChecks } from '../api/endpoints'
import type { CheckBuy, CheckFlag, CheckKeys, PicksCheck, PicksChecks } from '../api/types'
import { MARKET_TIME_ZONE, money, shortDate } from './format'

/** The query holding a list's checks and its automatic-check setting. */
export const checksKey = (id: string) => ['picks', 'checks', id] as const

/** The query holding the keys automatic checks run on. */
export const CHECK_KEYS_KEY = ['picks', 'check-keys'] as const

/** Each kind of flag, as its badge names it. */
export const FLAG_LABELS: Record<CheckFlag['kind'], string> = {
  stop_loss: 'Stop-loss',
  take_profit: 'Target',
  earnings: 'Earnings',
  filing: 'SEC filing',
  news: 'News',
}

/** Where the keys checks run on are stored, in words. */
export function keysWhere(source: CheckKeys['source']): string {
  if (source === 'nightly_refresh') return 'your nightly refresh'
  if (source === 'scheduled_picks') return 'your scheduled picks'
  return 'your checks'
}

/** The newest automatic check that flagged something and was not dismissed, if it is the
 * list's newest check; else null. */
export function unseenFlags(data: PicksChecks | undefined): PicksCheck | null {
  const newest = data?.checks?.[0]
  if (!newest || newest.kind !== 'automatic' || newest.seen || (newest.flags ?? []).length === 0)
    return null
  return newest
}

/** A list's checks, shared by its switch, notice, and Saved Checks; nothing is asked for
 * a list never saved (`id` null). */
export function usePicksChecks(id: string | null) {
  return useQuery({
    queryKey: checksKey(id ?? ''),
    queryFn: () => getPicksChecks(id!),
    enabled: id !== null,
  })
}

/** A check's buy order in a line: its kind and price, how long it stays open, what happens
 * if it does not fill, and its own stop-loss and target. */
export function checkBuyOrder(order: CheckBuy['order']): string {
  if (!order) return 'Market buy at the next open'
  const parts: string[] = []
  if (order.order_type === 'market' || order.limit_price == null)
    parts.push('Market buy at the next open')
  else {
    const stop =
      order.order_type === 'stop_limit' && order.stop_price != null
        ? `, once it trades at ${money(order.stop_price)}`
        : ''
    const until = order.cancel_after ? ` through ${shortDate(order.cancel_after)}` : ''
    parts.push(`Limit ${money(order.limit_price)}${stop}${until}`)
    parts.push(order.if_unfilled === 'buy_at_market' ? 'then at market' : 'else cash')
  }
  if (order.stop_loss != null) parts.push(`stop ${money(order.stop_loss)}`)
  if (order.take_profit != null) parts.push(`target ${money(order.take_profit)}`)
  return parts.join(' · ')
}

/** The Claude checks made on the list after `check`, which deleting it deletes too;
 * none for an automatic check, which gives no advice. */
export function laterClaudeChecks(check: PicksCheck, checks: PicksCheck[]): PicksCheck[] {
  if (check.kind !== 'claude') return []
  return checks.filter((other) => other.kind === 'claude' && other.created_at > check.created_at)
}

/** What deleting a check also deletes, in a sentence. */
export function deleteNote(later: number): string {
  if (later === 0) return 'No later checks are affected.'
  return `This also deletes the ${later === 1 ? 'check' : `${later} checks`} made after it, since ${later === 1 ? 'it' : 'they'} assumed its advice was followed.`
}

/** When the first automatic check runs, in words: checks run on the first hourly tick
 * after 6 p.m. ET each trading day (the server's SESSION_READY_HOUR), so on a weekend
 * the next one is Monday's. Market holidays are not known here without the server's
 * NYSE calendar, so a holiday still reads "this evening". */
export function firstCheckNote(now: Date = new Date()): string {
  const weekday = now.toLocaleDateString('en-US', { weekday: 'short', timeZone: MARKET_TIME_ZONE })
  return weekday === 'Sat' || weekday === 'Sun'
    ? 'First check after 6 p.m. ET on the next trading day'
    : 'First check this evening, after 6 p.m. ET'
}
