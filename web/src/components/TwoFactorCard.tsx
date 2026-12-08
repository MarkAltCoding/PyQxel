import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  cancelTwoFactorRecovery,
  disableTwoFactor,
  enableTwoFactor,
  getTwoFactor,
  replaceRecoveryCodes,
  startTwoFactor,
} from '../api/endpoints'
import type { TwoFactorSetup } from '../api/types'
import { dateTime, shortDate } from '../lib/format'
import { InfoTip } from './InfoTip'
import { ErrorNotice, Notice } from './Notice'
import { QrCode } from './QrCode'
import { RecoveryCodeList } from './RecoveryCodeList'
import { Card } from '../components/Card'

const STATUS_QUERY = ['two-factor'] as const

/**
 * Two-factor sign-in: turning it on with an authenticator app (a QR code, then a code from
 * it), the recovery codes shown once, making new ones, and turning it off. Making new
 * codes and turning it off need a current code, so a stolen sign-in alone cannot do either.
 */
export function TwoFactorCard() {
  const queryClient = useQueryClient()
  const status = useQuery({ queryKey: STATUS_QUERY, queryFn: getTwoFactor })
  const left = status.data?.recovery_codes_left ?? 0
  /** The secret being set up, until a code from it turns two-factor sign-in on. */
  const [setup, setSetup] = useState<TwoFactorSetup | null>(null)
  /** Recovery codes just made, shown until put away. */
  const [codes, setCodes] = useState<string[] | null>(null)
  const [signedOut, setSignedOut] = useState(0)
  /** Which change asks for a current code. */
  const [asking, setAsking] = useState<'codes' | 'off' | 'cancel' | null>(null)
  const refresh = () => queryClient.invalidateQueries({ queryKey: STATUS_QUERY })

  const start = useMutation({ mutationFn: startTwoFactor, onSuccess: setSetup })
  const recoveryAt = status.data?.recovery_ready_at ?? null

  return (
    <Card title="Two-Factor Sign-In" id="two-factor" className="card stack" style={{ gap: 14 }}>
      <div>
        <div className="heading-with-info">
          <h2>Two-Factor Sign-In</h2>
          <InfoTip topic="twoFactor" />
        </div>
        <p className="subtitle">
          Ask for a code from an authenticator app on your phone each time you sign in, so a stolen
          password is not enough.
        </p>
      </div>
      {status.error !== null && <ErrorNotice error={status.error} />}
      {codes ? (
        <RecoveryCodeList
          codes={codes}
          signedOut={signedOut}
          onDone={() => {
            setCodes(null)
            setSignedOut(0)
          }}
        />
      ) : status.data && !status.data.available ? (
        <Notice>This server cannot turn on two-factor sign-in.</Notice>
      ) : status.data?.enabled ? (
        <>
          <p style={{ margin: 0 }}>
            <span className="badge good">On</span> since {shortDate(status.data.enabled_at)}.{' '}
            {left === 1 ? '1 recovery code left.' : `${left} recovery codes left.`}
          </p>
          {recoveryAt && (
            <Notice tone="warning">
              Someone asked to turn two-factor sign-in off by email, saying the phone and codes are
              lost; it happens at {dateTime(recoveryAt)} unless canceled. If that was not you,
              cancel it with a code and choose a new password.{' '}
              <button type="button" className="link-button" onClick={() => setAsking('cancel')}>
                Cancel it
              </button>
            </Notice>
          )}
          {left <= 3 && (
            <Notice tone="warning">
              You are running low on recovery codes. Make new ones and save them.
            </Notice>
          )}
          {asking ? (
            <CodeCheck
              key={asking}
              action={asking}
              onCancel={() => setAsking(null)}
              onDone={(made) => {
                setAsking(null)
                if (made) setCodes(made)
                void refresh()
              }}
            />
          ) : (
            <div className="two-factor-actions">
              <button type="button" className="button" onClick={() => setAsking('codes')}>
                Make new recovery codes
              </button>
              <button type="button" className="button danger" onClick={() => setAsking('off')}>
                Turn off
              </button>
            </div>
          )}
        </>
      ) : setup ? (
        <SetupSteps
          setup={setup}
          onCancel={() => setSetup(null)}
          onDone={(made, out) => {
            setSetup(null)
            setCodes(made)
            setSignedOut(out)
            void refresh()
          }}
        />
      ) : status.data ? (
        <>
          {start.error !== null && <ErrorNotice error={start.error} />}
          <div>
            <button
              type="button"
              className="button primary"
              disabled={start.isPending}
              onClick={() => start.mutate()}
            >
              {start.isPending ? 'Starting…' : 'Turn on two-factor sign-in'}
            </button>
          </div>
        </>
      ) : null}
    </Card>
  )
}

