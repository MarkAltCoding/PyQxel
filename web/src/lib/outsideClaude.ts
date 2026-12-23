// The effort used for an analysis written by Claude outside the app, as the person notes it
// beside the pasted answer, so a saved report and its performance say exactly what wrote
// it. Claude names its own model in the answer, but it cannot tell its effort: that is a
// setting of the request, not something it reads. The last choice is remembered, since
// most people keep to one setup.

import { MARKET_TIME_ZONE, marketDay, shortDate } from './format'
import { readStored, writeStored } from './storage'

export type OutsideEffort = 'low' | 'medium' | 'high' | 'xhigh' | 'max'

const KEY = 'pyqxel.outsideEffort'

export const OUTSIDE_EFFORTS: { value: OutsideEffort | ''; label: string }[] = [
  { value: '', label: 'Not noted' },
  { value: 'low', label: 'Low' },
  { value: 'medium', label: 'Medium' },
  { value: 'high', label: 'High' },
  { value: 'xhigh', label: 'Extra-high' },
  { value: 'max', label: 'Maximum' },
]

export function storedOutsideEffort(): OutsideEffort | null {
  const stored = readStored(KEY)
  return OUTSIDE_EFFORTS.some((effort) => effort.value === stored && stored !== '')
    ? (stored as OutsideEffort)
    : null
}

export function storeOutsideEffort(effort: OutsideEffort | null): void {
  writeStored(KEY, effort ?? '')
}

/** The message a person sends with a picks prompt on claude.ai, so that Claude knows who
 * asks and why. It is true for anyone who uses PyQxel, and it is theirs to send: it is
 * never put in the file or in what the app sends Claude itself. */
export const PICKS_OPENING =
  'I made this prompt with PyQxel, an investment research app I use. I know the picks aren’t financial advice and the decisions are mine. Please follow the file’s instructions.'

/** What to tell Claude with a long prompt, so that it reads the tables rather than
 * screening them by code alone, as it did with an 835,000-token list of picks. */
export const READ_WHOLE_ASK =
  'Read the whole file before you answer, every row of each table included. Do not narrow the candidates by one combined score with code: weigh the leading candidates yourself, one by one, on all their figures and news.'

/** The message a person sends with each part of the whole screener's first pass on
 * claude.ai. Sent bare, a part was declined there in December 2026 as personalized
 * investment advice, so it says what the part is: one piece of a shortlist for a second
 * pass, not a list of trades. Like `PICKS_OPENING`, it is never put in the file. A long
 * part (`long`) also asks Claude to read it whole. */
export function firstPassOpening(part: number, of: number, long = false): string {
  const which = of > 1 ? `It is part ${part} of ${of} of the first pass` : 'It is the first pass'
  const message =
    `I made this prompt with PyQxel, an investment research app I use. ${which}, the first of two steps: it only shortlists candidates for a second pass to weigh, and it is not a list of trades. ` +
    'I know this isn’t financial advice and the decisions are mine. Please follow the file’s instructions.'
  return long ? `${message} ${READ_WHOLE_ASK}` : message
}

/** A calendar day ("2026-12-07") moved by `days`. */
function addDays(day: string, days: number): string {
  const date = new Date(`${day}T12:00:00Z`)
  date.setUTCDate(date.getUTCDate() + days)
  return date.toISOString().slice(0, 10)
}

/** The first weekday after `day`: the first session a list made from that day's data
 * can trade in, holidays aside. */
function nextWeekday(day: string): string {
  let next = addDays(day, 1)
  while ([0, 6].includes(new Date(`${next}T12:00:00Z`).getUTCDay())) next = addDays(next, 1)
  return next
}

/** Minutes past midnight in New York at `now`. */
function marketMinutes(now: Date): number {
  const [hour = 0, minute = 0] = now
    .toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: MARKET_TIME_ZONE })
    .split(':')
    .map(Number)
  return hour * 60 + minute
}

/**
 * A warning when a prompt's data is so old that the period it plans has begun or ended,
 * since Claude may then decline to plan it and its prices are out of date; null while the
 * period is still ahead. `today` is the day of the prompt's data. The period counts as
 * begun from the open (9:30 a.m. ET) of the first weekday after it, and as ended at
 * `holdingUntil` where the prompt gives it.
 */
export function staleWeekNotice(
  today: string,
  horizon: string,
  holdingUntil: string | null | undefined,
  now: Date = new Date(),
): string | null {
  // A prompt without a readable day of data is not judged.
  if (!/^\d{4}-\d{2}-\d{2}$/.test(today ?? '')) return null
  const first = nextWeekday(today)
  const day = marketDay(now)
  const begun = day > first || (day === first && marketMinutes(now) >= 9 * 60 + 30)
  if (!begun) return null
  const ended = holdingUntil != null && now.getTime() >= new Date(holdingUntil).getTime()
  const state = ended ? 'has already ended' : 'is already under way'
  return `This prompt’s data is from ${shortDate(today)}, and the ${horizon} it plans ${state}. Claude may decline to plan a period that has begun, and the prices in it are out of date: get a fresh prompt to plan from today’s data.`
}
