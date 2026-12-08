// The handoff a recurring list of Claude's Picks writes for the next list, as a labeled
// block in the next picks' additional context: a first line naming the list it came
// from, the note, and a closing marker. The labels keep it apart from anything else the
// person pasted, and let the app find it again, to replace an older handoff or take this
// one back out without touching the rest.

import { shortDate } from './format'

/** The closing line of a handoff block. */
export const HANDOFF_END = '[End of the handoff from Claude’s Picks]'

/** The first line of a handoff block, either apostrophe, with the list's date. */
const HANDOFF_START = /^From Claude['’]s Picks of [^\n]*: its handoff for this list$/m

/** The heading of the part of a handoff that says how the list's limit buys went. */
export const ORDERS_HEADING = 'How its limit buys went, as PyQxel replayed them on daily prices:'

/** A list's handoff `note` with `orders`, how its limit buys went, after it; either alone
 * when the other is missing, or null when both are. */
export function handoffWithOrders(
  note: string | null | undefined,
  orders: string | null | undefined,
): string | null {
  const parts = [note?.trim(), orders?.trim() ? `${ORDERS_HEADING}\n${orders.trim()}` : null]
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
