import { useEffect } from 'react'
import { useIsFetching } from '@tanstack/react-query'
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router'
import { TwoFactorPrompt } from './TwoFactorPrompt'
import { PolicyLinks } from './LegalSection'
import { useAuth } from '../auth/useAuth'
import { useScrollToHash } from '../lib/scrollToHash'
import { AdviceNotice } from './AdviceNotice'
import { SearchBox } from './SearchBox'
import { ThemeToggle } from './ThemeToggle'
import { PageIcon } from './PageIcon'
import { PageSkeleton } from './PageSkeleton'
import { fetchAhead, type PageCode } from '../lib/pageCode'

/** How long the first page may still be asking for data before the other pages' code is
 * fetched anyway, as beside a request that takes minutes. */
const SETTLED_AFTER_MS = 5_000

/** Fetches the other pages' code once the first page has its data. */
function usePagesAhead(pages: readonly PageCode[] | undefined): void {
  const busy = useIsFetching() > 0
  useEffect(() => {
    if (!pages) return
    let stopped = false
    const timer = window.setTimeout(
      () => void fetchAhead(pages, () => stopped),
      busy ? SETTLED_AFTER_MS : 300,
    )
    return () => {
      stopped = true
      window.clearTimeout(timer)
    }
  }, [pages, busy])
}

/** The frame of every page for someone signed in: the top bar, the tabs, and the page.
 * With `waiting`, the frame alone, with the page's outline in it, while the account's
 * saved settings are on their way: it then reads none of them. */
export function Layout({
  waiting = false,
  pages,
}: {
  waiting?: boolean
  /** The pages whose code to fetch ahead. */
  pages?: readonly PageCode[]
}) {
  const navigate = useNavigate()
  const { signOut } = useAuth()
  // The home page has its own large search, so the top bar's would be a second one.
  const home = useLocation().pathname === '/'
  useScrollToHash()
  usePagesAhead(pages)
  return (
    <div className="shell">
      <header className="topbar">
        <NavLink to="/" className="brand">
          <img src="/favicon.svg" alt="" />
          PyQxel
        </NavLink>
        {/* At desktop widths a row of links in the top bar; on a phone a tab bar along the
            bottom of the screen, within reach of a thumb, which also holds Settings. */}
        {/* A tab opens at its heading, however far down the last page was scrolled; one
            opened in a new window or browser tab leaves this page where it is. */}
        <nav
          className="nav"
          aria-label="Main"
          onClick={(event) => {
            if (!event.metaKey && !event.ctrlKey && !event.shiftKey) window.scrollTo(0, 0)
          }}
        >
          <NavLink to="/markets">
            <PageIcon page="markets" />
            <span>Markets</span>
          </NavLink>
          <NavLink to="/portfolio">
            <PageIcon page="portfolio" />
            <span>Portfolio</span>
          </NavLink>
          <NavLink to="/backtest">
            <PageIcon page="backtest" />
            <span>Backtest</span>
          </NavLink>
          <NavLink to="/screener">
            <PageIcon page="screener" />
            <span>Screener</span>
          </NavLink>
          <NavLink to="/picks">
            <PageIcon page="picks" />
            <span className="nav-long">Claude’s Picks</span>
            <span className="nav-short">Picks</span>
          </NavLink>
          <NavLink to="/settings" className="nav-settings">
            <PageIcon page="settings" />
            <span>Settings</span>
          </NavLink>
        </nav>
        <div className="topbar-search">
          {!home && waiting && (
            // Its place kept, so nothing moves when the search comes in.
            <input type="search" disabled aria-label="Search stocks" />
          )}
          {!home && !waiting && (
            <SearchBox
              clearOnSelect
              onSelect={(symbol) => navigate(`/stocks/${encodeURIComponent(symbol)}`)}
            />
          )}
        </div>
        <div className="topbar-actions">
          {!waiting && <ThemeToggle />}
          <NavLink to="/settings" className="button ghost small topbar-settings">
            Settings
          </NavLink>
          <button type="button" className="button ghost small" onClick={signOut}>
            Sign out
          </button>
        </div>
      </header>
      <main>
        {waiting ? (
          <PageSkeleton />
        ) : (
          <>
            <TwoFactorPrompt />
            <Outlet />
          </>
        )}
      </main>
      <AdviceNotice />
      <footer className="footer">
        PyQxel helps investors research securities. Analyses, backtests, and simulations are built
        from historical data and are not investment advice. <PolicyLinks />
      </footer>
    </div>
  )
}
