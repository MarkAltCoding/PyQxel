import { useLocation } from 'react-router'
import { pageName } from '../lib/pageTitle'

/** A page's heading and the outline of its cards, shown while its code or the account's
 * saved settings are still on their way. */
export function PageSkeleton() {
  const name = pageName(useLocation().pathname)
  return (
    <div className="stack" data-skeleton>
      <header className="page-header">
        <div>
          {name && <h1>{name}</h1>}
          <div className="subtitle" role="status">
            Loading…
          </div>
        </div>
      </header>
      <CardSkeleton />
      <CardSkeleton />
    </div>
  )
}

/** The outline of a card whose contents are on their way. */
export function CardSkeleton() {
  return (
    <div className="card skeleton-card" aria-hidden="true">
      <div className="skeleton-line" />
      <div className="skeleton-line" />
      <div className="skeleton-line" />
    </div>
  )
}
