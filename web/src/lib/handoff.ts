// The handoff a recurring list of Claude's Picks writes for the next list, as a labeled
// block in the next picks' additional context: a first line naming the list it came
// from, the note, and a closing marker. The labels keep it apart from anything else the
// person pasted, and let the app find it again, to replace an older handoff or take this
// one back out without touching the rest.

import type { PicksCheck } from '../api/types'
import { MARKET_TIME_ZONE, shortDate } from './format'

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

/** The parts of New York's clock, read the same on every device. */
const NEW_YORK = new Intl.DateTimeFormat('en-US', {
  timeZone: MARKET_TIME_ZONE,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

/** A moment's New York day ("2026-12-11") and its time as "4:05 PM ET", as the server's
 * `stats/handoff.py: _moment` writes it (built from parts, since browsers differ in the
 * space they put before "PM"). */
function newYork(iso: string): { day: string; time: string } {
  const parts = Object.fromEntries(
    NEW_YORK.formatToParts(new Date(iso)).map((part) => [part.type, part.value]),
  )
  const hour = Number(parts.hour) % 24
  const time = `${hour % 12 || 12}:${parts.minute} ${hour < 12 ? 'AM' : 'PM'} ET`
  return { day: `${parts.year}-${parts.month}-${parts.day}`, time }
}

/** The line that heads a check's part of the handoff: its kind, when it was made, and the
 * trading day whose prices it read, when that is an earlier day. */
function checkHeading(check: PicksCheck): string {
  const made = newYork(check.created_at)
  const kind = check.kind === 'claude' ? 'Claude check' : 'Automatic check'
  let heading = `${kind} made ${day(made.day)}, ${made.time}`
  if (check.market_day !== made.day) heading += `, on prices through ${day(check.market_day)}`
  return `${heading}:`
}

/** What follows a serious filing's flag in the handoff, so the next list weighs it as the
 * app and the email mark it; as `app/stats/handoff.py: SERIOUS_MARK`. */
const SERIOUS_MARK = ' (a serious filing, of a kind that often comes before large losses)'

/** What a list's `checks` found, oldest first, each under a line saying when it was made:
 * its summary, flags, advice, buys, and note for the next list, a line each, as the
 * server's `stats/handoff.py: checks_text` writes them; null when there are none. */
export function checksText(checks: readonly PicksCheck[] | null | undefined): string | null {
  const parts: string[] = []
  const ordered = [...(checks ?? [])].sort((a, b) => a.created_at.localeCompare(b.created_at))
  for (const check of ordered) {
    const lines: string[] = []
    if (check.kind === 'claude' && check.summary?.trim())
      lines.push(`In short: ${check.summary.trim()}`)
    for (const flag of check.flags ?? [])
      lines.push(`- ${flag.symbol}: ${flag.title}${flag.serious ? SERIOUS_MARK : ''}`)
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
      lines.push(`- ${advice.symbol}: ${what}. ${advice.reason.trim()}`)
    }
    for (const buy of check.buys ?? [])
      lines.push(
        `- ${buy.kind === 'add_to_pick' ? 'Add to' : 'Buy'} ${buy.symbol}, ${Math.round(buy.weight * 100)}% of the money. ${buy.reason.trim()}`,
      )
    if (check.next_picks_note?.trim())
      lines.push(
        `Its note for the next list, as the person’s last check before it:\n${check.next_picks_note.trim()}`,
      )
    if (lines.length) parts.push([checkHeading(check), ...lines].join('\n'))
  }
  return parts.length ? `${CHECKS_HEADING}\n\n${parts.join('\n\n')}` : null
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
