// Which cards a person has minimized, by card id, remembered for their account: a card
// they set aside stays set aside on every visit and device until they show it again.
// Cards are open by default; this only ever lists the ones put away.

import { useSyncExternalStore } from 'react'
import { readStored, writeStored } from './storage'

const KEY = 'pyqxel.collapsedCards'

const listeners = new Set<() => void>()

function read(): string[] {
  try {
    const parsed: unknown = JSON.parse(readStored(KEY) ?? '[]')
    return Array.isArray(parsed) ? parsed.filter((id) => typeof id === 'string') : []
  } catch {
    return []
  }
}

// The stored list, kept parsed so each card's render compares the same array.
let cached: { raw: string | null; ids: string[] } = { raw: null, ids: [] }

function snapshot(): string[] {
  const raw = readStored(KEY)
  if (raw !== cached.raw) cached = { raw, ids: read() }
  return cached.ids
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** Minimizes the card with this id, or shows it again, for every page that shows it. */
export function setCardCollapsed(id: string, collapsed: boolean): void {
  const ids = snapshot().filter((other) => other !== id)
  writeStored(KEY, JSON.stringify(collapsed ? [...ids, id] : ids))
  listeners.forEach((listener) => listener())
}

/** Whether the card with this id is minimized; a card with no id is never remembered. */
export function useCardCollapsed(id: string | undefined): boolean {
  const ids = useSyncExternalStore(subscribe, snapshot)
  return id !== undefined && ids.includes(id)
}
