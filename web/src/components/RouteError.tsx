import { Link, useRouteError } from 'react-router'

/** Whether ``error`` is a page's code failing to load, as when PyQxel was updated while
 * this tab stayed open and the old page's files are gone, or the connection dropped. */
function isLoadFailure(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error)
  return /dynamically imported module|Importing a module script failed|Loading chunk|module script/i.test(
    message,
  )
}

/**
 * What shows in place of a page that failed, instead of a blank screen or the router's
 * own error: why, in plain words, and a way to reload or go home. Nothing saved is lost.
 */
export function RouteError() {
  const error = useRouteError()
  const loading = isLoadFailure(error)
  return (
    <main>
      <section className="card stack" style={{ gap: 12, maxWidth: 560, margin: '0 auto' }}>
        <h1>{loading ? 'This page needs a reload' : 'Something went wrong on this page'}</h1>
        <p>
          {loading
            ? 'PyQxel was updated, or the connection dropped, while this page was loading. Reloading gets the current version.'
            : 'The page hit an error it could not recover from. Your saved work is safe; reloading usually fixes it.'}
        </p>
        <div className="filter-row">
          <button type="button" className="button primary" onClick={() => window.location.reload()}>
            Reload
          </button>
          <Link to="/" className="button ghost" reloadDocument>
            Go to the home page
          </Link>
        </div>
        {!loading && error instanceof Error && (
          <details>
            <summary>Details</summary>
            <code style={{ whiteSpace: 'pre-wrap' }}>{error.message}</code>
          </details>
        )}
      </section>
    </main>
  )
}
