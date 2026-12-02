// What saved work says of the PyQxel version that made it, and this app's own version.

/** This app's version, built in from package.json. */
export const APP_VERSION: string = __APP_VERSION__

/** "made with PyQxel 0.1.0", "made with a pre-release PyQxel", or `null` for work saved
 * before versions were recorded. */
export function madeWith(version: string | null | undefined): string | null {
  if (!version) return null
  return version === 'pre-release'
    ? 'made with a pre-release PyQxel'
    : `made with PyQxel ${version}`
}
