import { useEffect } from 'react'
import { Link, NavLink, useLocation, useNavigate } from 'react-router'
import { ClaudesPicks } from '../components/ClaudesPicks'

/** Cards of the "Make New Picks" tab, so an older link to /picks#… still finds them. */
const MAKE_CARDS = new Set([
  '#picks-form',
  '#picks-money',
  '#picks-candidates',
  '#picks-research',
  '#picks-schedule',
])

/** Claude's Picks: what Claude would buy from your screener, in two tabs: the lists made
 * so far and how they have done, and the form that asks for a new list. Both are one
 * route's children, so this page (and a list being written) stays mounted between them.
 * The Screener and the Portfolio page link here. */
export function PicksPage() {
  const { pathname, hash } = useLocation()
  const navigate = useNavigate()
  const making = pathname.replace(/\/+$/, '') === '/picks/new'
  useEffect(() => {
    if (!making && MAKE_CARDS.has(hash)) void navigate(`/picks/new${hash}`, { replace: true })
  }, [making, hash, navigate])
  return (
    <div className="stack">
      <header className="page-header">
        <div>
          <h1>Claude’s Picks</h1>
          <div className="subtitle">
            What Claude would buy now from your <Link to="/screener">screener</Link>, and how its
            earlier picks have done
          </div>
        </div>
        <nav className="subtabs" aria-label="Claude’s Picks pages">
          <NavLink to="/picks" end>
            Your Picks
          </NavLink>
          <NavLink to="/picks/new">Make New Picks</NavLink>
        </nav>
      </header>
      <ClaudesPicks tab={making ? 'make' : 'view'} />
    </div>
  )
}
