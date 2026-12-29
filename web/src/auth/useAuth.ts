import { createContext, useContext } from 'react'
import type { Account } from '../api/types'

export interface Auth {
  apiKey: string | null
  /** Checks `key` against the API, then keeps it; throws ApiError when it is refused. */
  signIn: (key: string, remember: boolean) => Promise<Account>
  /** Signs this browser out, revoking its key if signing in with GitHub or Google issued it.
   * With unsaved work for Claude outside the app here, it asks first whether to keep it. */
  signOut: () => void
  /** Signs out without asking about unsaved work, and removes it, as once the account is
   * deleted. */
  leave: () => void
}

export const AuthContext = createContext<Auth | null>(null)

export function useAuth(): Auth {
  const auth = useContext(AuthContext)
  if (!auth) throw new Error('useAuth must be used inside AuthProvider.')
  return auth
}