/** Scanning the new secret and confirming it with a code, with the choice to sign out
 * every other device. */
function SetupSteps({
  setup,
  onCancel,
  onDone,
}: {
  setup: TwoFactorSetup
  onCancel: () => void
  onDone: (codes: string[], signedOut: number) => void
}) {
  const [code, setCode] = useState('')
  const [signOutOthers, setSignOutOthers] = useState(true)
  const enable = useMutation({
    mutationFn: () => enableTwoFactor(code.trim(), signOutOthers),
    onSuccess: (made) => onDone(made.recovery_codes, made.signed_out ?? 0),
  })
  const submit = (event: FormEvent) => {
    event.preventDefault()
    enable.mutate()
  }
  return (
    <form className="stack" style={{ gap: 14 }} onSubmit={submit} aria-label="Set up two-factor">
      <ol className="two-factor-steps">
        <li>
          Open an authenticator app on your phone (such as Google Authenticator, Microsoft
          Authenticator, 1Password, or Authy), add an account, and scan this code.
          <div className="two-factor-qr">
            <QrCode text={setup.uri} label="QR code to add PyQxel to an authenticator app" />
          </div>
          <details>
            <summary>Cannot scan it? Type this key instead</summary>
            <code className="two-factor-secret">
              {setup.secret.replace(/(.{4})/g, '$1 ').trim()}
            </code>
          </details>
        </li>
        <li>
          <label className="field">
            <span>Enter the six-digit code the app shows for PyQxel</span>
            <input
              autoComplete="one-time-code"
              inputMode="numeric"
              maxLength={7}
              required
              value={code}
              onChange={(event) => setCode(event.target.value)}
            />
          </label>
        </li>
      </ol>
      <label className="checkbox">
        <input
          type="checkbox"
          checked={signOutOthers}
          onChange={(event) => setSignOutOthers(event.target.checked)}
        />
        Sign out every other browser and app, so each signs in again with a code (script keys keep
        working)
      </label>
      {enable.error !== null && <ErrorNotice error={enable.error} />}
      <div className="two-factor-actions">
        <button
          type="submit"
          className="button primary"
          disabled={enable.isPending || !code.trim()}
        >
          {enable.isPending ? 'Checking…' : 'Turn on'}
        </button>
        <button type="button" className="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  )
}

/** Asks for a current code before making new recovery codes or turning it off. */
function CodeCheck({
  action,
  onCancel,
  onDone,
}: {
  action: 'codes' | 'off' | 'cancel'
  onCancel: () => void
  onDone: (codes: string[] | null) => void
}) {
  const [code, setCode] = useState('')
  const run = useMutation({
    mutationFn: async () =>
      action === 'codes'
        ? (await replaceRecoveryCodes(code.trim())).recovery_codes
        : action === 'cancel'
          ? (await cancelTwoFactorRecovery(code.trim()), null)
          : (await disableTwoFactor(code.trim()), null),
    onSuccess: onDone,
  })
  const submit = (event: FormEvent) => {
    event.preventDefault()
    run.mutate()
  }
  return (
    <form
      className="stack"
      style={{ gap: 12 }}
      onSubmit={submit}
      aria-label={
        action === 'codes'
          ? 'Make new recovery codes'
          : action === 'cancel'
            ? 'Cancel turning two-factor off'
            : 'Turn off two-factor'
      }
    >
      <label className="field">
        <span>
          {action === 'codes'
            ? 'Enter a code from your authenticator app to make new recovery codes (the old ones stop working)'
            : action === 'cancel'
              ? 'Enter a code from your authenticator app, or a recovery code, to cancel turning two-factor sign-in off'
              : 'Enter a code from your authenticator app, or a recovery code, to turn two-factor sign-in off'}
        </span>
        <input
          autoComplete="one-time-code"
          autoCapitalize="none"
          spellCheck={false}
          required
          maxLength={24}
          value={code}
          onChange={(event) => setCode(event.target.value)}
        />
      </label>
      {run.error !== null && <ErrorNotice error={run.error} />}
      <div className="two-factor-actions">
        <button
          type="submit"
          className={action === 'off' ? 'button danger' : 'button primary'}
          disabled={run.isPending || !code.trim()}
        >
          {run.isPending
            ? 'Checking…'
            : action === 'codes'
              ? 'Make new codes'
              : action === 'cancel'
                ? 'Cancel turning it off'
                : 'Turn off'}
        </button>
        <button type="button" className="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  )
}
