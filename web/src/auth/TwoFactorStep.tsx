import { useState, type FormEvent } from 'react'
import { askTwoFactorRecovery, finishTwoFactorSignIn } from '../api/endpoints'
import type { TwoFactorSignedIn } from '../api/types'
import { ErrorNotice, Notice } from '../components/Notice'
import { RecoveryCodeList } from '../components/RecoveryCodeList'

/**
 * The second step of signing in to an account with two-factor sign-in: a code from the
 * authenticator app, or a recovery code. It follows a password on the website and in the
 * app, and GitHub, Google, or Apple on the website.
 *
 * A sign-in the native app started in the system browser finishes here too, in the
 * browser: the server answers with a `pyqxel://signin` link instead of a key, which this
 * opens to hand the app its one-time code, as released apps expect.
 *
 * When the last recovery code signs in, the server makes a new set, shown here before
 * going on. Someone who lost both the phone and the codes can ask for an email that turns
 * two-factor sign-in off a day later.
 */
export function TwoFactorStep({
  token,
  onSignedIn,
  onCancel,
}: {
  token: string
  onSignedIn: (key: string, next: string) => Promise<void>
  onCancel: () => void
}) {
  const [code, setCode] = useState('')
  const [recovery, setRecovery] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [appLink, setAppLink] = useState<string | null>(null)
  /** A finished sign-in whose new recovery codes are shown before going on. */
  const [fresh, setFresh] = useState<TwoFactorSignedIn | null>(null)
  const [asked, setAsked] = useState<string | null>(null)

  const finish = async (done: TwoFactorSignedIn) => {
    if (done.app_link) {
      setAppLink(done.app_link)
      window.location.href = done.app_link
    } else if (done.key) {
      await onSignedIn(done.key, done.next ?? '/')
    }
  }

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const done = await finishTwoFactorSignIn(token, code.trim())
      if (done.recovery_codes?.length) setFresh(done)
      else await finish(done)
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(false)
    }
  }

  const askRecovery = async () => {
    setBusy(true)
    setError(null)
    try {
      setAsked((await askTwoFactorRecovery(token)).message)
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(false)
    }
  }

  if (appLink) {
    return (
      <div className="stack" style={{ gap: 12 }}>
        <Notice>
          You are signed in. PyQxel should open by itself; if it does not, open it with the button
          below. You can close this tab afterwards.
        </Notice>
        <a className="button primary signin-provider" href={appLink}>
          Open PyQxel
        </a>
      </div>
    )
  }

  if (fresh?.recovery_codes) {
    return (
      <RecoveryCodeList
        codes={fresh.recovery_codes}
        lead="That was your last recovery code, so here is a new set."
        onDone={() => {
          void finish(fresh).catch((caught: unknown) => {
            setFresh(null)
            setError(caught)
          })
        }}
      />
    )
  }

  if (asked) {
    return (
      <div className="stack" style={{ gap: 12 }}>
        <Notice>{asked}</Notice>
        <button type="button" className="link-button" onClick={onCancel}>
          Back to signing in
        </button>
      </div>
    )
  }

  return (
    <form onSubmit={submit} aria-label="Two-factor code">
      <p style={{ color: 'var(--text-secondary)', margin: 0 }}>
        {recovery
          ? 'Enter one of the recovery codes you saved when you turned on two-factor sign-in. Each works once.'
          : 'Your account uses two-factor sign-in. Enter the six-digit code your authenticator app shows for PyQxel.'}
      </p>
      <label className="field">
        <span>{recovery ? 'Recovery code' : 'Code'}</span>
        <input
          key={recovery ? 'recovery' : 'code'}
          autoComplete="one-time-code"
          inputMode={recovery ? 'text' : 'numeric'}
          autoCapitalize="none"
          spellCheck={false}
          required
          // A phone keyboard opens at once, since the code is all this step asks for.
          autoFocus
          maxLength={recovery ? 24 : 7}
          placeholder={recovery ? 'xxxx-xxxx-xxxx-xxxx' : '123456'}
          value={code}
          onChange={(event) => setCode(event.target.value)}
        />
      </label>
      {error !== null && <ErrorNotice error={error} />}
      <button type="submit" className="button primary" disabled={busy || !code.trim()}>
        {busy ? 'Checking…' : 'Continue'}
      </button>
      <div className="signin-links">
        <button
          type="button"
          className="link-button"
          onClick={() => {
            setRecovery(!recovery)
            setCode('')
            setError(null)
          }}
        >
          {recovery ? 'Use the authenticator app' : 'Use a recovery code'}
        </button>
        <button type="button" className="link-button" onClick={onCancel}>
          Start over
        </button>
      </div>
      {recovery && (
        <p className="disclaimer" style={{ margin: 0 }}>
          Lost your phone and your recovery codes?{' '}
          <button type="button" className="link-button" disabled={busy} onClick={askRecovery}>
            Turn off two-factor sign-in by email
          </button>{' '}
          (the emailed link works a day later, for your safety).
        </p>
      )}
    </form>
  )
}
