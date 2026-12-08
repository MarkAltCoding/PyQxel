import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router'
import { getTwoFactor } from '../api/endpoints'
import { OFFER_KEY, answerTwoFactorPrompt, twoFactorOffered } from '../lib/twoFactorPrompt'
import { writeLocal } from '../lib/storage'

/**
 * After each sign-in, asks an account without two-factor sign-in to set it up: Set up
 * opens its card in Settings, Not now waits for the next sign-in, and Don't ask again
 * stops asking on every device. It shows nothing on a server that cannot offer it.
 */
export function TwoFactorPrompt() {
  const navigate = useNavigate()
  const [offered, setOffered] = useState(twoFactorOffered)
  const status = useQuery({ queryKey: ['two-factor'], queryFn: getTwoFactor, enabled: offered })
  const settled = status.data && (status.data.enabled || !status.data.available)

  // An account that has it, or a server without it, has nothing to be asked.
  useEffect(() => {
    if (settled) writeLocal(OFFER_KEY, null)
  }, [settled])

  if (!offered || !status.data || settled) return null
  const answer = (never: boolean) => {
    answerTwoFactorPrompt(never)
    setOffered(false)
  }
  return (
    <section className="card two-factor-prompt" aria-labelledby="two-factor-prompt-title">
      <div>
        <h2 id="two-factor-prompt-title">Protect your account with two-factor sign-in</h2>
        <p className="subtitle">
          Signing in will also ask for a code from an app on your phone, so a stolen password is not
          enough. It takes about a minute.
        </p>
      </div>
      <div className="two-factor-actions">
        <button
          type="button"
          className="button primary"
          onClick={() => {
            answer(false)
            navigate('/settings/account#two-factor')
          }}
        >
          Set up
        </button>
        <button type="button" className="button" onClick={() => answer(false)}>
          Not now
        </button>
        <button type="button" className="link-button" onClick={() => answer(true)}>
          Don’t ask again
        </button>
      </div>
    </section>
  )
}
