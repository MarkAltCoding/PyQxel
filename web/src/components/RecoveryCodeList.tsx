import { useState } from 'react'
import { Notice } from './Notice'

/**
 * Recovery codes, shown this once, with ways to keep them. They start blurred, behind
 * "Reveal", so they are not on screen for anyone nearby, or in a screenshot, until asked
 * for; Copy and Download work either way.
 */
export function RecoveryCodeList({
  codes,
  signedOut = 0,
  lead,
  onDone,
}: {
  codes: string[]
  signedOut?: number
  /** Said first, in place of the usual warning. */
  lead?: string
  onDone: () => void
}) {
  const [shown, setShown] = useState(false)
  const [copied, setCopied] = useState(false)
  const text = `PyQxel recovery codes. Each signs in once in place of an authenticator code.\n\n${codes.join('\n')}\n`
  const download = `data:text/plain;charset=utf-8,${encodeURIComponent(text)}`
  return (
    <div className="stack" style={{ gap: 12 }}>
      <Notice tone="warning">
        {lead ? `${lead} ` : ''}Save these recovery codes now, somewhere other than your phone, such
        as a password manager. Each signs in once if you lose your phone. They are not shown again.
      </Notice>
      {signedOut > 0 && (
        <Notice>
          {signedOut === 1
            ? 'One other device was signed out.'
            : `${signedOut} other devices were signed out.`}
        </Notice>
      )}
      <div className="recovery-codes-box">
        <ul
          className={shown ? 'recovery-codes' : 'recovery-codes hidden-codes'}
          aria-label="Recovery codes"
          aria-hidden={!shown}
        >
          {codes.map((code) => (
            <li key={code}>
              <code>{code}</code>
            </li>
          ))}
        </ul>
        {!shown && (
          <button type="button" className="button recovery-reveal" onClick={() => setShown(true)}>
            Reveal codes
          </button>
        )}
      </div>
      <div className="two-factor-actions">
        <button
          type="button"
          className="button"
          onClick={() => {
            void navigator.clipboard?.writeText(text).then(() => setCopied(true))
          }}
        >
          {copied ? 'Copied' : 'Copy'}
        </button>
        <a className="button" href={download} download="pyqxel-recovery-codes.txt">
          Download
        </a>
        <button type="button" className="button primary" onClick={onDone}>
          I saved them
        </button>
      </div>
    </div>
  )
}
