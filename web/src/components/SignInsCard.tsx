import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { getApiKeys, revokeApiKey } from '../api/endpoints'
import type { ApiKeyInfo } from '../api/types'
import { useAuth } from '../auth/useAuth'
import { dateTime, shortDate } from '../lib/format'
import { activeKeys, isThisDevice } from '../lib/signIns'
import { ConfirmDialog } from './ConfirmDialog'
import { InfoTip } from './InfoTip'
import { ErrorNotice } from './Notice'

const KEYS_QUERY = ['api-keys'] as const

/**
 * Every device signed in to the account, and every key made for a script, with a way to
 * cut one off: a lost phone, a Mac the app was deleted from without signing out, or a
 * shared computer. This device's own is signed out of instead, from the same row.
 */
export function SignInsCard() {
  const { apiKey, signOut } = useAuth()
  const queryClient = useQueryClient()
  const keys = useQuery({ queryKey: KEYS_QUERY, queryFn: getApiKeys })
  const [asking, setAsking] = useState<ApiKeyInfo | null>(null)
  const revoke = useMutation({
    mutationFn: (key: ApiKeyInfo) => revokeApiKey(key.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: KEYS_QUERY }),
    onSettled: () => setAsking(null),
  })
  const shown = activeKeys(keys.data ?? [], apiKey)

  return (
    <section id="sign-ins" className="card stack" style={{ gap: 14 }}>
      <div>
        <div className="heading-with-info">
          <h2>Signed-In Devices</h2>
          <InfoTip topic="signIns" />
        </div>
        <p className="subtitle">
          Each browser and app signed in to your account. Revoke one you no longer use or have lost.
        </p>
      </div>
      {keys.error !== null && <ErrorNotice error={keys.error} />}
      {revoke.error !== null && <ErrorNotice error={revoke.error} />}
      {keys.data && (
        <div className="table-wrap">
          <table className="data sign-ins">
            <thead>
              <tr>
                <th>Signed in with</th>
                <th className="sign-in-wide">Key</th>
                <th>Last used</th>
                <th className="sign-in-wide">Expires</th>
                <th>
                  <span className="visually-hidden">Revoke</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {shown.map((key) => {
                const here = isThisDevice(key, apiKey)
                return (
                  <tr key={key.id}>
                    <td>
                      {key.name}
                      {here && <span className="badge sign-in-here">This device</span>}
                    </td>
                    <td className="sign-in-key sign-in-wide">{key.prefix}…</td>
                    <td title={key.last_used_at ? dateTime(key.last_used_at) : undefined}>
                      {key.last_used_at ? shortDate(key.last_used_at) : 'Never'}
                    </td>
                    <td className="sign-in-wide">
                      {key.expires_at ? shortDate(key.expires_at) : 'Never (a script key)'}
                    </td>
                    <td className="num">
                      {here ? (
                        <button type="button" className="button small" onClick={signOut}>
                          Sign out
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="button small danger"
                          aria-label={`Revoke ${key.name}, ${key.prefix}`}
                          disabled={revoke.isPending}
                          onClick={() => setAsking(key)}
                        >
                          Revoke
                        </button>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      {asking && (
        <ConfirmDialog
          title="Revoke this sign-in?"
          confirmLabel="Revoke"
          busy={revoke.isPending}
          onCancel={() => setAsking(null)}
          onConfirm={() => revoke.mutate(asking)}
        >
          <p>
            <strong>
              {asking.name} ({asking.prefix}…)
            </strong>{' '}
            stops working at once: that browser or app is signed out on its next request, and a
            script using it is refused. Signing in again there makes a new key.
          </p>
        </ConfirmDialog>
      )}
    </section>
  )
}
