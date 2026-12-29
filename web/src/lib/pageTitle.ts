/** The browser tab's title for each page, so tabs, bookmarks, history, and search results
 * say which page they are rather than all reading "PyQxel". */

const SITE = 'PyQxel'

/** Titles by the path a page starts with; the first that fits wins. */
const TITLES: [prefix: string, title: string][] = [
  ['/signin/password', 'Choose a password'],
  ['/signin/recover', 'Two-factor recovery'],
  ['/signin', 'Sign in'],
  ['/privacy', 'Privacy'],
  ['/terms', 'Terms'],
  ['/refunds', 'Refunds'],
  ['/markets', 'Markets'],
  ['/portfolio', 'Portfolio'],
  ['/backtest', 'Backtest'],
  ['/screener/refresh', 'Refresh Schedule'],
  ['/screener', 'Screener'],
  ['/picks', 'Claude’s Picks'],
  ['/settings', 'Settings'],
]

/** The title for the page at `pathname`. */
export function pageTitle(pathname: string): string {
  const name = pageName(pathname)
  return name ? `${name} · ${SITE}` : SITE
}

/** The name of the page at `pathname`, a stock's page being named by its symbol; null for
 * the home page and any address with no page. */
export function pageName(pathname: string): string | null {
  const stock = /^\/stocks\/([^/]+)/.exec(pathname)
  if (stock) {
    let symbol = stock[1] ?? ''
    try {
      symbol = decodeURIComponent(symbol)
    } catch {
      // A malformed address keeps its symbol as written.
    }
    return symbol.toUpperCase()
  }
  const found = TITLES.find(([prefix]) => pathname === prefix || pathname.startsWith(`${prefix}/`))
  return found ? found[1] : null
}
