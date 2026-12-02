// The account's PyQxel keys as Settings lists them: the ones still working, each sign-in
// (a browser or an app) and each key made for a script, with this device's own marked.

import type { ApiKeyInfo } from '../api/types'

/** Whether a key still works at `now`: not revoked, and not past its expiry. */
export function isActive(key: ApiKeyInfo, now: Date = new Date()): boolean {
  if (key.revoked_at) return false
  return !key.expires_at || new Date(key.expires_at) > now
}

/** Whether `key` is the one this device is signed in with: the API sends each key's first
 * characters, which are random past the `pq_`, so they tell keys apart. */
export function isThisDevice(key: ApiKeyInfo, signedInWith: string | null): boolean {
  return Boolean(signedInWith && key.prefix.length > 3 && signedInWith.startsWith(key.prefix))
}

/** The working keys, this device's first, then the most recently used. */
export function activeKeys(
  keys: ApiKeyInfo[],
  signedInWith: string | null,
  now: Date = new Date(),
): ApiKeyInfo[] {
  const used = (key: ApiKeyInfo) => new Date(key.last_used_at ?? key.created_at).getTime()
  return keys
    .filter((key) => isActive(key, now))
    .sort(
      (a, b) =>
        Number(isThisDevice(b, signedInWith)) - Number(isThisDevice(a, signedInWith)) ||
        used(b) - used(a),
    )
}
