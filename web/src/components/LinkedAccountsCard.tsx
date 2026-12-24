import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { changeLinkedAccount, getLinkedAccounts, getTwoFactor } from '../api/endpoints'
import type { LinkedAccount } from '../api/types'
import { shortDate } from '../lib/format'
import { Card } from './Card'
import { InfoTip } from './InfoTip'
import { ErrorNotice } from './Notice'

const LINKED_QUERY = ['linked-accounts'] as const

/** The GitHub and Google accounts that sign in to this one, with a way to remove each, and
 * to allow a removed one again. Not shown to someone who never used either. */
export function LinkedAccountsCard() {
  const linked = useQuery({ queryKey: LINKED_QUERY, queryFn: getLinkedAccounts })
  const [changing, setChanging] = useState<LinkedAccount | null>(null)
  const accounts = linked.data?.accounts ?? []
  if (accounts.length === 0) return null

  return (
    <Card title="Linked Accounts" id="linked-accounts" className="card stack" style={{ gap: 14 }}>
      <div>
        <div className="heading-with-info">
          <h2>Linked Accounts</h2>
          <InfoTip topic="linkedAccounts" />
        </div>
        <p className="subtitle">The GitHub and Google accounts that can sign in to this one.</p>
      </div>
      <div className="table-wrap">
        <table className="data sign-ins">
          <thead>
            <tr>
              <th>Account</th>
              <th className="sign-in-wide">Linked</th>
              <th>
                <span className="visually-hidden">Change</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {accounts.map((account) => (
              <tr key={account.id}>
                <td>
                  {account.label}
                  {account.removed && <span className="badge sign-in-here">Removed</span>}
                  <div className="sign-in-detail">{account.email}</div>
                </td>
                <td className="sign-in-wide">{shortDate(account.linked_at)}</td>
                <td className="num">
                  <button
                    type="button"
                    className={account.removed ? 'button small' : 'button small danger'}
                    aria-label={`${account.removed ? 'Allow' : 'Remove'} ${account.label}, ${account.email}`}
                    disabled={!account.removed && !account.removable}
                    onClick={() => setChanging(account)}
                  >
                    {account.removed ? 'Allow again' : 'Remove'}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {accounts.some((account) => !account.removed && !account.removable) && (
        <p className="disclaimer">
          {linked.data?.password_offered
            ? 'This is your only way to sign in, so it cannot be removed yet. To choose a password first, sign out and use Forgot password.'
            : 'This is your only way to sign in, so it cannot be removed.'}
        </p>
      )}
      {changing && (
        <ChangeForm key={changing.id} account={changing} onClose={() => setChanging(null)} />
      )}
    </Card>
  )
}

/** Says what the change does and asks for a code when two-factor sign-in is on. */
function ChangeForm({ account, onClose }: { account: LinkedAccount; onClose: () => void }) {
  const queryClient = useQueryClient()
  const twoFactor = useQuery({ queryKey: ['two-factor'], queryFn: getTwoFactor })
  const [code, setCode] = useState('')
  const change = useMutation({
    mutationFn: () =>
      changeLinkedAccount(account.id, account.removed ? 'allow' : 'remove', code.trim() || null),
    onSuccess: (list) => {
      queryClient.setQueryData(LINKED_QUERY, list)
      void queryClient.invalidateQueries({ queryKey: ['api-keys'] })
      onClose()
    },
  })
  const submit = (event: FormEvent) => {
    event.preventDefault()
    change.mutate()
  }
  const action = account.removed ? 'Allow again' : `Remove ${account.label}`
  return (
    <form className="stack" style={{ gap: 12 }} onSubmit={submit} aria-label={action}>
      <p>
        {account.removed
          ? `${account.label} (${account.email}) will be able to sign in to this account again.`
          : `${account.label} (${account.email}) will no longer sign in to this account, and every device that signed in with ${account.label} is signed out, this one too if it did.`}
      </p>
      {twoFactor.data?.enabled && (
        <label className="field">
          <span>Enter a code from your authenticator app, or a recovery code</span>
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
      )}
      {change.error !== null && <ErrorNotice error={change.error} />}
      <div className="two-factor-actions">
        <button
          type="submit"
          className={account.removed ? 'button primary' : 'button danger'}
          disabled={change.isPending || twoFactor.isPending}
        >
          {change.isPending ? 'Saving…' : action}
        </button>
        <button type="button" className="button" onClick={onClose}>
          Cancel
        </button>
      </div>
    </form>
  )
}
