// Which saved lists of picks a track record measures together: chosen one by one, or
// all at once by a quick choice (every list, none, every list held for one period, or
// those whose holding period has ended).

import { percent } from './format'

/** What a quick choice needs of each saved list. */
export interface RecordCandidate {
  id: string
  horizon: string
  ended: boolean
}

/** Most lists measured together, as the server allows. */
export const MAX_RECORD_LISTS = 20

export interface QuickChoice {
  key: string
  label: string
  ids: string[]
}

/** The quick choices for `lists`: every list, none, one per holding period held by
 * two lists or more, and the ended ones when some have and some have not. */
export function quickChoices(lists: RecordCandidate[]): QuickChoice[] {
  const choices: QuickChoice[] = [
    { key: 'all', label: `All (${lists.length})`, ids: lists.map((list) => list.id) },
    { key: 'none', label: 'None', ids: [] },
  ]
  const byHorizon = new Map<string, string[]>()
  for (const list of lists)
    byHorizon.set(list.horizon, [...(byHorizon.get(list.horizon) ?? []), list.id])
  if (byHorizon.size > 1) {
    for (const [horizon, ids] of byHorizon)
      if (ids.length >= 2)
        choices.push({ key: `h:${horizon}`, label: `All held ${horizon} (${ids.length})`, ids })
  }
  const ended = lists.filter((list) => list.ended).map((list) => list.id)
  if (ended.length > 0 && ended.length < lists.length)
    choices.push({ key: 'ended', label: `Ended only (${ended.length})`, ids: ended })
  return choices
}

/** `ids` with `id` added or taken out. */
export function toggled(ids: string[], id: string): string[] {
  return ids.includes(id) ? ids.filter((item) => item !== id) : [...ids, id]
}

/** Money a list's buy orders left in cash, as "12% for 1.5 sessions"; "None" when none
 * sat idle, and a dash when the list had no orders to measure. */
export function idleText(
  money: number | null | undefined,
  sessions: number | null | undefined,
): string {
  if (money == null) return '—'
  if (money <= 0 || !sessions) return 'None'
  const count = sessions.toLocaleString('en-US', { maximumFractionDigits: 1 })
  return `${percent(money, 0)} for ${count} session${count === '1' ? '' : 's'}`
}
