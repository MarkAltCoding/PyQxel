import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import { getApiKeys, revokeApiKey } from '../api/endpoints'
import type { ApiKeyInfo } from '../api/types'
import { useAuth } from '../auth/useAuth'
import { dateTime, shortDate } from '../lib/format'
import { activeKeys, isThisDevice } from '../lib/signIns'
import { ConfirmDialog } from './ConfirmDialog'
import { InfoTip } from './InfoTip'
import { ErrorNotice } from './Notice'
import { Card } from '../components/Card'

const KEYS_QUERY = ['api-keys'] as const

/** What a row is called: the device it came from, a script key's own name, or that the
 * device was not recorded (sign-ins made before PyQxel 0.2.0). */
function deviceOf(key: ApiKeyInfo): string {
  if (key.device) return key.device
  return key.expires_at ? 'Device not recorded' : key.name
}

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
  // Keys revoked here, left out of the list at once, before it is read again.
  const [revoked, setRevoked] = useState<ReadonlySet<string>>(new Set())
  const revoke = useMutation({
    mutationFn: async (key: ApiKeyInfo) => {
      try {
        await revokeApiKey(key.id)
      } catch (error) {
        // Already revoked, from another device or an earlier click: it is gone either way.
        if (!(error instanceof ApiError && error.status === 404)) throw error
      }
    },
    onSuccess: (_, key) => {
      setRevoked((before) => new Set(before).add(key.id))
      queryClient.setQueryData<ApiKeyInfo[]>(KEYS_QUERY, (list) =>
        list?.filter((item) => item.id !== key.id),
      )
      void queryClient.invalidateQueries({ queryKey: KEYS_QUERY })
    },
    onSettled: () => setAsking(null),
  })
  const shown = activeKeys(keys.data ?? [], apiKey).filter((key) => !revoked.has(key.id))

  return (
    <Card title="Signed-In Devices" id="sign-ins" className="card stack" style={{ gap: 14 }}>
      <div>
        <div className="heading-with-info">
          <h2>Signed-In Devices</h2>
          <InfoTip topic="signIns" />
        </div>
        <p className="subtitle">
          Each browser and app signed in to your account. Revoke one you do not recognize, no longer
          use, or have lost; one never used is safe to revoke.
        </p>
      </div>
      {keys.error !== null && <ErrorNotice error={keys.error} />}
      {revoke.error !== null && <ErrorNotice error={revoke.error} />}
      {keys.data && (
        <div className="table-wrap">
          <table className="data sign-ins">
            <thead>
              <tr>
                <th>Device</th>
                <th className="sign-in-wide">Signed in</th>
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
                      <span className={key.device || !key.expires_at ? undefined : 'muted'}>
                        {deviceOf(key)}
                      </span>
                      {here && <span className="badge sign-in-here">This device</span>}
                      <div className="sign-in-detail">
                        {key.expires_at ? `${key.name} · ` : 'Script key · '}
                        {key.app_version ? `version ${key.app_version} · ` : ''}
                        <span className="sign-in-key">{key.prefix}…</span>
                        <span className="sign-in-narrow">
                          {' '}
                          · signed in {shortDate(key.created_at)}
                        </span>
                      </div>
                    </td>
                    <td className="sign-in-wide" title={dateTime(key.created_at)}>
                      {shortDate(key.created_at)}
                    </td>
                    <td title={key.last_used_at ? dateTime(key.last_used_at) : undefined}>
                      {key.last_used_at ? shortDate(key.last_used_at) : 'Not yet'}
                    </td>
                    <td className="sign-in-wide">
                      {key.expires_at ? shortDate(key.expires_at) : 'Never'}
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
                          aria-label={`Revoke ${deviceOf(key)}, ${key.prefix}`}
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
          onConfirm={() => {
            if (!revoke.isPending) revoke.mutate(asking)
          }}
        >
          <p>
            <strong>
              {deviceOf(asking)}, {asking.name} ({asking.prefix}…)
            </strong>{' '}
            stops working at once: that browser or app is signed out on its next request, and a
            script using it is refused. Signing in again there makes a new key.
          </p>
        </ConfirmDialog>
      )}
    </Card>
  )
}
