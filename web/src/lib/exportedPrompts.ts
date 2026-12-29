// What a prompt for Claude outside the app was built from, and the answers pasted for it,
// kept in this browser so Claude's answer can be saved with it, even after the page is
// reloaded or the sign-in ends.
//
// Each is kept under the account that made it, and read by that account alone: another
// person signing in on the same browser never sees it, and its owner finds it again after
// signing back in. A browser may refuse to store it (its storage full or blocked): it is
// then held while the page is open, and the person is told not to close it
// (`useExportRefused`).

import { useSyncExternalStore } from 'react'
import { accountHere } from './savedState'
import { readStored, storedKeys, writeLocal } from './storage'

const PREFIX = 'pyqxel.exportedPrompt.'
/** Marks the account in a name; kept before v0.5.14, a name had none. */
const OWNED = `${PREFIX}@`

/** Where `account`'s are kept; an account not known yet has its own, never stored. */
const prefixOf = (account: string | null) => `${OWNED}${account ?? ''}.`
const keyOf = (name: string) => prefixOf(accountHere()) + name

/** What this browser did not store, by its key, held for this page load. */
const held = new Map<string, string>()
const watchers = new Set<() => void>()
const changed = () => watchers.forEach((watcher) => watcher())

/** Marks a prompt whose answer was saved, after its name. */
const SAVED = '.saved'

/** Keeps `value` under `name` for the account signed in, or removes what is kept there
 * when it is null. */
export function keepExport<T>(name: string, value: T): void {
  const key = keyOf(name)
  const text = value === null || value === undefined ? null : JSON.stringify(value)
  held.delete(key)
  if (text === null) writeLocal(key, null)
  else if (accountHere() === null) held.set(key, text)
  else if (!writeLocal(key, text)) {
    // What was there belongs to an older prompt: an answer must never be saved with it.
    writeLocal(key, null)
    if (!writeLocal(key, text)) held.set(key, text)
  }
  // A new prompt has no saved answer yet, whatever the one before it had.
  writeLocal(key + SAVED, null)
  changed()
}

/** Notes that the answer to the prompt kept under `name` was saved, and with it what its
 * first pass gave: signing out then need not ask about them. */
export function markExportSaved(name: string): void {
  for (const kept of [name, `${name}-first-pass`])
    if (keptExport(kept) !== null) writeLocal(keyOf(kept) + SAVED, 'true')
}

/** The full names of what this account kept, stored or held for the page. */
const mine = (): string[] => {
  const prefix = prefixOf(accountHere())
  return [...new Set([...storedKeys(), ...held.keys()])].filter((key) => key.startsWith(prefix))
}

/** What this account has here that is in no saved list or report: `answers` pasted from
 * Claude, and `prompts` whose answer was not saved. */
export function unsavedExports(): { answers: boolean; prompts: boolean } {
  const found = { answers: false, prompts: false }
  for (const key of mine()) {
    // The request behind a background prompt is on the server, with the prompt.
    if (key.endsWith(SAVED) || key.endsWith('.picksBackgroundPrompt')) continue
    if (readStored(key + SAVED) !== null) continue
    if (/\.answer$|-article-answers$|-first-pass$/.test(key)) found.answers = true
    else found.prompts = true
  }
  return found
}

/** Removes everything this account kept here, as when it signs out for good. */
export function forgetExports(): void {
  for (const key of mine()) {
    held.delete(key)
    writeLocal(key, null)
  }
  changed()
}

/** The export this account kept, or null when there is none or it cannot be read. */
export function keptExport<T>(name: string): T | null {
  try {
    const key = keyOf(name)
    const text = held.get(key) ?? readStored(key)
    return text ? (JSON.parse(text) as T) : null
  } catch {
    return null
  }
}

function watch(watcher: () => void): () => void {
  watchers.add(watcher)
  return () => watchers.delete(watcher)
}

/** Whether this browser did not store something this account's answer will need, so it
 * lasts only while the page stays open. */
export const useExportRefused = (): boolean =>
  useSyncExternalStore(watch, () =>
    [...held.keys()].some((key) => key.startsWith(prefixOf(accountHere()))),
  )

/** The names of what versions before v0.5.14 kept, which did not say whose it was. */
const unowned = (): string[] =>
  storedKeys().filter(
    (key) =>
      key.startsWith(PREFIX) && !key.startsWith(OWNED) && (readStored(key) ?? 'null') !== 'null',
  )

/** Whether this browser holds prompts whose account is not known, to ask about. */
export const useUnownedExports = (): boolean =>
  useSyncExternalStore(watch, () => accountHere() !== null && unowned().length > 0)

/** Settles whose the prompts kept with no account are: this account's (`mine`), which then
 * finds them again unless it has kept a newer one, or nobody's here, which removes them. */
export function settleUnowned(mine: boolean): void {
  for (const key of unowned()) {
    const name = key.slice(PREFIX.length)
    const text = readStored(key)
    // Removed first, so a nearly full storage has room for it under its new name.
    writeLocal(key, null)
    if (!mine || text === null || keptExport(name) !== null) continue
    if (!writeLocal(keyOf(name), text)) held.set(keyOf(name), text)
  }
  changed()
}
