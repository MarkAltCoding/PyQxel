import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router'
import { SignInAgreement } from '../components/LegalSection'
import { useQuery } from '@tanstack/react-query'
import { apiUrl } from '../api/client'
import { collectAppSignIn, getPasswordSignIn, getSignInProviders } from '../api/endpoints'
import {
  forgetNativeSignIn,
  isNativeApp,
  pendingVerifier,
  startNativeSignIn,
} from '../auth/nativeSignIn'
import {
  forgetSignInStarted,
  markSignInStarted,
  signInStartedRecently,
} from '../auth/pendingSignIn'
import { PasswordSignIn } from '../auth/PasswordSignIn'
import { TwoFactorStep } from '../auth/TwoFactorStep'
import { useAuth } from '../auth/useAuth'
import { ErrorNotice, Notice } from '../components/Notice'
import { OpenInBrowserDialog } from '../components/OpenInBrowserDialog'

/** What a GitHub, Google, or Apple sign-in sends back in the URL fragment, which never
 * reaches a server: an API key (or, in the native app, a one-time code for one) and the
 * page to return to, or why signing in failed; or, for an account with two-factor
 * sign-in, the token to finish with a code. */
function readFragment(hash: string): {
  key: string | null
  code: string | null
  next: string
  error: string | null
  twoFactor: string | null
} {
  const params = new URLSearchParams(hash.replace(/^#/, ''))
  const next = params.get('next') ?? '/'
  return {
    key: params.get('key'),
    code: params.get('code'),
    // Only pages on this site, as the server also checks.
    next: next.startsWith('/') && !next.startsWith('//') ? next : '/',
    error: params.get('error'),
    twoFactor: params.get('two_factor'),
  }
}

export function SignInPage() {
  const { apiKey, signIn } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [key, setKey] = useState('')
  const [remember, setRemember] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  /** Whether this page runs in the native app, which signs in through the system browser. */
  const native = isNativeApp()
  /** Set once the native app has opened a sign-in in the system browser. */
  const [waitingFor, setWaitingFor] = useState<string | null>(null)
  /** The provider the native app asks before leaving for the browser with. */
  const [confirming, setConfirming] = useState<{ name: string; label: string } | null>(null)
  // Read on every change, since a sign-in can also come back to a page already open.
  const fragment = useMemo(() => readFragment(location.hash), [location.hash])
  const [returnTo, setReturnTo] = useState<string | null>(null)
  /** The fragment being handled, so the same one is not handled twice. */
  const finishing = useRef<string | null>(null)
  const from = (location.state as { from?: string } | null)?.from ?? '/'
  /** A sign-in waiting for its two-factor code. It needs no mark of having been started
   * here: it gives nothing without a code from the account's own authenticator app, and
   * one the native app started in this browser could not have left a mark. */
  /** The token finished or given up, which the router's location still holds after the
   * address bar is cleared. */
  const [doneToken, setDoneToken] = useState<string | null>(null)
  const waitingForCode =
    fragment.twoFactor && fragment.twoFactor !== doneToken
      ? { token: fragment.twoFactor, next: fragment.next }
      : null
  const providers = useQuery({ queryKey: ['sign-in-providers'], queryFn: getSignInProviders })
  const offered = Array.isArray(providers.data) ? providers.data : []
  const passwords = useQuery({ queryKey: ['password-sign-in'], queryFn: getPasswordSignIn })
  const passwordInfo = passwords.data?.available ? passwords.data : null
  /** Any way to sign in besides an API key, which then needs no account made by hand. */
  const selfServe = offered.length > 0 || passwordInfo !== null

  // What came back is trusted only when this tab (or, in the native app, the app) started
  // the sign-in, so a link carrying someone else's key, or a message of their own, is
  // ignored. The website takes a key; the app only a code, which it collects its key with.
  const credential = native ? fragment.code : fragment.key
  const returned = Boolean(credential || fragment.error)
  // Read once for each fragment that comes back, before the effect uses up the mark.
  const { verifier, trusted } = useMemo(() => {
    const waiting = native && (credential || fragment.error) ? pendingVerifier() : null
    const started = native ? waiting !== null : signInStartedRecently()
    return { verifier: waiting, trusted: Boolean(credential || fragment.error) && started }
  }, [native, credential, fragment.error])
  const returnedError = !returned
    ? null
    : !trusted
      ? native
        ? 'That sign-in was not started in this app, or took too long, so it was ignored. Sign in below.'
        : 'That sign-in was not started in this browser tab, so it was ignored. Sign in below.'
      : credential
        ? null
        : fragment.error

  // It is taken out of the address bar and history at once, then a trusted key is kept.
  useEffect(() => {
    if (!returned || finishing.current === location.hash) return
    finishing.current = location.hash
    window.history.replaceState(window.history.state, '', location.pathname)
    forgetSignInStarted()
    forgetNativeSignIn()
    setWaitingFor(null)
    if (!trusted || !credential) return
    const key =
      native && verifier
        ? collectAppSignIn(credential, verifier).then((issued) => issued.key)
        : Promise.resolve(credential)
    key
      .then((issued) => signIn(issued, true))
      .then(() => setReturnTo(fragment.next))
      .catch((caught: unknown) => setError(caught))
  }, [
    native,
    returned,
    trusted,
    credential,
    verifier,
    fragment,
    location.hash,
    location.pathname,
    signIn,
  ])

  // The token is taken out of the address bar and history; the code step keeps it.
  useEffect(() => {
    if (!fragment.twoFactor) return
    window.history.replaceState(window.history.state, '', location.pathname)
    forgetSignInStarted()
  }, [fragment.twoFactor, location.pathname])

  if (waitingForCode) {
    return (
      <main>
        <section className="card signin stack" style={{ gap: 18 }}>
          <h1>Enter Your Code</h1>
          <TwoFactorStep
            token={waitingForCode.token}
            onSignedIn={async (issued, next) => {
              await signIn(issued, true)
              setReturnTo(next)
              setDoneToken(waitingForCode.token)
            }}
            onCancel={() => {
              setDoneToken(waitingForCode.token)
              navigate('/signin', { replace: true })
            }}
          />
        </section>
      </main>
    )
  }

  if (apiKey) return <Navigate to={returnTo ?? from} replace />

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await signIn(key, remember)
      navigate(from, { replace: true })
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(false)
    }
  }

  /** Opens the sign-in in the system browser; the app is opened again when it is done. */
  const openInBrowser = (provider: string, label: string) => {
    setConfirming(null)
    setError(null)
    startNativeSignIn(provider, from)
      .then(() => setWaitingFor(label))
      .catch((caught: unknown) => setError(caught))
  }

  if (credential && error === null && returnedError === null) {
    return (
      <main>
        <section className="card signin">
          <p className="subtitle">Signing you in…</p>
        </section>
      </main>
    )
  }

  return (
    <main>
      <section className="card signin stack" style={{ gap: 18 }}>
        <div>
          <h1>Sign in to PyQxel</h1>
          <p className="subtitle" style={{ marginTop: 6, color: 'var(--text-secondary)' }}>
            Research stocks with price charts, risk models, backtests, and reports Claude writes, on
            data keys of your own. Free plans work.
          </p>
          {selfServe && (
            <p className="subtitle" style={{ marginTop: 6, color: 'var(--text-secondary)' }}>
              {passwordInfo === null
                ? 'New here? Signing in creates your account.'
                : offered.length > 0
                  ? 'New here? Continuing with a provider creates your account, or choose Make an account below to use your email.'
                  : 'New here? Choose Make an account below.'}
            </p>
          )}
        </div>
        {returnedError && <Notice tone="error">{returnedError}</Notice>}
        {waitingFor && (
          <Notice>
            Finish signing in with {waitingFor} in your browser. PyQxel opens again when you are
            done.
          </Notice>
        )}
        {offered.length > 0 && (
          <div className="stack" style={{ gap: 10 }}>
            {offered.map((provider) =>
              native ? (
                <button
                  key={provider.name}
                  type="button"
                  className="button signin-provider"
                  onClick={() => setConfirming(provider)}
                >
                  Continue with {provider.label}
                </button>
              ) : (
                <a
                  key={provider.name}
                  className="button signin-provider"
                  onClick={markSignInStarted}
                  href={apiUrl(
                    `/api/v1/auth/${provider.name}/start?${new URLSearchParams({ next: from })}`,
                  )}
                >
                  Continue with {provider.label}
                </a>
              ),
            )}
          </div>
        )}
        {passwordInfo && (
          <>
            {offered.length > 0 && <div className="signin-divider">or use your email</div>}
            <PasswordSignIn
              native={native}
              minLength={passwordInfo.min_length}
              onSignedIn={async (issued) => {
                await signIn(issued, true)
                navigate(from, { replace: true })
              }}
            />
          </>
        )}
        <form onSubmit={submit} aria-label="Sign in with an API key">
          {selfServe && <div className="signin-divider">or use an API key</div>}
          {!selfServe && (
            <p className="subtitle" style={{ color: 'var(--text-secondary)' }}>
              Use your API key (it starts with <code>pq_</code>).
            </p>
          )}
          <label className="field">
            <span>API key</span>
            <input
              type="password"
              // Not "current-password", so a password manager fills the email form instead.
              autoComplete="off"
              spellCheck={false}
              required
              value={key}
              onChange={(event) => setKey(event.target.value)}
              placeholder="pq_…"
            />
          </label>
          <label className="checkbox">
            <input
              type="checkbox"
              checked={remember}
              onChange={(event) => setRemember(event.target.checked)}
            />
            Keep me signed in on this browser
          </label>
          {error !== null && <ErrorNotice error={error} />}
          <button type="submit" className="button primary" disabled={busy || !key.trim()}>
            {busy ? 'Checking…' : 'Sign in with key'}
          </button>
          {!selfServe && (
            <p className="disclaimer">
              No key? Whoever runs this PyQxel server creates accounts with{' '}
              <code>python -m app.jobs.users create</code>, or can turn on signing in with an email,
              GitHub, or Google.
            </p>
          )}
        </form>
        {confirming && (
          <LeaveForBrowser
            label={confirming.label}
            onCancel={() => setConfirming(null)}
            onContinue={() => openInBrowser(confirming.name, confirming.label)}
          />
        )}
        <SignInAgreement action="signing in" />
      </section>
    </main>
  )
}

/** Asks before the native app hands the person to the system browser to sign in. */
function LeaveForBrowser({
  label,
  onCancel,
  onContinue,
}: {
  label: string
  onCancel: () => void
  onContinue: () => void
}) {
  return (
    <OpenInBrowserDialog
      title={`Sign in with ${label} in your browser?`}
      continueLabel="Continue"
      onCancel={onCancel}
      onContinue={onContinue}
    >
      <p style={{ margin: 0 }}>
        PyQxel opens your web browser to sign you in with {label}. When you finish, the browser
        brings you back to PyQxel. It may ask first whether to open PyQxel.
      </p>
    </OpenInBrowserDialog>
  )
}
