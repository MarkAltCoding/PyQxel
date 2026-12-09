// The handoff a recurring list of Claude's Picks writes for the next list, as a labeled
// block in the next picks' additional context: a first line naming the list it came
// from, the note, and a closing marker. The labels keep it apart from anything else the
// person pasted, and let the app find it again, to replace an older handoff or take this
// one back out without touching the rest.

import type { PicksCheck } from '../api/types'
import { shortDate } from './format'

/** The closing line of a handoff block. */
export const HANDOFF_END = '[End of the handoff from Claude’s Picks]'

/** The first line of a handoff block, either apostrophe, with the list's date. */
const HANDOFF_START = /^From Claude['’]s Picks of [^\n]*: its handoff for this list$/m

/** The heading of the part of a handoff that says how the list's limit buys went. */
export const ORDERS_HEADING = 'How its limit buys went, as PyQxel replayed them on daily prices:'

/** The heading of the part of a handoff that lists its checks' flags and advice. */
export const CHECKS_HEADING = 'What checks on this list found, oldest first:'

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** A date-only `YYYY-MM-DD` as "Dec 9, 2026", read as the date it names. */
function day(iso: string): string {
  const [year = 0, month = 1, date = 1] = iso.split('-').map(Number)
  return `${MONTHS[month - 1]} ${date}, ${year}`
}

/** Every flag and piece of advice of a list's `checks`, oldest first, a line each, as the
 * server's `stats/handoff.py: checks_text` writes them; null when there are none. */
export function checksText(checks: readonly PicksCheck[] | null | undefined): string | null {
  const lines: string[] = []
  const ordered = [...(checks ?? [])].sort((a, b) => a.created_at.localeCompare(b.created_at))
  for (const check of ordered) {
    const label = `${day(check.market_day)}, ${check.kind === 'claude' ? 'Claude' : 'automatic'} check`
    for (const flag of check.flags ?? []) lines.push(`- ${label}: ${flag.symbol}: ${flag.title}`)
    // Without buys, the money a sale or trim frees is held as cash.
    const cash = (check.buys ?? []).length ? '' : ', the money held as cash'
    for (const advice of check.advice ?? []) {
      let what = 'keep'
      if (advice.action === 'sell') what = `sell at the next open${cash}`
      else if (advice.action === 'trim') {
        const weight =
          advice.target_weight != null ? ` to ${Math.round(advice.target_weight * 100)}%` : ''
        what = `trim${weight} at the next open${cash}`
      }
      lines.push(`- ${label}: ${advice.symbol}: ${what}. ${advice.reason.trim()}`)
    }
    for (const buy of check.buys ?? [])
      lines.push(
        `- ${label}: ${buy.kind === 'add_to_pick' ? 'add to' : 'buy'} ${buy.symbol}, ${Math.round(buy.weight * 100)}% of the money. ${buy.reason.trim()}`,
      )
  }
  return lines.length ? `${CHECKS_HEADING}\n${lines.join('\n')}` : null
}

/** A list's handoff `note` with `orders`, how its limit buys went, and `checks`
 * (`checksText`) after it; whichever are present, or null when none are. */
export function handoffWithOrders(
  note: string | null | undefined,
  orders: string | null | undefined,
  checks?: string | null,
): string | null {
  const parts = [
    note?.trim(),
    orders?.trim() ? `${ORDERS_HEADING}\n${orders.trim()}` : null,
    checks?.trim(),
  ]
  const text = parts.filter(Boolean).join('\n\n')
  return text || null
}

/** The handoff `text` of the list made at `madeAt`, as the block the context holds. */
export function handoffBlock(text: string, madeAt: string): string {
  return `From Claude’s Picks of ${shortDate(madeAt)}: its handoff for this list\n${text.trim()}\n${HANDOFF_END}`
}

/** Where the first handoff block in `context` starts and ends, or null when it has none. */
function findBlock(context: string): { start: number; end: number } | null {
  const opened = HANDOFF_START.exec(context)
  if (!opened) return null
  const closed = context.indexOf(HANDOFF_END, opened.index)
  if (closed < 0) return null
  return { start: opened.index, end: closed + HANDOFF_END.length }
}

/** Whether `context` holds exactly this `block`. */
export function hasHandoff(context: string, block: string): boolean {
  return context.includes(block)
}

/** `context` with `block` in it: in place of an older handoff block, else after the rest,
 * a blank line between. */
export function withHandoff(context: string, block: string): string {
  const found = findBlock(context)
  if (found) return context.slice(0, found.start) + block + context.slice(found.end)
  const rest = context.trimEnd()
  return rest ? `${rest}\n\n${block}` : block
}

/** `context` without its handoff block, the rest as it was, less the blank line that
 * kept them apart. */
export function withoutHandoff(context: string): string {
  const found = findBlock(context)
  if (!found) return context
  const before = context.slice(0, found.start).replace(/\n*$/, '')
  const after = context.slice(found.end).replace(/^\n*/, '')
  if (!before) return after
  if (!after) return before
  return `${before}\n\n${after}`
}
