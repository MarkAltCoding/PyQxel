import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { cancelTwoFactorRecoveryByLink, finishTwoFactorRecovery } from '../api/endpoints'
import { ErrorNotice, Notice } from '../components/Notice'

/** The token of the emailed link, to finish (`token`) or to cancel (`cancel`), read once
 * from the fragment and then taken out of the address bar and history. */
function takeLink(): { kind: 'finish' | 'cancel'; token: string } | null {
  const params = new URLSearchParams(window.location.hash.replace(/^#/, ''))
  const finish = params.get('token')
  const cancel = params.get('cancel')
  if (finish || cancel) {
    window.history.replaceState(window.history.state, '', window.location.pathname)
  }
  if (cancel) return { kind: 'cancel', token: cancel }
  return finish ? { kind: 'finish', token: finish } : null
}

/**
 * Where a recovery email's links lead: turning two-factor sign-in off once the link's day
 * has passed, or canceling it. Each waits for a click, so nothing happens just because a
 * link was opened.
 */
export function RecoverPage() {
  const [link] = useState(takeLink)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [done, setDone] = useState<string | null>(null)

  useEffect(() => {
    document.title = 'Two-factor recovery · PyQxel'
  }, [])

  const run = async () => {
    if (!link) return
    setBusy(true)
    setError(null)
    try {
      const result =
        link.kind === 'cancel'
          ? await cancelTwoFactorRecoveryByLink(link.token)
          : await finishTwoFactorRecovery(link.token)
      setDone(result.message)
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(false)
    }
  }

  return (
    <main>
      <section className="card signin stack" style={{ gap: 18 }}>
        <h1>{link?.kind === 'cancel' ? 'Cancel the Recovery' : 'Turn Off Two-Factor Sign-In'}</h1>
        {!link ? (
          <Notice tone="error">
            This page needs the link from your email. Open the link exactly as it came.
          </Notice>
        ) : done ? (
          <Notice>{done}</Notice>
        ) : (
          <>
            <p style={{ color: 'var(--text-secondary)', margin: 0 }}>
              {link.kind === 'cancel'
                ? 'Two-factor sign-in stays on, and the emailed link to turn it off stops working.'
                : 'This turns two-factor sign-in off for your account and signs out every device. Then sign in with your password, GitHub, or Google, and turn it on again in Settings with your new phone.'}
            </p>
            {error !== null && <ErrorNotice error={error} />}
            <button
              type="button"
              className={link.kind === 'cancel' ? 'button primary' : 'button danger'}
              disabled={busy}
              onClick={run}
            >
              {busy
                ? 'Working…'
                : link.kind === 'cancel'
                  ? 'Cancel the recovery'
                  : 'Turn off two-factor sign-in'}
            </button>
          </>
        )}
        <Link to="/signin" className="link-button">
          Go to sign in
        </Link>
      </section>
    </main>
  )
}
